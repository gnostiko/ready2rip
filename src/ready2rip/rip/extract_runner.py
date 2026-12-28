# SPDX-License-Identifier: GPL-3.0-or-later
"""Low-level cdparanoia track and span execution."""

from __future__ import annotations

import logging
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from ready2rip.disc.cache import flush_drive_cache
from ready2rip.disc.data import data_bin_name
from ready2rip.disc.gaps import enrich_pregaps
from ready2rip.disc.overread import (
    OverreadCapability,
    format_overread_progress,
    per_track_overread_read_span,
    probe_overread,
)
from ready2rip.disc.probe import attach_mmc_toc
from ready2rip.i18n import _
from ready2rip.rip.engine_helpers import _extract_timeout
from ready2rip.rip.engine_state import EngineCollaborator
from ready2rip.rip.engine_types import (
    RipProgress,
    RipState,
)
from ready2rip.rip.job_extract import recovery_timeout_seconds
from ready2rip.rip.paranoia_stats import (
    WORDS_PER_SECTOR,
    ParanoiaStats,
)
from ready2rip.rip.secure import (
    RECOVERY_RETRY_SPEEDS,
    SECURE_MIN_WAV_RATIO,
    wav_size_minimum,
)
from ready2rip.rip.wav_trim import trim_wav_to_expected
from ready2rip.settings_defs import normalize_existing_files_policy

log = logging.getLogger('ready2rip.rip.engine')

if TYPE_CHECKING:
    from ready2rip.rip.engine_types import (
        ProgressCallback,
        RipJob,
    )
    from ready2rip.rip.riplog import RipLog


class ExtractRunner(EngineCollaborator):
    def _register_paranoia_proc(self, proc) -> None:
        with self._proc_lock:
            self._procs.add(proc)
            cancelled = self._cancelled
        if cancelled:
            from ready2rip.rip.paranoia_run import stop_process

            stop_process(proc)

    def _unregister_paranoia_proc(self, proc) -> None:
        with self._proc_lock:
            self._procs.discard(proc)

    def _detect_disc_layout(
        self,
        job: RipJob,
        on_progress: ProgressCallback | None,
    ) -> list[str]:
        """Attach ioctl TOC + INDEX 00 pregaps. Non-fatal on failure."""
        notes: list[str] = []
        disc = job.disc_info
        if disc is None:
            return notes
        if on_progress is not None:
            on_progress(
                RipProgress(
                    track_number=0,
                    state=RipState.PREPARING,
                    fraction=0.0,
                    message=_('Detecting pregaps…'),
                )
            )
        try:
            attach_mmc_toc(disc)
            enrich_pregaps(job.device, disc)
            # Gaps and the TOC already name the detection source and INDEX 00 lengths.
            n_gaps = sum(1 for t in disc.tracks if t.pregap_sectors)
            if n_gaps:
                notes.append(f'INDEX 00 pregaps on {n_gaps} audio track(s)')
            if disc.data_tracks:
                parts = ', '.join(
                    f'#{d.number} {d.cue_mode} session {d.session}' for d in disc.data_tracks
                )
                notes.append(f'Data tracks: {parts}')
        except Exception as exc:
            log.warning('Disc layout detect failed: %s', exc)
            notes.append(f'Pregap detection failed: {exc}')
        return notes

    def _rip_data_tracks(
        self,
        job: RipJob,
        album_dirs: list[Path],
        *,
        notes: list[str],
        rip_log: RipLog | None,
        report: Callable | None = None,
    ) -> tuple[list[tuple[int, Path]], list[Path]]:
        """Extract mixed-mode / CD-Extra data into lossless album folder(s).

        Lossy Also-encode directories are never given a ``.bin`` copy. Returns
        ``(primary_pairs, all_written_paths)``. Raises if ripping data is
        enabled and extract fails.
        """
        disc = job.disc_info
        if not job.rip_data_tracks or disc is None or not disc.data_tracks or not album_dirs:
            return [], []
        if self._cancelled:
            return [], []

        primary = album_dirs[0]
        skip_existing = normalize_existing_files_policy(job.existing_files) == 'skip'
        n_tracks = max(1, len(disc.data_tracks))

        def on_progress(number: int, done: int, total: int, message: str) -> None:
            if report is None:
                return
            idx = 0.0
            for i, dt in enumerate(disc.data_tracks):
                if dt.number == number:
                    idx = i / n_tracks
                    break
            sub = idx + (done / max(1, total)) / n_tracks
            report(RipState.RIPPING, sub, message)

        def data_flush() -> None:
            # Seek away from whatever data span was just read.
            for dt in disc.data_tracks:
                flush_drive_cache(
                    job.device,
                    disc,
                    avoid_start=dt.start_sector,
                    avoid_end=dt.start_sector + dt.length_sectors,
                )
                break

        def complete(path: Path, track) -> bool:
            expected = max(0, int(track.length_sectors)) * 2352
            try:
                return expected > 0 and path.is_file() and path.stat().st_size == expected
            except OSError:
                return False

        def copy_atomic(src: Path, target: Path) -> None:
            partial = target.with_name(f'.{target.name}.partial')
            try:
                shutil.copy2(src, partial)
                partial.replace(target)
            finally:
                try:
                    partial.unlink(missing_ok=True)
                except OSError:
                    pass

        skipped_by_number: dict[int, Path] = {}
        needed = list(disc.data_tracks)
        if skip_existing:
            needed = []
            for track in disc.data_tracks:
                name = data_bin_name(track.number)
                existing = primary / name
                source = next(
                    (folder / name for folder in album_dirs if complete(folder / name, track)),
                    None,
                )
                if source is None:
                    needed.append(track)
                    continue
                if source != existing:
                    primary.mkdir(parents=True, exist_ok=True)
                    copy_atomic(source, existing)
                skipped_by_number[int(track.number)] = existing

        extracted = []
        if needed:
            try:
                if report is not None:
                    report(
                        RipState.RIPPING,
                        0.0,
                        (
                            _('Extracting data tracks (test & copy)…')
                            if job.test_and_copy
                            else _('Extracting data tracks…')
                        ),
                    )
                from ready2rip.rip import engine_extract

                extracted = engine_extract.extract_data_tracks(
                    job.device,
                    needed,
                    primary,
                    on_progress=on_progress,
                    cancelled=lambda: self._cancelled,
                    test_and_copy=job.test_and_copy,
                    max_retries=job.test_copy_max_retries,
                    flush=data_flush if job.test_and_copy else None,
                )
            except Exception as exc:
                if self._cancelled:
                    # Not a failure: the user stopped the rip (partials already removed).
                    return [], []
                raise RuntimeError(f'Data track extract failed: {exc}') from exc

        extracted_by_number = {int(item.track.number): item for item in extracted}

        pairs: list[tuple[int, Path]] = []
        all_paths: list[Path] = []
        updated: list = []
        for track in disc.data_tracks:
            number = int(track.number)
            skipped_path = skipped_by_number.get(number)
            if skipped_path is not None:
                message = f'Skipped existing data track {number:02d}: {skipped_path.name}'
                pairs.append((number, skipped_path))
                all_paths.append(skipped_path)
                updated.append(track)
                notes.append(message)
                if rip_log is not None:
                    entry = rip_log.begin_track(
                        number,
                        title=f'Data ({track.cue_mode})',
                    )
                    entry.filename = skipped_path.name
                    entry.output_path = skipped_path
                    entry.extract_mode = f'raw {track.cue_mode}'
                    entry.status = 'skipped (exists)'
                    entry.notes.append(message)
                continue
            item = extracted_by_number.get(number)
            if item is None:
                continue
            pairs.append((item.track.number, item.path))
            all_paths.append(item.path)
            updated.append(item.track)
            notes.append(item.message)
            if item.retries:
                notes.append(
                    f'Data track {item.track.number:02d}: {item.retries} sector retry(ies)'
                )
            if rip_log is not None:
                entry = rip_log.begin_track(
                    item.track.number,
                    title=f'Data ({item.track.cue_mode})',
                )
                entry.filename = item.path.name
                entry.output_path = item.path
                entry.extract_mode = (
                    f'raw {item.track.cue_mode} (test & copy)'
                    if item.test_crc
                    else f'raw {item.track.cue_mode}'
                )
                entry.test_crc = item.test_crc
                entry.copy_crc = item.crc32
                entry.crc_verified = item.matched if item.test_crc else None
                entry.status = 'OK'
                entry.notes.append(item.message)
        disc.data_tracks = updated

        by_number = {int(track.number): track for track in disc.data_tracks}
        for dest in album_dirs[1:]:
            dest.mkdir(parents=True, exist_ok=True)
            for num, src in pairs:
                copied = dest / src.name
                if copied.resolve() == src.resolve():
                    continue
                track = by_number.get(int(num))
                if not (skip_existing and track is not None and complete(copied, track)):
                    copy_atomic(src, copied)
                all_paths.append(copied)
        return pairs, all_paths

    def _rip_track(
        self,
        device: str,
        track_number: int,
        wav_path: Path,
        *,
        job: RipJob | None = None,
        expected_bytes: int | None = None,
        min_ratio: float = SECURE_MIN_WAV_RATIO,
        force_mode: str | None = None,
        sample_offset: int = 0,
        on_burst: Callable[[], None] | None = None,
        on_extract_progress: Callable[[float], None] | None = None,
        expected_sectors: int = 0,
        read_speed: int | None = None,
    ) -> tuple[str, ParanoiaStats]:
        """Extract one track. Returns ``(mode, paranoia_stats)``.

        First/last disc tracks use an absolute sector span widened into
        lead-in/out when the drive can overread (then trimmed to TOC length).
        Middle tracks keep cdparanoia track-number mode (``-O`` can borrow
        from neighbors).

        *force_mode*:
          - ``None`` — archival secure only
          - ``'burst'`` — burst only (``-Z``)
          - ``'secure'`` — archival secure only (``-X``)
          - ``'recovery'`` — Recovery paranoia, no ``-X``, no Test & Copy
        """
        primary_mode = force_mode if force_mode in ('secure', 'burst', 'recovery') else 'secure'
        edge = None
        disc = job.disc_info if job is not None else None
        if disc is not None and disc.tracks:
            toc = next((t for t in disc.tracks if t.number == track_number), None)
            if toc is not None:
                edge = per_track_overread_read_span(
                    track_no=track_number,
                    track_start=int(toc.start_sector),
                    track_length=int(toc.length_sectors),
                    first_track_no=int(disc.tracks[0].number),
                    last_track_no=int(disc.tracks[-1].number),
                    sample_offset=job.sample_offset if job is not None else sample_offset,
                    overread=job.overread if job is not None else OverreadCapability(),
                )
        if edge is not None:
            read_start, read_end, toc_expected = edge
            progress_bytes = 44 + max(0, read_end - read_start) * 2352
            assert_expected = expected_bytes if expected_bytes is not None else toc_expected
            mode, stats = self._rip_span(
                device,
                read_start,
                read_end,
                wav_path,
                expected_bytes=assert_expected,
                progress_expected_bytes=progress_bytes,
                min_ratio=min_ratio,
                force_mode=primary_mode,
                sample_offset=sample_offset,
                overread=job.overread if job is not None else None,
                on_burst=on_burst,
                on_extract_progress=on_extract_progress,
                read_speed=read_speed if primary_mode != 'burst' else None,
                timeout_secure=(
                    recovery_timeout_seconds(job)
                    if primary_mode == 'recovery' and job is not None
                    else None
                ),
                recovery_timeout_set=primary_mode == 'recovery' and job is not None,
            )
            if assert_expected:
                trim_wav_to_expected(wav_path, int(assert_expected))
            return mode, stats

        if primary_mode == 'recovery' and job is not None:
            primary_timeout = recovery_timeout_seconds(job)
        else:
            primary_timeout = _extract_timeout(expected_bytes, mode=primary_mode)
        burst_timeout = _extract_timeout(expected_bytes, mode='burst')
        expected_frames = max(0, int(expected_sectors)) * WORDS_PER_SECTOR

        overread_cap = job.overread if job is not None else None

        def run_primary() -> ParanoiaStats:
            return self._run_cdparanoia(
                device,
                track_number,
                wav_path,
                mode=primary_mode if primary_mode != 'burst' else 'secure',
                timeout=primary_timeout,
                allow_nonzero=True,
                sample_offset=sample_offset,
                overread=overread_cap,
                on_extract_progress=on_extract_progress,
                expected_frames=expected_frames,
                expected_bytes=expected_bytes,
                read_speed=read_speed if primary_mode not in ('burst',) else None,
            )

        def run_burst() -> ParanoiaStats:
            return self._run_cdparanoia(
                device,
                track_number,
                wav_path,
                mode='burst',
                timeout=burst_timeout,
                allow_nonzero=True,
                sample_offset=sample_offset,
                overread=overread_cap,
                on_extract_progress=on_extract_progress,
                expected_frames=expected_frames,
                expected_bytes=expected_bytes,
            )

        return self._dispatch_extract(
            wav_path,
            track_number=track_number,
            expected_bytes=expected_bytes,
            min_ratio=min_ratio,
            primary_mode=primary_mode,
            recovery_timeout=primary_timeout,
            run_primary=run_primary,
            run_burst=run_burst,
            run_recovery_at_speed=lambda speed: self._run_cdparanoia(
                device,
                track_number,
                wav_path,
                mode='recovery',
                timeout=speed[1],
                allow_nonzero=True,
                sample_offset=sample_offset,
                overread=overread_cap,
                on_extract_progress=on_extract_progress,
                expected_frames=expected_frames,
                expected_bytes=expected_bytes,
                read_speed=speed[0],
            ),
            on_burst=on_burst,
            what=f'track {track_number}',
        )

    def _probe_job_overread(
        self,
        job: RipJob,
        on_progress: ProgressCallback | None,
    ) -> None:
        """Fill ``job.overread`` via MMC READ CD on the rip worker thread."""
        if on_progress is not None:
            on_progress(
                RipProgress(
                    track_number=0,
                    state=RipState.PREPARING,
                    fraction=0.01,
                    message=_('Probing drive overread…'),
                )
            )
        disc = job.disc_info
        leadout = int(getattr(disc, 'leadout_lba', 0) or 0) if disc else 0
        if leadout <= 0 and disc is not None and disc.tracks:
            last = disc.tracks[-1]
            leadout = int(last.start_sector) + int(last.length_sectors)
        try:
            job.overread = probe_overread(job.device, leadout_lba=leadout)
        except Exception as exc:
            log.debug('Overread probe failed: %s', exc)
            job.overread = OverreadCapability()
        # Keep Drive settings in sync with the live probe.
        try:
            from ready2rip.drive_setup import persist_drive_overread
            from ready2rip.settings import SettingsStore

            persist_drive_overread(
                SettingsStore(),
                device=job.device,
                overread=job.overread,
            )
        except Exception as exc:
            log.debug('Could not persist overread probe: %s', exc)
        if on_progress is not None:
            on_progress(
                RipProgress(
                    track_number=0,
                    state=RipState.PREPARING,
                    fraction=0.02,
                    message=format_overread_progress(int(job.sample_offset), job.overread),
                )
            )

    def _rip_span(
        self,
        device: str,
        start_sector: int,
        end_sector: int,
        wav_path: Path,
        *,
        expected_bytes: int | None = None,
        progress_expected_bytes: int | None = None,
        min_ratio: float = SECURE_MIN_WAV_RATIO,
        force_mode: str | None = None,
        sample_offset: int = 0,
        overread: OverreadCapability | None = None,
        on_burst: Callable[[], None] | None = None,
        on_extract_progress: Callable[[float], None] | None = None,
        timeout_secure: int | None = None,
        timeout_burst: int | None = None,
        read_speed: int | None = None,
        recovery_timeout_set: bool = False,
    ) -> tuple[str, ParanoiaStats]:
        """Extract a sector span (Copy Image / continuous audio).

        *expected_bytes* gates WAV completeness (TOC size).
        *progress_expected_bytes* should match the actual read span when
        overread widens the extract (defaults to *expected_bytes*).
        """
        primary_mode = force_mode if force_mode in ('secure', 'burst', 'recovery') else 'secure'
        if timeout_secure is None and not (primary_mode == 'recovery' and recovery_timeout_set):
            timeout_secure = (
                None
                if primary_mode == 'recovery'
                else _extract_timeout(expected_bytes, mode=primary_mode)
            )
        if timeout_burst is None:
            timeout_burst = _extract_timeout(expected_bytes, mode='burst')
        expected_frames = max(0, int(end_sector) - int(start_sector)) * WORDS_PER_SECTOR
        progress_bytes = (
            expected_bytes if progress_expected_bytes is None else progress_expected_bytes
        )

        def run_primary() -> ParanoiaStats:
            return self._run_cdparanoia_span(
                device,
                start_sector,
                end_sector,
                wav_path,
                mode=primary_mode if primary_mode != 'burst' else 'secure',
                timeout=timeout_secure,
                allow_nonzero=True,
                sample_offset=sample_offset,
                overread=overread,
                on_extract_progress=on_extract_progress,
                expected_frames=expected_frames,
                expected_bytes=progress_bytes,
                read_speed=read_speed if primary_mode != 'burst' else None,
            )

        def run_burst() -> ParanoiaStats:
            return self._run_cdparanoia_span(
                device,
                start_sector,
                end_sector,
                wav_path,
                mode='burst',
                timeout=timeout_burst,
                allow_nonzero=True,
                sample_offset=sample_offset,
                overread=overread,
                on_extract_progress=on_extract_progress,
                expected_frames=expected_frames,
                expected_bytes=progress_bytes,
            )

        return self._dispatch_extract(
            wav_path,
            track_number=0,
            expected_bytes=expected_bytes,
            min_ratio=min_ratio,
            primary_mode=primary_mode,
            recovery_timeout=timeout_secure,
            run_primary=run_primary,
            run_burst=run_burst,
            run_recovery_at_speed=lambda speed: self._run_cdparanoia_span(
                device,
                start_sector,
                end_sector,
                wav_path,
                mode='recovery',
                timeout=speed[1],
                allow_nonzero=True,
                sample_offset=sample_offset,
                overread=overread,
                on_extract_progress=on_extract_progress,
                expected_frames=expected_frames,
                expected_bytes=progress_bytes,
                read_speed=speed[0],
            ),
            on_burst=on_burst,
            what=f'span [{start_sector}, {end_sector})',
        )

    def _dispatch_extract(
        self,
        wav_path: Path,
        *,
        track_number: int,
        expected_bytes: int | None,
        min_ratio: float,
        primary_mode: str,
        recovery_timeout: int | None,
        run_primary: Callable[[], ParanoiaStats],
        run_burst: Callable[[], ParanoiaStats],
        run_recovery_at_speed,
        on_burst: Callable[[], None] | None,
        what: str,
    ) -> tuple[str, ParanoiaStats]:
        """Shared Burst / Recovery / Secure dispatch for track and span extracts."""
        if primary_mode == 'burst':
            if on_burst is not None:
                on_burst()
            try:
                if wav_path.exists():
                    wav_path.unlink()
            except OSError:
                pass
            burst_stats = run_burst()
            self._assert_wav_ok(
                wav_path,
                track_number,
                expected_bytes=expected_bytes,
                min_ratio=max(0.5, min_ratio * 0.85),
                label='burst',
            )
            return 'burst', burst_stats

        if primary_mode == 'recovery':
            return self._extract_recovery_with_retries(
                wav_path,
                track_number=track_number,
                expected_bytes=expected_bytes,
                min_ratio=min_ratio,
                timeout=recovery_timeout,
                run_at_speed=run_recovery_at_speed,
            )

        return self._finish_secure_pass(
            wav_path,
            track_number=track_number,
            expected_bytes=expected_bytes,
            min_ratio=min_ratio,
            run_primary=run_primary,
            what=what,
        )

    def _extract_recovery_with_retries(
        self,
        wav_path: Path,
        *,
        track_number: int,
        expected_bytes: int | None,
        min_ratio: float,
        timeout: int | None,
        run_at_speed,
        check_wav: bool = True,
        raise_last: bool = False,
        unlink: bool = True,
        speeds: tuple[int | None, ...] | None = None,
        keep_trying_after_deadline: bool = False,
        log_retries: bool = True,
    ) -> tuple[str, ParanoiaStats]:
        """Recovery pass, then 8x and 4x if a pass stalls or fails.

        *timeout* is the whole-track budget in seconds, or None for no limit.
        """
        if speeds is None:
            speeds = (None, *RECOVERY_RETRY_SPEEDS)
        deadline = None if timeout is None else time.monotonic() + int(timeout)
        last_exc: Exception | None = None
        last_err: str | None = None
        for attempt, speed in enumerate(speeds):
            if self._cancelled:
                raise RuntimeError('Rip cancelled')
            remaining: int | None
            if deadline is None:
                remaining = None
            else:
                remaining = int(deadline - time.monotonic())
                if remaining <= 0 and not keep_trying_after_deadline:
                    raise RuntimeError(
                        f'Recovery timed out for track {track_number}'
                        if track_number
                        else 'Recovery timed out'
                    )
            if unlink:
                try:
                    if wav_path.exists():
                        wav_path.unlink()
                except OSError:
                    pass
            try:
                stats = run_at_speed((speed, remaining))
                if check_wav:
                    self._assert_wav_ok(
                        wav_path,
                        track_number,
                        expected_bytes=expected_bytes,
                        min_ratio=min_ratio,
                        label='recovery',
                    )
                return 'recovery', stats
            except Exception as exc:
                if self._cancelled:
                    raise
                last_exc = exc
                last_err = str(exc)
                if log_retries and attempt + 1 < len(speeds):
                    log.info(
                        'Recovery pass failed for track %s at %s; retrying slower',
                        track_number or 'span',
                        'default speed' if speed is None else f'{speed}x',
                    )
        if raise_last and last_exc is not None:
            raise last_exc
        raise RuntimeError(
            f'Recovery rip failed for track {track_number}: {last_err}'
            if track_number
            else f'Recovery rip failed: {last_err}'
        )

    def _finish_secure_pass(
        self,
        wav_path: Path,
        *,
        track_number: int,
        expected_bytes: int | None,
        min_ratio: float,
        run_primary: Callable[[], ParanoiaStats],
        what: str,
    ) -> tuple[str, ParanoiaStats]:
        """Secure extract. Reject aborted or incomplete passes."""
        primary_err: str | None = None
        primary_stats = ParanoiaStats()
        mode_label = 'secure'

        # Prefer a complete primary WAV even when cdparanoia exits non-zero
        # (e.g. -X after exhausted retries — file may still be full length).
        try:
            primary_stats = run_primary()
            self._assert_wav_ok(
                wav_path,
                track_number,
                expected_bytes=expected_bytes,
                min_ratio=min_ratio,
            )
            # -X abort / hard skip with incomplete recovery: treat as failure
            # even when the file is large enough to pass the size check.
            if self._secure_pass_aborted(primary_stats, wav_path, expected_bytes):
                raise RuntimeError(
                    f'{mode_label.capitalize()} pass aborted or incomplete after skips '
                    f'(exit {primary_stats.exit_code})'
                )
            return mode_label, primary_stats
        except Exception as exc:
            if self._cancelled:
                raise
            primary_err = str(exc)
            log.warning('%s rip failed for %s: %s', mode_label.capitalize(), what, primary_err)
            # Keep a full-size primary file if we already have one *and*
            # paranoia did not report an abort-with-skips situation.
            if not self._secure_pass_aborted(primary_stats, wav_path, expected_bytes):
                try:
                    self._assert_wav_ok(
                        wav_path,
                        track_number,
                        expected_bytes=expected_bytes,
                        min_ratio=min_ratio,
                    )
                    log.info(
                        '%s: accepting %s WAV despite cdparanoia error',
                        what,
                        mode_label,
                    )
                    return mode_label, primary_stats
                except Exception:
                    log.debug('%s: %s WAV not usable after error', what, mode_label, exc_info=True)

        raise RuntimeError(f'{mode_label.capitalize()} rip failed for {what}: {primary_err}')

    def _assert_wav_ok(
        self,
        wav_path: Path,
        track_number: int,
        *,
        expected_bytes: int | None,
        min_ratio: float,
        label: str = 'secure',
    ) -> None:
        if not wav_path.is_file():
            raise RuntimeError(f'{label} extraction produced no file for track {track_number}')
        size = wav_path.stat().st_size
        if size < 1000:
            raise RuntimeError(f'{label} extraction produced empty data for track {track_number}')
        if expected_bytes and expected_bytes > 0:
            minimum = wav_size_minimum(expected_bytes, min_ratio)
            if size < minimum:
                got_pct = (100.0 * size / expected_bytes) if expected_bytes else 0.0
                if float(min_ratio) >= 1.0:
                    need = 'exact TOC length'
                else:
                    need = f'≥{min_ratio:.1%} of TOC length'
                raise RuntimeError(
                    f'{label} extraction incomplete for track {track_number}: '
                    f'{size} bytes < {minimum} required '
                    f'(got {got_pct:.1f}% of {expected_bytes} CDDA bytes; need {need})'
                )

    @staticmethod
    def _secure_pass_aborted(
        stats: ParanoiaStats,
        wav_path: Path,
        expected_bytes: int | None,
    ) -> bool:
        """True when a size-OK secure pass is still aborted or incomplete.

        cdparanoia with ``-X`` can leave a large but truncated WAV after skips;
        reject hard errors even when the process "finished".
        """
        # Any hard paranoia counters → do not trust secure (exit 0 or not).
        if stats.hard_errors > 0:
            return True
        if stats.exit_code not in (None, 0):
            if expected_bytes and expected_bytes > 1000 and wav_path.is_file():
                try:
                    size = wav_path.stat().st_size
                except OSError:
                    return True
                # Near-full files after an abort that still pass min_ratio.
                if size < int(expected_bytes * 0.995):
                    return True
            elif expected_bytes and expected_bytes > 1000:
                return True
        return False
