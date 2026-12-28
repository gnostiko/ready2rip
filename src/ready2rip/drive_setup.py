# SPDX-License-Identifier: GPL-3.0-or-later
"""One-time CD drive AccurateRip sample-offset calibration."""

from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ready2rip.accuraterip import (
    POPULAR_OFFSETS,
    SAMPLES_PER_SECTOR,
    SECTOR_450_READ_END,
    SECTOR_450_READ_START,
    SECTOR_450_SCAN,
    AccurateRipConfidence,
    AccurateRipDatabase,
    compute_checksums_samples,
    disc_ids_from_info,
    fetch_database,
    load_cdda_wav_samples,
    scan_checksum_450_offsets,
)
from ready2rip.disc.probe import DiscInfo, TrackInfo, probe_disc
from ready2rip.rip.paranoia_cmd import (
    absolute_span_arg,
    build_paranoia_argv,
    want_force_overread,
)
from ready2rip.util import find_cdparanoia

log = logging.getLogger(__name__)

ProgressCb = Callable[[str, float], None]  # message, fraction 0..1
CancelCb = Callable[[], bool]

# Hard cap for the entire calibration session (extract + offset scan).
CALIBRATION_BUDGET_SEC = 180.0
# Full-track AccurateRip offset search. Wider than the popular-drive list.
FULL_OFFSET_SCAN = 2000
# Native / fallback scan budget: about 45s for a 4-minute track.
_SCAN_SEC_PER_FOUR_MIN = 45.0
_FOUR_MIN_SEC = 240.0
# Leave a little room for saving results after the deadline check.
_EXTRACT_TIMEOUT_SEC = 90
# Short burst confirm is much cheaper than a full-track re-rip.
_CONFIRM_TIMEOUT_SEC = 15
# Keep the confirm window this many sectors clear of a lead-in/lead-out overread.
_CONFIRM_INSET_EXTRA_SECTORS = 2
# Listed-offset early return when AccurateRip confidence is at least this high.
_LISTED_MATCH_CONFIDENCE = 2
_CHILD_POLL_SEC = 0.05
_CHILD_TERM_WAIT_SEC = 1.5
# Try a few tracks when the first extract or match fails.
_MAX_CALIBRATION_TRACKS = 3
# AccurateRip skips 5 sectors at the start of track 1 / end of the last track.
# Offset detection must use those tracks so a non-zero offset's silence padding
# falls inside the skipped window (middle tracks can never match +6, etc.).
_AR_SKIP_SECTORS = 5
_AR_SKIP_FRAMES = _AR_SKIP_SECTORS * 588
_MIN_CALIBRATION_SAMPLES = _AR_SKIP_FRAMES * 2 + 588
# Short burst confirm window (sectors). Enough to compare a stable PCM slice.
_CONFIRM_SPAN_SECTORS = 60
# Allow a few mismatched frames at span edges (overread/silence padding).
_CONFIRM_EDGE_SLACK_FRAMES = 588


@dataclass
class CalibrationResult:
    success: bool
    offset: int | None = None
    message: str = ''
    track_number: int | None = None
    confidence: int = 0
    disc_id: str = ''
    matches: list[int] | None = None
    state: str = ''
    contradiction: bool = False
    needs_another_disc: bool = False


# Session-only: Skip for Now must not reopen the dialog on later launches
# of the same process, and must not pretend the offset is configured.
_SETUP_SKIPPED_THIS_SESSION = False

_ACTIVE_RUN: _CalibrationRun | None = None
_ACTIVE_LOCK = threading.Lock()


class CalibrationCancelled(Exception):
    """Raised when Cancel, dialog close, or app quit stops calibration."""


class _CalibrationRun:
    """Tracks the calibration child process so Cancel can kill its group."""

    def __init__(self, should_cancel: CancelCb | None) -> None:
        self._should_cancel = should_cancel
        self._stop = threading.Event()
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    def cancelled(self) -> bool:
        if self._stop.is_set():
            return True
        return self._should_cancel is not None and self._should_cancel()

    def request_stop(self, *, reap: bool = False) -> None:
        """Ask the worker to stop and SIGTERM the child group immediately.

        *reap* waits for SIGKILL escalation. Use it when the process is about
        to exit, so a ``start_new_session`` child cannot outlive the app.
        Cancel and dialog close leave the wait to a background reaper so the
        GTK thread does not stall.
        """
        self._stop.set()
        with self._lock:
            proc = self._proc
        if proc is None:
            return
        _signal_process_group(proc, signal.SIGTERM)
        if reap:
            _kill_process_group(proc)
        else:
            threading.Thread(
                target=_kill_process_group,
                args=(proc,),
                daemon=True,
                name='ready2rip-cal-reap',
            ).start()

    def run(
        self,
        cmd: list[str] | tuple[str, ...],
        *,
        timeout: float,
        check: bool = False,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Run *cmd* in its own session and poll until it exits or is cancelled."""
        if self.cancelled():
            raise CalibrationCancelled
        argv = [str(part) for part in cmd]
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
            env=env,
        )
        with self._lock:
            self._proc = proc
        deadline = time.monotonic() + max(0.1, float(timeout))
        try:
            while True:
                if self.cancelled():
                    _kill_process_group(proc)
                    raise CalibrationCancelled
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _kill_process_group(proc)
                    raise subprocess.TimeoutExpired(argv, timeout)
                try:
                    stdout, stderr = proc.communicate(timeout=min(_CHILD_POLL_SEC, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            if self.cancelled():
                raise CalibrationCancelled
        finally:
            with self._lock:
                if self._proc is proc:
                    self._proc = None
        completed = subprocess.CompletedProcess(argv, proc.returncode or 0, stdout, stderr)
        if check and completed.returncode != 0:
            raise subprocess.CalledProcessError(
                completed.returncode, argv, completed.stdout, completed.stderr
            )
        return completed


def _signal_process_group(proc: subprocess.Popen[str], sig: signal.Signals) -> None:
    """Send *sig* to the child's process group without waiting."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            if sig == signal.SIGKILL:
                proc.kill()
            else:
                proc.terminate()
        except OSError:
            return


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    """SIGTERM the child's process group, then SIGKILL if it stays alive."""
    if proc.poll() is not None:
        return
    _signal_process_group(proc, signal.SIGTERM)
    try:
        proc.wait(timeout=_CHILD_TERM_WAIT_SEC)
        return
    except subprocess.TimeoutExpired:
        pass
    _signal_process_group(proc, signal.SIGKILL)
    try:
        proc.wait(timeout=_CHILD_TERM_WAIT_SEC)
    except subprocess.TimeoutExpired:
        log.warning('Calibration child %s did not exit after SIGKILL', proc.pid)


def cancel_active_calibration(*, reap: bool = False) -> None:
    """Stop the in-flight calibration child immediately (Cancel, close, quit)."""
    with _ACTIVE_LOCK:
        run = _ACTIVE_RUN
    if run is not None:
        run.request_stop(reap=reap)


def _current_run() -> _CalibrationRun | None:
    with _ACTIVE_LOCK:
        return _ACTIVE_RUN


def _run_calibration_tool(
    cmd: list[str] | tuple[str, ...],
    *,
    timeout: float,
    check: bool = False,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    run = _current_run()
    if run is None:
        # Tests and one-shot callers still get a cancellable process group.
        run = _CalibrationRun(None)
    return run.run(cmd, timeout=timeout, check=check, env=env)


def skip_drive_setup_this_session() -> None:
    """Remember that the user dismissed first-run setup for this process."""
    global _SETUP_SKIPPED_THIS_SESSION
    _SETUP_SKIPPED_THIS_SESSION = True


def drive_setup_skipped_this_session() -> bool:
    return _SETUP_SKIPPED_THIS_SESSION


def reset_drive_setup_session_skip() -> None:
    """Clear the session skip flag (tests)."""
    global _SETUP_SKIPPED_THIS_SESSION
    _SETUP_SKIPPED_THIS_SESSION = False


def _connected_drive_for_setup(settings):
    """Return the selected connected optical drive, or ``None``."""
    from ready2rip.disc.enumerate import enumerate_optical_drives

    try:
        drives = enumerate_optical_drives(allow_sgio=False)
    except Exception as exc:
        log.debug('Drive enumeration during setup check failed: %s', exc)
        drives = []
    if not drives:
        return None
    device = getattr(settings, 'device', '') or ''
    for drive in drives:
        if drive.device == device:
            return drive
    return drives[0]


def _profile_offset_known(profile) -> bool:
    """True for manual, confirmed, provisional, or DriveOffsets.bin listed."""
    from ready2rip.drive_profiles import SOURCE_MANUAL, offset_is_ready

    if not profile:
        return False
    if str(profile.get('source') or '') == SOURCE_MANUAL:
        return True
    return offset_is_ready(profile)


def _known_drive_offset_values(drive, data, profile) -> dict:
    from ready2rip.drive_profiles import dump_drive_profiles, profile_key_for_drive, resolved_offset

    offset, _source, _state = resolved_offset(profile)
    data['selected'] = profile_key_for_drive(data, drive)
    return {
        'device': drive.device,
        'drive_sample_offset': int(offset),
        'drive_offset_configured': True,
        'drive_offset_device': drive.device,
        'drive_profiles': dump_drive_profiles(data),
    }


def _settings_match(settings, values: dict) -> bool:
    return all(getattr(settings, key, None) == value for key, value in values.items())


def _apply_known_drive_offset(store, drive, data, profile) -> None:
    """Write a known profile offset into the live settings snapshot."""
    values = _known_drive_offset_values(drive, data, profile)
    if _settings_match(store.get(), values):
        return
    store.update(**values)


def drive_offset_is_applied(store) -> bool:
    """True when the connected drive's known offset is already in settings.

    Read-only, so polling can skip the setup check that may write settings.
    """
    from ready2rip.drive_profiles import ensure_profile_for_drive, parse_drive_profiles

    settings = store.get()
    if not getattr(settings, 'drive_offset_configured', False):
        return False
    drive = _connected_drive_for_setup(settings)
    if drive is None:
        return False
    data = parse_drive_profiles(getattr(settings, 'drive_profiles', '') or '')
    profile = ensure_profile_for_drive(data, drive)
    if not _profile_offset_known(profile):
        return False
    return _settings_match(settings, _known_drive_offset_values(drive, data, profile))


def drive_offset_already_known(store) -> bool:
    """True when setup can be decided without waiting for DriveOffsets.bin.

    A missing offset list must not be treated as an unknown drive until the
    first fetch finishes. Profiles that are already manual, confirmed,
    provisional, or listed, and the legacy configured flag, are enough.
    """
    from ready2rip.drive_profiles import ensure_profile_for_drive, parse_drive_profiles

    settings = store.get()
    drive = _connected_drive_for_setup(settings)
    if drive is None:
        return True

    data = parse_drive_profiles(getattr(settings, 'drive_profiles', '') or '')
    profile = ensure_profile_for_drive(data, drive)
    if _profile_offset_known(profile):
        return True

    if settings.drive_offset_configured:
        configured = settings.drive_offset_device or ''
        same_device = True
        if configured and settings.device:
            try:
                same_device = os.path.realpath(configured) == os.path.realpath(drive.device)
            except OSError:
                same_device = configured == drive.device
        if same_device:
            return True
    return False


def needs_drive_setup(store) -> bool:
    """True only when a connected drive's sample offset is genuinely unknown.

    Known drives — manual, confirmed, provisional, or matched in
    ``DriveOffsets.bin`` — have their offset applied silently and do not
    auto-open the setup dialog.
    """
    from ready2rip.drive_offsets import lookup_listed_offset
    from ready2rip.drive_profiles import (
        apply_listed_offset,
        ensure_profile_for_drive,
        parse_drive_profiles,
    )

    settings = store.get()
    drive = _connected_drive_for_setup(settings)
    if drive is None:
        return False

    data = parse_drive_profiles(getattr(settings, 'drive_profiles', '') or '')
    profile = ensure_profile_for_drive(data, drive)
    if _profile_offset_known(profile):
        _apply_known_drive_offset(store, drive, data, profile)
        return False

    listed = None
    try:
        listed = lookup_listed_offset(drive.vendor, drive.model, download=False)
    except Exception as exc:
        log.debug('DriveOffsets.bin lookup failed: %s', exc)
        listed = None
    if listed is not None:
        apply_listed_offset(profile, listed)
        _apply_known_drive_offset(store, drive, data, profile)
        return False

    # Legacy single-drive flag for this same device, before profiles existed.
    if settings.drive_offset_configured:
        configured = settings.drive_offset_device or ''
        same_device = True
        if configured and settings.device:
            try:
                same_device = os.path.realpath(configured) == os.path.realpath(drive.device)
            except OSError:
                same_device = configured == drive.device
        if same_device:
            return False
    return True


def calibrate_drive_offset(
    device: str = '/dev/sr0',
    *,
    on_progress: ProgressCb | None = None,
    should_cancel: CancelCb | None = None,
) -> CalibrationResult:
    """Find AccurateRip sample offset for *device*.

    Strategy (fast path first):
      1. Burst-extract a mid-length track (retry a few tracks on failure).
      2. Try the most popular AccurateRip offsets first.
      3. Native full-range scan, then a Python fallback if needed.

    The whole procedure is capped at :data:`CALIBRATION_BUDGET_SEC` (3 minutes).
    """
    global _ACTIVE_RUN
    run = _CalibrationRun(should_cancel)
    with _ACTIVE_LOCK:
        previous = _ACTIVE_RUN
        _ACTIVE_RUN = run
    if previous is not None:
        previous.request_stop()
    try:
        return _calibrate_drive_offset(
            device,
            run=run,
            on_progress=on_progress,
        )
    except CalibrationCancelled:
        return CalibrationResult(success=False, message='Detection cancelled.')
    finally:
        with _ACTIVE_LOCK:
            if _ACTIVE_RUN is run:
                _ACTIVE_RUN = None


def _calibrate_drive_offset(
    device: str,
    *,
    run: _CalibrationRun,
    on_progress: ProgressCb | None,
) -> CalibrationResult:
    """Calibration body. Child processes are owned by *run*."""
    deadline = time.monotonic() + CALIBRATION_BUDGET_SEC

    def progress(msg: str, frac: float) -> None:
        if on_progress is not None:
            on_progress(msg, max(0.0, min(1.0, frac)))

    def cancelled() -> bool:
        return run.cancelled()

    def remaining() -> float:
        return deadline - time.monotonic()

    def timed_out() -> bool:
        return remaining() <= 0.0

    if cancelled():
        return CalibrationResult(success=False, message='Detection cancelled.')

    progress('Reading disc', 0.02)

    def _probe_runner(cmd, *, timeout: float):
        return run.run(cmd, timeout=timeout)

    info = probe_disc(device, runner=_probe_runner, timeout=8)
    if cancelled():
        return CalibrationResult(success=False, message='Detection cancelled.')
    if info is None or not info.tracks:
        return CalibrationResult(
            success=False,
            message='No audio CD found. Insert a regular store-bought CD and try again.',
        )

    if timed_out():
        return CalibrationResult(
            success=False,
            message='Detection timed out.',
        )

    ids = disc_ids_from_info(info)
    if ids is None:
        return CalibrationResult(
            success=False,
            message='Could not compute AccurateRip disc IDs for this disc.',
        )

    progress('Looking up disc', 0.10)
    fetched = _fetch_database_cancellable(ids, cancelled)
    if cancelled():
        return CalibrationResult(
            success=False,
            message='Detection cancelled.',
            disc_id=ids.disc_id_string,
        )
    if fetched.error:
        return CalibrationResult(
            success=False,
            message=(
                f'AccurateRip lookup failed ({fetched.error}). Check the network and try again.'
            ),
            disc_id=ids.disc_id_string,
        )
    db = fetched.database
    if fetched.not_in_db or db is None:
        return CalibrationResult(
            success=False,
            message='This disc is not in the database.',
            disc_id=ids.disc_id_string,
        )

    cdparanoia = find_cdparanoia()
    if cdparanoia is None:
        return CalibrationResult(success=False, message='cdparanoia not found')

    listed_offset = _listed_offset_for_device(device)

    fast = _calibrate_sector_450(
        device,
        info,
        db,
        ids.disc_id_string,
        deadline=deadline,
        progress=progress,
        cancelled=cancelled,
        timed_out=timed_out,
        cdparanoia=cdparanoia,
        listed_offset=listed_offset,
    )
    if fast is not None:
        return fast

    try_tracks = _calibration_tracks(info, listed_offset=listed_offset)
    if not try_tracks:
        return CalibrationResult(
            success=False,
            message=('No track is long enough to measure this drive. Try another store-bought CD.'),
            disc_id=ids.disc_id_string,
        )

    last_track_num = None
    extract_failures = 0
    confirm_failures: list[str] = []
    track_matches: dict[int, list[tuple[int, int]]] = {}
    with tempfile.TemporaryDirectory(prefix='ready2rip-cal-') as tmp:
        tmp_path = Path(tmp)
        for index, track in enumerate(try_tracks):
            if cancelled():
                return CalibrationResult(
                    success=False,
                    message='Detection cancelled.',
                    disc_id=ids.disc_id_string,
                    track_number=last_track_num,
                )
            if timed_out():
                break
            last_track_num = track.number
            targets = _targets_for_track(db, track.number)
            if not targets:
                progress(
                    f'Track {track.number} has no AccurateRip entries',
                    0.18 + 0.02 * index,
                )
                continue

            extract_timeout = min(_EXTRACT_TIMEOUT_SEC, max(15, int(remaining() - 15)))
            progress(
                f'Reading reference audio (track {index + 1} of {len(try_tracks)})',
                0.20 + 0.05 * index,
            )
            wav_path = tmp_path / f'cal{track.number}.wav'
            try:
                # Burst mode: much faster than full paranoia for offset finding.
                cal_cmd = build_paranoia_argv(
                    cdparanoia,
                    device,
                    mode='burst',
                    quiet=True,
                )
                cal_cmd.extend([str(track.number), str(wav_path)])
                _run_calibration_tool(cal_cmd, check=True, timeout=extract_timeout)
            except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                extract_failures += 1
                log.warning('Calibration extract track %s failed: %s', track.number, exc)
                progress(
                    f'Could not read track {track.number}; trying another',
                    0.28 + 0.05 * index,
                )
                continue

            if cancelled():
                return CalibrationResult(
                    success=False,
                    message='Detection cancelled.',
                    disc_id=ids.disc_id_string,
                    track_number=track.number,
                )

            if not wav_path.is_file() or wav_path.stat().st_size < 1000:
                extract_failures += 1
                progress(
                    f'Track {track.number} extract was empty; trying another',
                    0.30 + 0.05 * index,
                )
                continue

            if timed_out():
                break

            progress('Loading audio samples', 0.40)
            try:
                samples = load_cdda_wav_samples(wav_path)
            except ValueError as exc:
                log.warning('WAV load failed: %s', exc)
                continue

            progress('Checking offsets', 0.45)
            found = _scan_offsets(
                samples,
                track.number,
                info.track_count,
                targets,
                db,
                deadline=deadline,
                on_progress=on_progress,
                should_cancel=cancelled,
                track=track,
                listed_offset=listed_offset,
            )
            if cancelled():
                return CalibrationResult(
                    success=False,
                    message='Detection cancelled.',
                    disc_id=ids.disc_id_string,
                    track_number=track.number,
                )
            progress('Confirming offset', 0.78)
            confirmed, confirm_error = _confirm_found_offsets(
                found,
                cdparanoia=cdparanoia,
                device=device,
                track=track,
                info=info,
                db=db,
                burst_samples=samples,
                tmp_path=tmp_path,
                deadline=deadline,
                cancelled=cancelled,
            )
            if cancelled():
                return CalibrationResult(
                    success=False,
                    message='Detection cancelled.',
                    disc_id=ids.disc_id_string,
                    track_number=track.number,
                )
            if confirmed:
                track_matches[track.number] = confirmed
                offsets = [int(off) for off, _conf in confirmed]
                if _fallback_can_stop(offsets, track, info, track_matches):
                    return _result_from_matches(
                        offsets,
                        disc_id=ids.disc_id_string,
                        track_number=track.number,
                    )
                progress('Checking offsets', 0.84)
                continue
            if confirm_error:
                confirm_failures.append(confirm_error)
            progress(
                f'No match on track {track.number}; trying another',
                0.82,
            )

    if cancelled():
        return CalibrationResult(
            success=False,
            message='Detection cancelled.',
            disc_id=ids.disc_id_string,
            track_number=last_track_num,
        )

    if timed_out():
        return CalibrationResult(
            success=False,
            message='Detection timed out.',
            disc_id=ids.disc_id_string,
            track_number=last_track_num,
        )

    if extract_failures and last_track_num is None:
        return CalibrationResult(
            success=False,
            message='Could not read audio from the drive.',
            disc_id=ids.disc_id_string,
        )

    agreed = _offsets_matching_enough_tracks(track_matches)
    if agreed:
        return _result_from_matches(
            agreed,
            disc_id=ids.disc_id_string,
            track_number=last_track_num,
        )

    if confirm_failures:
        return CalibrationResult(
            success=False,
            message='The confirm read failed.',
            disc_id=ids.disc_id_string,
            track_number=last_track_num,
            matches=[],
        )

    return CalibrationResult(
        success=False,
        message=(
            'Could not measure this drive with that disc. '
            'Try another store-bought CD, or enter the offset yourself.'
        ),
        disc_id=ids.disc_id_string,
        track_number=last_track_num,
        matches=[],
    )


def _listed_offset_for_device(device: str) -> int | None:
    """Bundled or cached AccurateRip offset for *device*, without a network fetch."""
    try:
        from ready2rip.disc.enumerate import enumerate_optical_drives
        from ready2rip.drive_offsets import lookup_listed_offset
    except Exception:
        return None
    try:
        drives = enumerate_optical_drives(allow_sgio=False)
    except Exception:
        return None
    drive = next((item for item in drives if item.device == device), None)
    if drive is None:
        return None
    try:
        listed = lookup_listed_offset(drive.vendor, drive.model, download=False)
    except Exception:
        return None
    return None if listed is None else int(listed)


def _calibration_tracks(
    info: DiscInfo,
    *,
    listed_offset: int | None = None,
) -> list[TrackInfo]:
    """Tracks that can detect a non-zero read offset via AccurateRip.

    AccurateRip nulls 5 sectors at the start of track 1 and the end of the
    last track. Applying a sample offset to an uncorrected rip pads the
    opposite edge with silence; that only stays invisible inside those skip
    windows. Middle tracks have no skip, so offsets like +6 never match.

    A known listed offset puts its matching edge track first. Otherwise the
    last track is tried before track 1, because most drives have a positive
    offset.
    """
    if not info.tracks:
        return []

    by_num = {t.number: t for t in info.tracks}
    long_enough = [t for t in info.tracks if t.length_sectors * 588 >= _MIN_CALIBRATION_SAMPLES]
    if not long_enough:
        long_enough = list(info.tracks)

    preferred: list[TrackInfo] = []
    last = by_num.get(info.track_count)
    first = by_num.get(1)
    if listed_offset is not None:
        edge = _edge_track_for_offset(info, int(listed_offset))
        ordered_edges = [edge, last, first]
    else:
        ordered_edges = [last, first]
    for track in ordered_edges:
        if track is not None and track in long_enough and track not in preferred:
            preferred.append(track)

    rest = sorted(
        (t for t in long_enough if t not in preferred),
        key=lambda t: t.length_sectors,
    )
    preferred.extend(rest)
    return preferred[:_MAX_CALIBRATION_TRACKS]


def _unique_offset_hits(hits: list[tuple[int, int]]) -> list[tuple[int, int]]:
    best: dict[int, int] = {}
    for off, conf in hits:
        prev = best.get(int(off))
        if prev is None or int(conf) > prev:
            best[int(off)] = int(conf)
    return sorted(best.items())


def _offsets_matching_enough_tracks(
    track_matches: Mapping[int, list[tuple[int, int]] | list[int]],
) -> list[int]:
    """Keep offsets that match on at least two tracks when possible."""
    counts: dict[int, int] = {}
    for hits in track_matches.values():
        seen: set[int] = set()
        for item in hits:
            off = int(item[0] if isinstance(item, tuple) else item)
            if off in seen:
                continue
            seen.add(off)
            counts[off] = counts.get(off, 0) + 1
    if not counts:
        return []
    need = 2 if len(track_matches) >= 2 else 1
    return sorted(off for off, n in counts.items() if n >= need)


def _result_from_matches(
    matches: list[int],
    *,
    disc_id: str,
    track_number: int | None,
) -> CalibrationResult:
    unique = sorted(set(int(x) for x in matches))
    if len(unique) == 1:
        off = unique[0]
        return CalibrationResult(
            success=True,
            offset=off,
            matches=unique,
            disc_id=disc_id,
            track_number=track_number,
            message=f'Detected sample offset {off:+d}',
        )
    return CalibrationResult(
        success=True,
        offset=None,
        matches=unique,
        disc_id=disc_id,
        track_number=track_number,
        needs_another_disc=True,
        message='Several possible offsets; check with another CD.',
    )


def _disc_has_frame_450(db: AccurateRipDatabase, info: DiscInfo) -> bool:
    return any(db.frame_450_checksums(track.number) for track in info.tracks)


def _sector_450_tracks(info: DiscInfo, db: AccurateRipDatabase) -> list[TrackInfo]:
    eligible = [
        t
        for t in info.tracks
        if t.length_sectors >= SECTOR_450_READ_END and db.frame_450_checksums(t.number)
    ]
    eligible.sort(key=lambda t: db.best_frame_450_confidence(t.number), reverse=True)
    return eligible


def _read_cdda_span(device: str, start: int, end: int) -> memoryview | None:
    """Read ``[start, end)`` CDDA sectors with no sample-offset correction."""
    count = int(end) - int(start)
    if count <= 0:
        return None
    raw = _read_cdda_span_mmc(device, start, count)
    if raw is None:
        raw = _read_cdda_span_paranoia(device, start, end)
    if not raw or len(raw) < 4:
        return None
    if len(raw) % 4:
        raw = raw[: len(raw) - (len(raw) % 4)]
    return memoryview(raw).cast('I')


def _read_cdda_span_mmc(device: str, start: int, count: int) -> bytes | None:
    try:
        from ready2rip.disc.mmc import MmcDevice
    except Exception:
        return None
    chunks: list[bytes] = []
    remaining = int(count)
    lba = int(start)
    try:
        with MmcDevice(device) as mmc:
            while remaining > 0:
                run = _current_run()
                if run is not None and run.cancelled():
                    raise CalibrationCancelled
                n = min(remaining, 32)
                data = mmc.read_raw_sectors(lba, n)
                if data is None:
                    return None
                chunks.append(data)
                remaining -= n
                lba += n
    except CalibrationCancelled:
        raise
    except OSError as exc:
        log.debug('MMC sector read failed on %s: %s', device, exc)
        return None
    return b''.join(chunks)


def _read_cdda_span_paranoia(device: str, start: int, end: int) -> bytes | None:
    cdparanoia = find_cdparanoia()
    if cdparanoia is None:
        return None
    try:
        span = absolute_span_arg(start, end)
    except ValueError:
        return None
    with tempfile.TemporaryDirectory(prefix='ready2rip-450-') as tmp:
        wav_path = Path(tmp) / 'span.wav'
        cmd = build_paranoia_argv(cdparanoia, device, mode='burst', quiet=True)
        cmd.extend([span, str(wav_path)])
        try:
            _run_calibration_tool(cmd, check=True, timeout=30)
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            log.debug('cdparanoia span read failed: %s', exc)
            return None
        if not wav_path.is_file():
            return None
        try:
            samples = load_cdda_wav_samples(wav_path)
        except ValueError:
            return None
        return samples.tobytes()


def _calibrate_sector_450(
    device: str,
    info: DiscInfo,
    db: AccurateRipDatabase,
    disc_id: str,
    *,
    deadline: float,
    progress,
    cancelled,
    timed_out,
    cdparanoia: str,
    listed_offset: int | None = None,
) -> CalibrationResult | None:
    """Fast offset scan using frame-450 checksums. ``None`` → use full-track fallback."""
    if not _disc_has_frame_450(db, info):
        return None
    if listed_offset is not None:
        listed = _try_listed_frame_450(
            device,
            info,
            db,
            disc_id,
            int(listed_offset),
            progress=progress,
            cancelled=cancelled,
            timed_out=timed_out,
        )
        if listed is not None:
            return listed
    tracks = _sector_450_tracks(info, db)
    if listed_offset is not None:
        edge = _edge_track_for_offset(info, int(listed_offset))
        if edge is not None:
            tracks = [track for track in tracks if track.number == edge.number] + [
                track for track in tracks if track.number != edge.number
            ]
    if len(tracks) < 1:
        return None

    track_matches: dict[int, list[int]] = {}
    window_origin = SECTOR_450_READ_START * SAMPLES_PER_SECTOR
    scan = SECTOR_450_SCAN
    for index, track in enumerate(tracks):
        if cancelled():
            return CalibrationResult(
                success=False,
                message='Detection cancelled.',
                disc_id=disc_id,
                track_number=track.number,
            )
        if timed_out():
            break
        progress(
            f'Reading reference audio (track {index + 1} of {len(tracks)})',
            0.18 + 0.5 * (index / max(1, len(tracks))),
        )
        start = int(track.start_sector) + SECTOR_450_READ_START
        end = int(track.start_sector) + SECTOR_450_READ_END
        samples = _read_cdda_span(device, start, end)
        if samples is None:
            continue
        targets = {crc for crc, _conf in db.frame_450_checksums(track.number)}
        hits = scan_checksum_450_offsets(
            samples,
            targets,
            window_start_sample=window_origin,
            scan=scan,
        )
        if not hits and scan == SECTOR_450_SCAN:
            hits = scan_checksum_450_offsets(
                samples,
                targets,
                window_start_sample=window_origin,
                scan=SECTOR_450_SCAN * 2,
            )
        if hits:
            track_matches[track.number] = hits
        progress('Checking offsets', 0.18 + 0.5 * ((index + 1) / max(1, len(tracks))))

    agreed = _offsets_matching_enough_tracks(track_matches)
    if not agreed:
        # Missing or disagreeing frame-450 hits are not a hard failure.
        # Returning None lets the full-track AccurateRip scan try this disc.
        return None

    confirmed: list[int] = []
    confirm_error = ''
    confirm_track_number = None
    with tempfile.TemporaryDirectory(prefix='ready2rip-cal-confirm-') as tmp:
        tmp_path = Path(tmp)
        for off in agreed:
            if cancelled():
                return CalibrationResult(
                    success=False,
                    message='Detection cancelled.',
                    disc_id=disc_id,
                )
            track = _edge_track_for_offset(info, off)
            if track is None:
                continue
            confirm_track_number = track.number
            if _frame_450_agreement_count(track_matches, off) >= 2:
                confirmed.append(off)
                continue
            progress('Confirming offset', 0.82)
            if _confirm_frame_450_window(device, track, db, off):
                confirmed.append(off)
                continue
            if cancelled():
                return CalibrationResult(
                    success=False,
                    message='Detection cancelled.',
                    disc_id=disc_id,
                    track_number=track.number,
                )
            remaining = deadline - time.monotonic()
            duration = max(1.0, float(track.length_sectors) / 75.0)
            if remaining < duration + 2.0:
                confirm_error = 'The confirm read failed.'
                continue
            progress('Confirming offset', 0.90)
            if _confirm_offset_full_track(
                cdparanoia=cdparanoia,
                device=device,
                track=track,
                info=info,
                offset=off,
                db=db,
                tmp_path=tmp_path,
                timeout=min(max(12.0, remaining - 1.0), max(30.0, duration + 8.0)),
            ):
                confirmed.append(off)
            else:
                confirm_error = 'The confirm read failed.'
    if cancelled():
        return CalibrationResult(
            success=False,
            message='Detection cancelled.',
            disc_id=disc_id,
            track_number=confirm_track_number,
        )
    if not confirmed:
        # A frame-450 hit that failed confirm is not discarded silently:
        # the full-track path gets another chance, and the confirm reason
        # is kept if that path also fails.
        if confirm_error:
            log.info('Frame-450 confirm failed: %s', confirm_error)
        return None
    progress('Confirming offset', 0.95)
    return _result_from_matches(
        confirmed,
        disc_id=disc_id,
        track_number=confirm_track_number,
    )


def _try_listed_frame_450(
    device: str,
    info: DiscInfo,
    db: AccurateRipDatabase,
    disc_id: str,
    listed_offset: int,
    *,
    progress,
    cancelled,
    timed_out,
) -> CalibrationResult | None:
    """Check the drive's listed offset on the edge track that can verify its sign."""
    track = _edge_track_for_offset(info, listed_offset)
    if track is None or int(track.length_sectors) < SECTOR_450_READ_END:
        return None
    if not db.frame_450_checksums(track.number):
        return None
    if cancelled():
        return CalibrationResult(
            success=False,
            message='Detection cancelled.',
            disc_id=disc_id,
            track_number=track.number,
        )
    if timed_out():
        return None
    progress('Reading reference audio (track 1 of 1)', 0.18)
    start = int(track.start_sector) + SECTOR_450_READ_START
    end = int(track.start_sector) + SECTOR_450_READ_END
    samples = _read_cdda_span(device, start, end)
    if samples is None:
        return None
    targets = {crc for crc, _conf in db.frame_450_checksums(track.number)}
    hits = scan_checksum_450_offsets(
        samples,
        targets,
        window_start_sample=SECTOR_450_READ_START * SAMPLES_PER_SECTOR,
        scan=SECTOR_450_SCAN,
    )
    progress('Checking offsets', 0.70)
    if int(listed_offset) not in {int(hit) for hit in hits}:
        return None
    if cancelled():
        return CalibrationResult(
            success=False,
            message='Detection cancelled.',
            disc_id=disc_id,
            track_number=track.number,
        )
    progress('Confirming offset', 0.82)
    if not _confirm_frame_450_window(device, track, db, int(listed_offset)):
        return None
    progress('Confirming offset', 0.95)
    return _result_from_matches(
        [int(listed_offset)],
        disc_id=disc_id,
        track_number=track.number,
    )


def _edge_track_for_offset(info: DiscInfo, offset: int) -> TrackInfo | None:
    """Track whose AccurateRip skip window can verify *offset*'s sign."""
    tracks = sorted(info.tracks, key=lambda track: track.number)
    if not tracks:
        return None
    if int(offset) > 0:
        return tracks[-1]
    if int(offset) < 0:
        return tracks[0]
    return min(tracks, key=lambda track: (track.length_sectors, track.number))


def _frame_450_agreement_count(
    track_matches: Mapping[int, list[tuple[int, int]] | list[int]],
    offset: int,
) -> int:
    count = 0
    for hits in track_matches.values():
        values = {int(item[0] if isinstance(item, tuple) else item) for item in hits}
        if int(offset) in values:
            count += 1
    return count


def _confirm_frame_450_window(
    device: str,
    track: TrackInfo,
    db: AccurateRipDatabase,
    offset: int,
) -> bool:
    """Burst re-read the frame-450 window and check that track's checksum."""
    if int(track.length_sectors) < SECTOR_450_READ_END:
        return False
    targets = {crc for crc, _conf in db.frame_450_checksums(track.number) if crc}
    if not targets:
        return False
    start = int(track.start_sector) + SECTOR_450_READ_START
    end = int(track.start_sector) + SECTOR_450_READ_END
    samples = _read_cdda_span(device, start, end)
    if samples is None:
        return False
    from ready2rip.accuraterip import compute_checksum_450

    crc = compute_checksum_450(
        samples,
        sample_offset=int(offset),
        window_start_sample=SECTOR_450_READ_START * SAMPLES_PER_SECTOR,
    )
    return crc in targets


def _fallback_can_stop(
    offsets: list[int],
    track: TrackInfo,
    info: DiscInfo,
    track_matches: Mapping[int, list[tuple[int, int]] | list[int]],
) -> bool:
    """Stop the fallback once an edge track confirms, or two tracks agree."""
    if len(track_matches) >= 2 and _offsets_matching_enough_tracks(track_matches):
        return True
    if not offsets:
        return False
    for offset in offsets:
        edge = _edge_track_for_offset(info, int(offset))
        if edge is None or int(edge.number) != int(track.number):
            return False
    return True


def _fetch_database_cancellable(ids, cancelled: CancelCb):
    """Fetch AccurateRip data and notice Cancel without waiting out the HTTP timeout."""
    box: dict[str, object] = {}

    def work() -> None:
        try:
            box['result'] = fetch_database(ids)
        except BaseException as exc:
            box['error'] = exc

    thread = threading.Thread(target=work, name='ready2rip-ar-fetch', daemon=True)
    thread.start()
    while thread.is_alive():
        if cancelled():
            raise CalibrationCancelled
        thread.join(0.05)
    if cancelled():
        raise CalibrationCancelled
    error = box.get('error')
    if isinstance(error, BaseException):
        raise error
    return box['result']


def _targets_for_track(db: AccurateRipDatabase, track_number: int) -> set[int]:
    entries = db.by_track.get(track_number) or []
    return {checksum for checksum, conf in entries if conf > 0}


def _scan_timeout_sec(track: TrackInfo | None, remaining: float) -> float:
    """Scale the offset-scan timeout with track length, inside the budget."""
    duration = 0.0
    if track is not None:
        duration = max(0.0, float(track.length_sectors) / 75.0)
    scaled = _SCAN_SEC_PER_FOUR_MIN * (duration / _FOUR_MIN_SEC) if duration else 45.0
    budget = max(5.0, float(remaining) - 2.0)
    return max(5.0, min(budget, max(15.0, scaled)))


def _scan_offsets(
    samples,
    track_number: int,
    total_tracks: int,
    targets: set[int],
    db: AccurateRipDatabase,
    *,
    deadline: float,
    on_progress: ProgressCb | None = None,
    should_cancel: CancelCb | None = None,
    track: TrackInfo | None = None,
    listed_offset: int | None = None,
) -> list[tuple[int, int]]:
    """Return every matching ``(offset, confidence)``.

    A listed drive offset is checked first and returned immediately on a
    high-confidence AccurateRip match. Otherwise popular offsets, the ±5
    fine-tune pass, and the full ±2000 scan run in the C helper. If that
    helper is missing, times out, or finds nothing, the same full range runs
    in a separate Python process.
    """

    def remaining() -> float:
        return deadline - time.monotonic()

    def cancelled() -> bool:
        return should_cancel is not None and should_cancel()

    if cancelled() or remaining() < 3:
        return []

    if listed_offset is not None:
        if on_progress is not None:
            on_progress('Checking offsets', 0.46)
        listed_hit = _match_listed_offset(
            samples,
            track_number,
            total_tracks,
            int(listed_offset),
            db,
        )
        if listed_hit is not None:
            return [listed_hit]
        if cancelled() or remaining() < 3:
            return []

    timeout = _scan_timeout_sec(track, remaining())
    if on_progress is not None:
        on_progress('Checking popular offsets', 0.48)

    raw_hits: list[tuple[int, int, int]] | None = None
    helper = _ensure_native_helper()
    with tempfile.TemporaryDirectory(prefix='ready2rip-ars-') as tmp:
        raw_path = Path(tmp) / 'samples.u32'
        raw_path.write_bytes(samples.tobytes())
        if helper is not None:
            popular = _run_native_scan(
                helper,
                raw_path,
                len(samples),
                track_number,
                total_tracks,
                targets,
                timeout=timeout,
                offsets=POPULAR_OFFSETS,
                fine=5,
            )
            if cancelled():
                return []
            full = None
            if remaining() >= 3:
                if on_progress is not None:
                    on_progress('Scanning full offset range', 0.72)
                full = _run_native_scan(
                    helper,
                    raw_path,
                    len(samples),
                    track_number,
                    total_tracks,
                    targets,
                    timeout=_scan_timeout_sec(track, remaining()),
                    lo=-FULL_OFFSET_SCAN,
                    hi=FULL_OFFSET_SCAN,
                )
            if popular is not None and full is not None:
                raw_hits = [*popular, *full]
            elif popular:
                raw_hits = list(popular)
            elif full:
                raw_hits = list(full)

        # Native miss, timeout, or unavailable: full ±2000 fallback out of process.
        if not raw_hits:
            if cancelled() or remaining() < 3:
                return []
            if on_progress is not None:
                on_progress('Retrying offset scan', 0.88)
            raw_hits = _run_python_scan(
                raw_path,
                len(samples),
                track_number,
                total_tracks,
                targets,
                timeout=_scan_timeout_sec(track, remaining()),
            )

    hits: list[tuple[int, int]] = []
    for off, v1, v2 in raw_hits or []:
        match = db.best_match(track_number, v1, v2)
        if match.confidence.name == 'MATCH':
            hits.append((int(off), int(match.confidence_count)))
    return _unique_offset_hits(hits)


def _parse_scan_output(stdout: str) -> list[tuple[int, int, int]] | None:
    """Parse MATCH lines. ``None`` means the helper produced no usable output."""
    lines = (stdout or '').strip().splitlines()
    if not lines:
        return None
    hits: list[tuple[int, int, int]] = []
    saw_none = False
    for line in lines:
        parts = line.split()
        if not parts:
            continue
        if parts[0] == 'NONE':
            saw_none = True
            continue
        if parts[0] != 'MATCH' or len(parts) < 4:
            continue
        hits.append((int(parts[1]), int(parts[2], 16), int(parts[3], 16)))
    if hits:
        return hits
    if saw_none:
        return []
    return None


def _run_native_scan(
    helper: Path,
    raw_path: Path,
    n_samples: int,
    track_number: int,
    total_tracks: int,
    targets: set[int],
    *,
    timeout: float,
    offsets: tuple[int, ...] | list[int] | None = None,
    fine: int = 0,
    lo: int = -FULL_OFFSET_SCAN,
    hi: int = FULL_OFFSET_SCAN,
) -> list[tuple[int, int, int]] | None:
    """Run ``ar_offset_scan``. ``None`` means the helper failed or timed out."""
    target_args = [f'{t:08x}' for t in sorted(targets)]
    if offsets is not None:
        cmd = [
            str(helper),
            '--offsets',
            ','.join(str(int(off)) for off in offsets),
            '--fine',
            str(int(fine)),
            str(raw_path),
            str(n_samples),
            str(track_number),
            str(total_tracks),
            *target_args,
        ]
    else:
        cmd = [
            str(helper),
            str(raw_path),
            str(n_samples),
            str(track_number),
            str(total_tracks),
            str(int(lo)),
            str(int(hi)),
            '1',
            *target_args,
        ]
    try:
        completed = _run_calibration_tool(cmd, timeout=max(5.0, float(timeout)))
    except CalibrationCancelled:
        raise
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning('Native offset scan failed: %s', exc)
        return None
    if completed.returncode != 0:
        log.warning(
            'Native offset scan exit %s: %s',
            completed.returncode,
            completed.stderr,
        )
        return None
    return _parse_scan_output(completed.stdout or '')


def _python_scan_env() -> dict[str, str]:
    """Environment so a fallback child can import ``ready2rip``."""
    env = os.environ.copy()
    package_root = str(Path(__file__).resolve().parent.parent)
    current = env.get('PYTHONPATH', '')
    env['PYTHONPATH'] = package_root if not current else package_root + os.pathsep + current
    return env


def _run_python_scan(
    raw_path: Path,
    n_samples: int,
    track_number: int,
    total_tracks: int,
    targets: set[int],
    *,
    timeout: float,
) -> list[tuple[int, int, int]]:
    """Full ±2000 scan in a separate Python process."""
    cmd = [
        sys.executable,
        '-c',
        'from ready2rip.drive_setup import _python_scan_main; raise SystemExit(_python_scan_main())',
        str(raw_path),
        str(n_samples),
        str(track_number),
        str(total_tracks),
        str(-FULL_OFFSET_SCAN),
        str(FULL_OFFSET_SCAN),
        *[f'{t:08x}' for t in sorted(targets)],
    ]
    try:
        completed = _run_calibration_tool(
            cmd,
            timeout=max(5.0, float(timeout)),
            env=_python_scan_env(),
        )
    except CalibrationCancelled:
        raise
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning('Python offset scan failed: %s', exc)
        return []
    if completed.returncode != 0:
        log.warning('Python offset scan exit %s: %s', completed.returncode, completed.stderr)
        return []
    return _parse_scan_output(completed.stdout or '') or []


def _confirm_inset_sectors(sample_offset: int) -> int:
    """Sectors to keep between a signed confirm window and the track edge."""
    off = int(sample_offset)
    if off == 0:
        return 0
    sectors = (abs(off) + SAMPLES_PER_SECTOR - 1) // SAMPLES_PER_SECTOR
    return sectors + _CONFIRM_INSET_EXTRA_SECTORS


def _match_listed_offset(
    samples,
    track_number: int,
    total_tracks: int,
    offset: int,
    db: AccurateRipDatabase,
) -> tuple[int, int] | None:
    """Return ``(offset, confidence)`` when *offset* is a high-confidence match."""
    try:
        v1, v2 = compute_checksums_samples(
            samples,
            int(track_number),
            int(total_tracks),
            sample_offset=int(offset),
        )
    except ValueError:
        return None
    match = db.best_match(int(track_number), v1, v2)
    if match.confidence != AccurateRipConfidence.MATCH:
        return None
    if int(match.confidence_count) < _LISTED_MATCH_CONFIDENCE:
        return None
    return int(offset), int(match.confidence_count)


def _confirm_span_sectors(
    track: TrackInfo,
    *,
    track_count: int,
    sample_offset: int,
    sector_count: int = _CONFIRM_SPAN_SECTORS,
) -> tuple[int, int]:
    """Absolute ``[start, end)`` sectors for a short burst confirm extract.

    The window stays inside the track by ``ceil(abs(offset) / 588) + 2``
    sectors so ``cd-paranoia -O`` never asks for a lead-in or lead-out read.
    Negative offsets start after the track beginning; positive offsets end
    before the track end.
    """
    off = int(sample_offset)
    margin = (abs(off) + SAMPLES_PER_SECTOR - 1) // SAMPLES_PER_SECTOR
    n = max(int(sector_count), _AR_SKIP_SECTORS + margin + 8)
    length = max(1, int(track.length_sectors))
    start0 = int(track.start_sector)
    end0 = start0 + length
    inset = min(_confirm_inset_sectors(off), max(0, length - 1))
    n = min(n, max(1, length - inset))
    if off < 0:
        start = start0 + inset
        # Disc sector 0 is the lead-in boundary for a negative offset.
        if start <= 0:
            start = 1
        end = min(end0, start + n)
    elif off > 0:
        end = end0 - inset
        start = max(start0, end - n)
    elif int(track.number) == int(track_count):
        end = end0
        start = max(start0, end - n)
    else:
        start = start0
        end = min(end0, start + n)
    if end <= start:
        start = start0 if off >= 0 else max(start0, 1)
        end = min(end0, start + 1)
    return start, end


def _software_offset_span(
    burst_samples,
    *,
    track_start_sector: int,
    span_start: int,
    span_end: int,
    sample_offset: int,
) -> list[int]:
    """Expected uint32 frames for a span after applying *sample_offset* in software."""
    rel0 = (int(span_start) - int(track_start_sector)) * 588
    n_frames = (int(span_end) - int(span_start)) * 588
    off = int(sample_offset)
    n_burst = len(burst_samples)
    out: list[int] = []
    for j in range(n_frames):
        src = rel0 + j + off
        out.append(int(burst_samples[src]) if 0 <= src < n_burst else 0)
    return out


def _span_samples_match(expected: list[int], actual, *, slack: int) -> bool:
    """True when *actual* matches *expected*, ignoring *slack* frames at each edge."""
    n_exp = len(expected)
    n_act = len(actual)
    if n_exp <= 0 or n_act <= 0:
        return False
    n = min(n_exp, n_act)
    edge = max(0, min(int(slack), n // 4))
    lo = edge
    hi = n - edge
    if hi <= lo:
        lo, hi = 0, n
    mismatches = 0
    for i in range(lo, hi):
        if int(actual[i]) != int(expected[i]):
            mismatches += 1
    checked = hi - lo
    # Allow up to 0.5% mismatches inside the compared window (drive jitter).
    return mismatches * 200 <= checked


def _run_secure_extract(cmd: list[str], wav_path: Path, *, timeout: float) -> bool:
    """Run a secure extract. If ``-X`` aborts the read, retry once without it."""
    try:
        wav_path.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        _run_calibration_tool(cmd, check=True, timeout=timeout)
    except CalibrationCancelled:
        raise
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        log.warning('Secure offset confirm extract failed: %s', exc)
        if '-X' not in cmd:
            return False
        retry = [part for part in cmd if part != '-X']
        log.info('Retrying secure confirm read without -X')
        try:
            wav_path.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            _run_calibration_tool(retry, check=True, timeout=timeout)
        except CalibrationCancelled:
            raise
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as retry_exc:
            log.warning('Secure offset confirm retry without -X failed: %s', retry_exc)
            return False
    return wav_path.is_file() and wav_path.stat().st_size >= 1000


def _confirm_offset_full_track(
    *,
    cdparanoia: str,
    device: str,
    track: TrackInfo,
    info: DiscInfo,
    offset: int,
    db: AccurateRipDatabase,
    tmp_path: Path,
    timeout: float,
) -> bool:
    """Re-rip the full track in burst mode with ``-O`` and verify AccurateRip."""
    wav_path = tmp_path / f'confirm-full{int(track.number)}.wav'
    cmd = build_paranoia_argv(
        cdparanoia,
        device,
        mode='burst',
        sample_offset=int(offset),
        force_overread=want_force_overread(int(offset), None),
        quiet=True,
    )
    cmd.extend([str(track.number), str(wav_path)])
    if not _run_secure_extract(cmd, wav_path, timeout=timeout):
        return False
    try:
        samples = load_cdda_wav_samples(wav_path)
        v1, v2 = compute_checksums_samples(
            samples,
            int(track.number),
            info.track_count,
            sample_offset=0,
        )
    except ValueError as exc:
        log.warning('Full-track offset confirm failed: %s', exc)
        return False
    match = db.best_match(int(track.number), v1, v2)
    if match.confidence != AccurateRipConfidence.MATCH:
        log.warning(
            'Full-track offset confirm AR %s for track %s offset %+d',
            match.confidence.name,
            track.number,
            int(offset),
        )
        return False
    return True


def _confirm_candidate_offset(
    offset: int,
    *,
    cdparanoia: str,
    device: str,
    track: TrackInfo,
    info: DiscInfo,
    db: AccurateRipDatabase,
    burst_samples,
    tmp_path: Path,
    deadline: float,
    cancelled: CancelCb,
) -> tuple[bool, str]:
    """Confirm one AccurateRip hit. A failed short read falls back to a full re-rip."""
    if cancelled():
        return False, 'Detection cancelled.'
    timeout = min(_CONFIRM_TIMEOUT_SEC, max(5.0, deadline - time.monotonic()))
    short_ok = False
    if burst_samples is not None:
        short_ok = _confirm_offset_secure(
            cdparanoia=cdparanoia,
            device=device,
            track=track,
            info=info,
            offset=int(offset),
            db=db,
            burst_samples=burst_samples,
            tmp_path=tmp_path,
            timeout=int(timeout),
        )
    if cancelled():
        return False, 'Detection cancelled.'
    if short_ok:
        return True, ''
    edge = _edge_track_for_offset(info, int(offset))
    if edge is None or int(edge.number) != int(track.number):
        return False, 'The confirm read failed.'
    remaining = max(0.0, deadline - time.monotonic())
    duration = max(1.0, float(track.length_sectors) / 75.0)
    # Last resort only, and only when the remaining budget can finish the read.
    if remaining < duration + 2.0:
        return False, 'The confirm read failed.'
    full_timeout = min(max(5.0, remaining - 1.0), max(30.0, duration + 8.0))
    if _confirm_offset_full_track(
        cdparanoia=cdparanoia,
        device=device,
        track=track,
        info=info,
        offset=int(offset),
        db=db,
        tmp_path=tmp_path,
        timeout=max(timeout, full_timeout),
    ):
        return True, ''
    if cancelled():
        return False, 'Detection cancelled.'
    return False, 'The confirm read failed.'


def _confirm_found_offsets(
    found: list[tuple[int, int]],
    *,
    cdparanoia: str,
    device: str,
    track: TrackInfo,
    info: DiscInfo,
    db: AccurateRipDatabase,
    burst_samples,
    tmp_path: Path,
    deadline: float,
    cancelled: CancelCb,
) -> tuple[list[tuple[int, int]], str]:
    """Keep AccurateRip hits that a burst confirm accepts."""
    confirmed: list[tuple[int, int]] = []
    last_error = ''
    for off, conf in found:
        ok, reason = _confirm_candidate_offset(
            off,
            cdparanoia=cdparanoia,
            device=device,
            track=track,
            info=info,
            db=db,
            burst_samples=burst_samples,
            tmp_path=tmp_path,
            deadline=deadline,
            cancelled=cancelled,
        )
        if cancelled() or reason == 'Detection cancelled.':
            return [], 'Detection cancelled.'
        if ok:
            confirmed.append((int(off), int(conf)))
        elif reason:
            last_error = reason
    return confirmed, last_error


def _confirm_offset_secure(
    *,
    cdparanoia: str,
    device: str,
    track: TrackInfo,
    info: DiscInfo,
    offset: int,
    db: AccurateRipDatabase,
    burst_samples,
    tmp_path: Path,
    timeout: int,
) -> bool:
    """Confirm a candidate offset with a short burst ``-O`` span extract.

    Burst discovery can bit-error; a burst re-read of a window inside the track
    must match the software-offset view of the burst audio, and the full-track
    AccurateRip checksum for *offset* must still MATCH.
    """
    off = int(offset)
    span_start, span_end = _confirm_span_sectors(
        track,
        track_count=info.track_count,
        sample_offset=off,
    )
    try:
        v1, v2 = compute_checksums_samples(
            burst_samples,
            int(track.number),
            info.track_count,
            sample_offset=off,
        )
    except ValueError as exc:
        log.warning('Offset confirm AR checksum failed: %s', exc)
        return False
    match = db.best_match(int(track.number), v1, v2)
    if match.confidence != AccurateRipConfidence.MATCH:
        log.warning(
            'Offset confirm AR %s for track %s offset %+d: %s',
            match.confidence.name,
            track.number,
            off,
            match.message,
        )
        return False

    wav_path = tmp_path / f'confirm{int(track.number)}.wav'
    try:
        wav_path.unlink(missing_ok=True)
    except OSError:
        pass

    # Burst confirm, and never --force-overread: the span stays inside the track.
    cmd = build_paranoia_argv(
        cdparanoia,
        device,
        mode='burst',
        sample_offset=off,
        force_overread=False,
        quiet=True,
    )
    try:
        span = absolute_span_arg(span_start, span_end)
    except ValueError as exc:
        log.warning('Offset confirm span: %s', exc)
        return False
    cmd.extend([span, str(wav_path)])
    confirm_timeout = min(_CONFIRM_TIMEOUT_SEC, max(5, int(timeout)))
    if not _run_secure_extract(cmd, wav_path, timeout=confirm_timeout):
        return False
    if not wav_path.is_file() or wav_path.stat().st_size < 1000:
        return False

    try:
        secure_samples = load_cdda_wav_samples(wav_path)
    except ValueError as exc:
        log.warning('Offset confirm WAV load failed: %s', exc)
        return False

    expected = _software_offset_span(
        burst_samples,
        track_start_sector=track.start_sector,
        span_start=span_start,
        span_end=span_end,
        sample_offset=off,
    )
    ok = _span_samples_match(
        expected,
        secure_samples,
        slack=_CONFIRM_EDGE_SLACK_FRAMES,
    )
    if not ok:
        log.warning(
            'Offset confirm PCM mismatch track %s offset %+d '
            'span [%s, %s) (read=%s frames, expected=%s)',
            track.number,
            off,
            span_start,
            span_end,
            len(secure_samples),
            len(expected),
        )
    return ok


def _ensure_native_helper() -> Path | None:
    """Locate or compile the C offset scanner.

    Prefers a user-cache build from the bundled C source so a stale PATH
    binary cannot hide the current scanner. Falls back to ``ar_offset_scan``
    on PATH when the source cannot be built.
    """
    src = Path(__file__).resolve().parent / 'native' / 'ar_offset_scan.c'
    cc = shutil.which('cc') or shutil.which('gcc')
    if src.is_file() and cc:
        cache = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'ready2rip'
        cache.mkdir(parents=True, exist_ok=True)
        binary = cache / 'ar_offset_scan'
        if binary.is_file() and binary.stat().st_mtime >= src.stat().st_mtime:
            return binary
        try:
            cc_cmd = [cc, '-O3', '-o', str(binary), str(src)]
            _run_calibration_tool(cc_cmd, check=True, timeout=60)
        except CalibrationCancelled:
            raise
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            log.warning('Could not build ar_offset_scan: %s', exc)
        else:
            if binary.is_file():
                return binary

    on_path = shutil.which('ar_offset_scan')
    if on_path:
        return Path(on_path)
    return None


def _leadout_lba_for_device(device: str, leadout_lba: int = 0) -> int:
    """Resolve lead-out LBA from *leadout_lba* or a quick TOC probe."""
    lo = int(leadout_lba or 0)
    if lo > 0:
        return lo
    try:
        info = probe_disc(device)
    except Exception as exc:
        log.debug('TOC probe for overread lead-out failed on %s: %s', device, exc)
        return 0
    if info is None:
        return 0
    lo = int(getattr(info, 'leadout_lba', 0) or 0)
    if lo <= 0 and info.tracks:
        last = info.tracks[-1]
        lo = int(last.start_sector) + int(last.length_sectors)
    return max(0, lo)


def probe_and_persist_overread(
    store,
    *,
    device: str,
    leadout_lba: int = 0,
):
    """MMC-probe lead-in/out for *device* and cache the result in *store*."""
    from ready2rip.disc.overread import OverreadCapability, probe_overread

    lo = _leadout_lba_for_device(device, leadout_lba)
    try:
        overread = probe_overread(device, leadout_lba=lo)
    except Exception as exc:
        log.debug('Overread probe failed on %s: %s', device, exc)
        overread = OverreadCapability()
    persist_drive_overread(store, device=device, overread=overread)
    return overread


def _sync_gsettings() -> None:
    try:
        from ready2rip.settings import sync_gsettings
    except ImportError:
        return
    sync_gsettings()


def persist_drive_overread(
    store,
    *,
    device: str,
    overread,
) -> None:
    """Write overread capability into *store* (GSettings / memory)."""
    from ready2rip.disc.enumerate import enumerate_optical_drives
    from ready2rip.drive_profiles import (
        dump_drive_profiles,
        ensure_profile_for_drive,
        parse_drive_profiles,
        profile_key_for_drive,
    )

    store.update(
        drive_overread_lead_in=bool(getattr(overread, 'lead_in', False)),
        drive_overread_lead_out=bool(getattr(overread, 'lead_out', False)),
        drive_overread_probed=True,
        drive_overread_device=device,
    )
    snap = store.get()
    data = parse_drive_profiles(getattr(snap, 'drive_profiles', '') or '')
    drives = enumerate_optical_drives(allow_sgio=False)
    drive = next((d for d in drives if d.device == device), None)
    if drive is not None:
        profile = ensure_profile_for_drive(data, drive)
        profile['overread_lead_in'] = bool(getattr(overread, 'lead_in', False))
        profile['overread_lead_out'] = bool(getattr(overread, 'lead_out', False))
        profile['overread_probed'] = True
        data['selected'] = profile_key_for_drive(data, drive)
        store.update(drive_profiles=dump_drive_profiles(data))
    _sync_gsettings()
    log.info(
        'Saved drive overread for %s: lead_in=%s lead_out=%s',
        device,
        getattr(overread, 'lead_in', False),
        getattr(overread, 'lead_out', False),
    )


def save_calibration(
    store,
    *,
    device: str,
    offset: int | None = None,
    leadout_lba: int = 0,
    source: str = 'detected',
    disc_id: str = '',
    matches: list[int] | None = None,
    listed_offset: int | None = None,
    should_cancel: CancelCb | None = None,
) -> CalibrationResult:
    """Persist sample offset for *device* and probe lead-in/out overread.

    Values are written to GSettings (or the in-memory fallback) so they survive
    app restarts. Overread is measured here (disc is present during Detect).
    Manual offsets are never overwritten by auto-detection.
    """
    if should_cancel is not None and should_cancel():
        return CalibrationResult(success=False, message='Detection cancelled.')
    from ready2rip.disc.enumerate import enumerate_optical_drives
    from ready2rip.drive_offsets import lookup_listed_offset
    from ready2rip.drive_profiles import (
        SOURCE_MANUAL,
        apply_detection_decision,
        decide_detection,
        dump_drive_profiles,
        ensure_profile_for_drive,
        parse_drive_profiles,
        profile_key_for_drive,
        resolved_offset,
    )

    snap = store.get()
    data = parse_drive_profiles(getattr(snap, 'drive_profiles', '') or '')
    drives = enumerate_optical_drives(allow_sgio=False)
    requested = (device or '').strip()
    drive = next((d for d in drives if d.device == requested), None) if requested else None
    # Fall back to the only connected drive solely when no device was named.
    if drive is None and not requested and len(drives) == 1:
        drive = drives[0]
    if requested and drive is None:
        return CalibrationResult(
            success=False,
            message='The selected disc drive is no longer connected.',
        )
    profile = None
    if drive is not None:
        profile = ensure_profile_for_drive(data, drive)
        data['selected'] = profile_key_for_drive(data, drive)

    if source == SOURCE_MANUAL or source == 'manual':
        if profile is not None and offset is not None:
            profile['sample_offset'] = int(offset)
            profile['source'] = SOURCE_MANUAL
            profile['state'] = 'confirmed'
            profile['candidate_offsets'] = []
        store.update(
            drive_sample_offset=int(offset or 0),
            drive_offset_configured=True,
            drive_offset_device=device,
            device=device,
            drive_profiles=dump_drive_profiles(data),
        )
        _sync_gsettings()
        probe_and_persist_overread(store, device=device, leadout_lba=leadout_lba)
        return CalibrationResult(success=True, offset=int(offset or 0), state='confirmed')

    found = list(matches) if matches is not None else ([int(offset)] if offset is not None else [])
    if listed_offset is None and drive is not None:
        listed_offset = lookup_listed_offset(drive.vendor, drive.model)

    decision_result = CalibrationResult(success=False, disc_id=disc_id, matches=found)
    if profile is not None:
        decision = decide_detection(
            profile,
            disc_id=disc_id,
            matches=found,
            listed_offset=listed_offset,
        )
        if decision.action == 'noop':
            off, _src, state = resolved_offset(profile)
            return CalibrationResult(
                success=True,
                offset=off,
                state=state,
                disc_id=disc_id,
                message='Manual offset kept.',
            )
        if decision.action == 'contradict':
            return CalibrationResult(
                success=False,
                offset=decision.offset,
                disc_id=disc_id,
                contradiction=True,
                needs_another_disc=True,
                message='Check with another CD',
            )
        if should_cancel is not None and should_cancel():
            return CalibrationResult(success=False, message='Detection cancelled.')
        apply_detection_decision(profile, decision, disc_id=disc_id)
        store.update(drive_profiles=dump_drive_profiles(data))
        off, _src, state = resolved_offset(profile)
        ready = state in ('listed', 'provisional', 'confirmed')
        store.update(
            drive_sample_offset=int(off),
            drive_offset_configured=ready,
            drive_offset_device=device,
            device=device,
            drive_profiles=dump_drive_profiles(data),
        )
        keep_usable = decision.action == 'candidates' and ready
        decision_result = CalibrationResult(
            success=decision.action in ('save', 'confirm', 'candidates'),
            offset=off if decision.action != 'candidates' or keep_usable else None,
            matches=found,
            disc_id=disc_id,
            state=state if decision.action != 'candidates' or keep_usable else 'unknown',
            needs_another_disc=decision.action == 'candidates' or state == 'provisional',
            message=decision.message,
        )
    elif offset is not None:
        if should_cancel is not None and should_cancel():
            return CalibrationResult(success=False, message='Detection cancelled.')
        store.update(
            drive_sample_offset=int(offset),
            drive_offset_configured=True,
            drive_offset_device=device,
            device=device,
        )
        decision_result = CalibrationResult(
            success=True, offset=int(offset), disc_id=disc_id, state='confirmed'
        )

    _sync_gsettings()
    log.info('Saved drive calibration for %s: offset=%s', device, offset)
    if should_cancel is not None and should_cancel():
        return CalibrationResult(success=False, message='Detection cancelled.')
    if decision_result.success:
        probe_and_persist_overread(store, device=device, leadout_lba=leadout_lba)
    return decision_result


def _python_scan_main(argv: list[str] | None = None) -> int:
    """Subprocess entry: popular offsets, ±5 fine-tune, then ±2000.

    Runs outside the GTK process so a missing C helper cannot stall the UI.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 7:
        print(
            'usage: raw n track total lo hi targets...',
            file=sys.stderr,
        )
        return 2
    raw_path = Path(args[0])
    n_samples = int(args[1])
    track = int(args[2])
    total = int(args[3])
    lo = int(args[4])
    hi = int(args[5])
    targets = {int(item, 16) for item in args[6:]}
    data = raw_path.read_bytes()
    if len(data) < n_samples * 4:
        print('short read', file=sys.stderr)
        return 1
    samples = memoryview(data[: n_samples * 4]).cast('I')

    found: dict[int, tuple[int, int]] = {}

    def consider(offset: int) -> bool:
        v1, v2 = compute_checksums_samples(samples, track, total, sample_offset=offset)
        if v1 in targets or v2 in targets:
            found[int(offset)] = (v1, v2)
            return True
        return False

    for off in POPULAR_OFFSETS:
        if consider(int(off)):
            for fine in range(int(off) - 5, int(off) + 6):
                consider(fine)
    for off in range(lo, hi + 1):
        consider(off)

    if not found:
        print('NONE')
        return 0
    for off in sorted(found):
        v1, v2 = found[off]
        print(f'MATCH {off} {v1:08x} {v2:08x}')
    return 0
