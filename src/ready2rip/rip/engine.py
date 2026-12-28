# SPDX-License-Identifier: GPL-3.0-or-later
"""RipEngine: explicit collaborators for extract, encode, verify, and copy-image."""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

from ready2rip.accuraterip import (
    AccurateRipResult,
    AccurateRipVerifier,
)
from ready2rip.disc.drive_status import locked_tray
from ready2rip.disc.htoa import (
    detect_htoa,
)
from ready2rip.i18n import _
from ready2rip.replaygain import (
    REPLAYGAIN_AUDIO_SUFFIXES,
    ReplayGainTracker,
    apply_replaygain,
)
from ready2rip.rip.artwork_prep import prepare_artwork as _prepare_artwork
from ready2rip.rip.encode_dest import (
    is_lossless_extension,
    is_lossless_format,
)
from ready2rip.rip.engine_copy_image import ImageExtractor
from ready2rip.rip.engine_encode import Encoder
from ready2rip.rip.engine_extract import TrackExtractor
from ready2rip.rip.engine_helpers import _expected_wav_sizes
from ready2rip.rip.engine_paranoia import ParanoiaRunner
from ready2rip.rip.engine_state import EngineState, collaborator_owns
from ready2rip.rip.engine_types import (
    EmbedArtworkSet as EmbedArtworkSet,
)
from ready2rip.rip.engine_types import (
    ProgressCallback as ProgressCallback,
)
from ready2rip.rip.engine_types import (
    RipJob as RipJob,
)
from ready2rip.rip.engine_types import (
    RipProgress as RipProgress,
)
from ready2rip.rip.engine_types import (
    RipResult as RipResult,
)
from ready2rip.rip.engine_types import (
    RipState as RipState,
)
from ready2rip.rip.engine_types import (
    _CrcMismatch,
)
from ready2rip.rip.engine_verify import Verifier
from ready2rip.rip.extract_htoa import HtoaExtractor
from ready2rip.rip.extract_runner import ExtractRunner
from ready2rip.rip.extract_tracks import TrackPass
from ready2rip.rip.finish import _is_htoa_output
from ready2rip.rip.job_extract import fast_first_pass_ready, sync_job_extract_flags
from ready2rip.rip.outcome import (
    evaluate_archival,
    format_done_message,
)
from ready2rip.rip.paranoia_run import stop_process
from ready2rip.rip.plan import (
    ENCODE_EXTENSIONS,
    unique_album_dirs,
)
from ready2rip.rip.progress_map import (
    normalize_unit_weights,
    overall_fraction,
    unit_end_fraction,
)
from ready2rip.rip.progress_pulse import ProgressPulse
from ready2rip.rip.riplog import (
    RipLog,
)
from ready2rip.rip.run_context import RipRunContext
from ready2rip.rip.tmpdir import rip_scratch_dir
from ready2rip.settings_defs import normalize_rip_mode
from ready2rip.tags.writer import TagWriter
from ready2rip.util import find_cdparanoia, validate_device_path

log = logging.getLogger(__name__)


class _RipEngineMeta(type):
    """Expose collaborator methods on the RipEngine class for existing callers."""

    def __getattr__(cls, name: str):
        if name.startswith('__'):
            raise AttributeError(name)
        for owner in (
            Verifier,
            ImageExtractor,
            HtoaExtractor,
            TrackPass,
            ExtractRunner,
            Encoder,
            ParanoiaRunner,
        ):
            if collaborator_owns(owner, name):
                return getattr(owner, name)
        raise AttributeError(f'{cls.__name__} has no attribute {name!r}')


class RipEngine(metaclass=_RipEngineMeta):
    """Coordinates test&copy, HTOA, AccurateRip, encode, tag, ReplayGain, art."""

    EXTENSIONS = ENCODE_EXTENSIONS

    def __init__(self) -> None:
        self.state = EngineState()
        self.verifier = Verifier(self, self.state)
        self.image = ImageExtractor(self, self.state)
        self.extractor = TrackExtractor(self, self.state)
        self.encoder = Encoder(self, self.state)
        self.paranoia = ParanoiaRunner(self, self.state)

    @property
    def _cancelled(self) -> bool:
        return self.state.cancelled

    @_cancelled.setter
    def _cancelled(self, value: bool) -> None:
        self.state.cancelled = bool(value)

    @property
    def _proc_lock(self) -> threading.Lock:
        return self.state.proc_lock

    @property
    def _procs(self) -> set[subprocess.Popen]:
        return self.state.procs

    @property
    def _encode_pending(self):
        return self.state.encode_pending

    @_encode_pending.setter
    def _encode_pending(self, value) -> None:
        self.state.encode_pending = value

    @property
    def _tags(self) -> TagWriter:
        return self.state.tags

    @property
    def _claimed_outputs(self) -> set[Path]:
        return self.state.claimed_outputs

    @_claimed_outputs.setter
    def _claimed_outputs(self, value: set[Path]) -> None:
        self.state.claimed_outputs = value

    @property
    def _dest_memo(self) -> dict[tuple[int, str, str, bool], list]:
        return self.state.dest_memo

    @_dest_memo.setter
    def _dest_memo(self, value: dict[tuple[int, str, str, bool], list]) -> None:
        self.state.dest_memo = value

    def __getattr__(self, name: str):
        """Forward collaborator methods so the public engine API stays intact."""
        if name.startswith('__'):
            raise AttributeError(name)
        for collab in (
            self.__dict__.get('verifier'),
            self.__dict__.get('image'),
            self.__dict__.get('extractor'),
            self.__dict__.get('encoder'),
            self.__dict__.get('paranoia'),
        ):
            if collab is None:
                continue
            if isinstance(collab, TrackExtractor):
                owned = collab.owns(name)
            else:
                owned = collaborator_owns(collab, name)
            if owned:
                return getattr(collab, name)
        raise AttributeError(f'{type(self).__name__!s} has no attribute {name!r}')

    def cancel(self) -> None:
        self._cancelled = True
        with self._proc_lock:
            procs = list(self._procs)
        for proc in procs:
            if proc.poll() is None:
                stop_process(proc)
        # Do not unlink encode destinations here — the worker may still be
        # finishing a prior track already in ``outputs``. finish_pending(abandon)
        # waits for the worker, then drops only unfinished work.

    def run(self, job: RipJob, on_progress: ProgressCallback | None = None) -> RipResult:
        self._cancelled = False
        self._claimed_outputs = set()
        self._dest_memo = {}
        sync_job_extract_flags(job)
        tracks = sorted(n for n in job.track_numbers if n > 0)
        data_only_retry = bool(getattr(job, 'retry_pass', False)) and bool(job.rip_data_tracks)
        if not tracks and not job.rip_htoa and not job.copy_image and not data_only_retry:
            return RipResult(success=False, error=_('No tracks selected'))

        if find_cdparanoia() is None:
            return RipResult(
                success=False,
                error=_('cd-paranoia not found (install libcdio-paranoia)'),
            )

        try:
            job.device = validate_device_path(job.device)
        except ValueError as exc:
            return RipResult(success=False, error=str(exc))

        fmt = (job.encode_format or 'flac').strip().lower()
        if fmt not in self.EXTENSIONS:
            fmt = 'flac'
        base = Path(job.output_directory).expanduser().resolve()

        # CD images + CUE need a lossless/container format.
        if job.copy_image and not is_lossless_format(fmt):
            log.info('Copy Image mode: using FLAC instead of %s', fmt)
            fmt = 'flac'

        missing = self._missing_encoder(fmt)
        if missing:
            return RipResult(success=False, error=missing)
        if job.also_encode and not job.copy_image:
            also_fmt = (job.also_encode_format or 'mp3').strip().lower()
            if also_fmt != fmt:
                also_missing = self._missing_encoder(also_fmt)
                if also_missing:
                    return RipResult(success=False, error=also_missing)

        job.encode_format = fmt
        job.output_directory = base

        # Lock before any drive read. Unlock in finally so Auto-Eject, which
        # runs only after this method returns, sees an unlocked tray.
        with locked_tray(job.device):
            # Probe lead-in/out on the worker thread (not the GTK main loop).
            self._probe_job_overread(job, on_progress)

            layout_notes = self._detect_disc_layout(job, on_progress)

            if job.copy_image:
                return self._run_copy_image(job, base, fmt, on_progress, layout_notes=layout_notes)

            ctx_or_err = self._stage_setup_destinations(
                job, tracks, layout_notes=layout_notes, on_progress=on_progress
            )
            if isinstance(ctx_or_err, RipResult):
                return ctx_or_err
            ctx = ctx_or_err

            try:
                with rip_scratch_dir(job.output_directory) as tmp_path:
                    ctx.tmp_path = tmp_path
                    self._stage_htoa(ctx)
                    self._stage_tracks(ctx)
                    if self._cancelled:
                        ctx.close_rg_tracker()
                        return ctx.cancelled()
                    if ctx.early_stop_track is None:
                        self._stage_data_tracks(ctx)
                    self._stage_retry_siblings(ctx)
                    self._stage_replaygain(ctx)
                    self._stage_cue(ctx)
            except Exception as exc:
                # Cancel kills cd-paranoia / aborts reads mid-flight, so whatever
                # raised is the cancel itself — report it as one, not as a failure.
                was_cancelled = self._cancelled
                ctx.close_rg_tracker()
                if was_cancelled:
                    log.info('Rip cancelled (%s)', exc)
                    return ctx.cancelled()
                log.exception('Rip failed')
                return ctx.failed(exc)

            if self._cancelled:
                ctx.close_rg_tracker()
                return ctx.cancelled()

            ctx.close_rg_tracker()
            return self._stage_finish(ctx, on_progress=on_progress)

    def _stage_setup_destinations(
        self,
        job: RipJob,
        tracks: list[int],
        *,
        layout_notes: list[str],
        on_progress: ProgressCallback | None,
    ) -> RipRunContext | RipResult:
        """Create output folders, artwork, AR verifier, and progress reporter."""
        notes: list[str] = list(layout_notes)
        expected_sizes = _expected_wav_sizes(job.disc_info)

        rip_log: RipLog | None = None
        if job.write_rip_log:
            rip_log = RipLog()
            rip_log.configure_from_job(job)

        self._reserve_album_destinations(
            job, [*tracks, *(getattr(job, 'retry_album_tracks', None) or [])]
        )
        first_for_paths = tracks[0] if tracks else 1
        try:
            # Setup needs the album folder even when Skip would drop track 1.
            dests0 = self._probe_destinations_for_track(job, first_for_paths)
            self._ensure_destination_dirs(dests0)
        except OSError as exc:
            return RipResult(
                success=False,
                error=_('Cannot create output folder(s): {error}').format(error=exc),
            )
        meta_dir0 = dests0[0].meta_dir
        primary_audio_dir = dests0[0].album_dir
        album_dir = primary_audio_dir
        for dest in dests0:
            target_note = f'Encode target: {dest.format.upper()} → {dest.album_dir}'
            notes.append(target_note)
            if rip_log is not None:
                rip_log.notes.append(target_note)

        htoa_info = detect_htoa(job.disc_info) if job.rip_htoa else None
        data_tracks = (
            list(job.disc_info.data_tracks)
            if job.rip_data_tracks and job.disc_info is not None
            else []
        )
        weight_sectors: list[int] = []
        if htoa_info is not None:
            weight_sectors.append(int(htoa_info.length_sectors))
        for track_no in tracks:
            toc_track = self._toc_track(job.disc_info, track_no)
            weight_sectors.append(int(toc_track.length_sectors) if toc_track is not None else 1)
        for data_track in data_tracks:
            weight_sectors.append(int(data_track.length_sectors))
        unit_weights = normalize_unit_weights(weight_sectors or [1])
        total_units = float(len(unit_weights)) or 1.0

        last_overall = 0.0
        progress_lock = threading.Lock()
        last_emit_at = 0.0
        last_emit_message = ''
        last_emit_fraction = -1.0

        def report(
            track_number: int,
            state: RipState,
            *,
            index: float = 0.0,
            sub: float = 0.0,
            message: str = '',
            nudge: bool = False,
            verify_result: AccurateRipResult | None = None,
        ) -> None:
            """Map within-unit *sub* into whole-rip fill; keep status live.

            *nudge* heartbeats ease the fill toward the current unit end during
            blocking CRC / verify / encode. *verify_result* paints the Verify
            column for that track (never nudged).
            """
            nonlocal last_overall, last_emit_at, last_emit_message, last_emit_fraction
            if on_progress is None:
                return
            sub_c = 1.0 if state == RipState.DONE else max(0.0, min(1.0, sub))
            measured = overall_fraction(index, sub_c, unit_weights)
            ceiling = unit_end_fraction(index, unit_weights)
            with progress_lock:
                if nudge:
                    target = min(ceiling, max(measured, last_overall + 0.0025))
                    overall = max(last_overall, target)
                else:
                    overall = measured
                last_overall = max(last_overall, min(1.0, overall))
                fraction = last_overall
            # Drop duplicate heartbeats that would only spam the GTK idle queue.
            now = time.monotonic()
            if (
                nudge
                and verify_result is None
                and message == last_emit_message
                and abs(fraction - last_emit_fraction) < 0.0015
                and (now - last_emit_at) < 0.12
            ):
                return
            last_emit_at = now
            last_emit_message = message
            last_emit_fraction = fraction
            on_progress(
                RipProgress(
                    track_number=track_number,
                    state=state,
                    fraction=fraction,
                    message=message,
                    verify_result=verify_result,
                )
            )

        report(
            first_for_paths,
            RipState.PREPARING,
            index=0.0,
            sub=0.0,
            message=_('Preparing album folder and artwork…'),
        )

        embed_art, _folder_art, cover_path, art_notes = _prepare_artwork(job, meta_dir0)
        notes.extend(art_notes)
        if cover_path is not None:
            notes.append(f'Cover art saved: {cover_path}')

        ar_verifier: AccurateRipVerifier | None = None
        if job.verify_accuraterip and job.disc_info is not None and tracks:
            ar_verifier = AccurateRipVerifier(sample_offset=0)
            status = ar_verifier.prepare(job.disc_info)
            if job.sample_offset:
                notes.append(
                    f'Read offset {job.sample_offset} samples applied during extraction (-O)'
                )
            if not job.offset_configured:
                notes.append(
                    'WARNING: Drive sample offset was not calibrated — '
                    'AccurateRip results may be unreliable'
                )
            if rip_log is not None:
                rip_log.ar_status = status
            report(
                first_for_paths,
                RipState.VERIFYING,
                index=0.0,
                sub=0.02,
                message=status,
            )

        disc_track_count = job.disc_track_count or (
            job.disc_info.track_count if job.disc_info else (max(tracks) if tracks else 0)
        )
        if ar_verifier is not None:
            ar_verifier.set_total_tracks(disc_track_count)

        disc_in_database = bool(ar_verifier is not None and ar_verifier.disc_in_database)
        fast_pass_active = fast_first_pass_ready(job, disc_in_database=disc_in_database)
        if rip_log is not None:
            rip_log.fast_first_pass_active = fast_pass_active
        if (
            normalize_rip_mode(job.rip_mode) == 'archival'
            and not fast_pass_active
            and not job.copy_image
        ):
            notes.append('Fast First Pass skipped; using Secure test & copy')

        defeat_cache = bool(job.defeat_audio_cache)
        if defeat_cache and job.test_and_copy and not job.burst_mode:
            notes.append('Cache defeat enabled between test and copy')

        rg_tracker: ReplayGainTracker | None = None
        if job.apply_replaygain:
            rg_tracker = ReplayGainTracker(
                run_ffmpeg=self._run_capture_text,
                is_cancelled=lambda: self._cancelled,
            )

        return RipRunContext(
            job=job,
            report=report,
            rip_log=rip_log,
            notes=notes,
            album_dir=album_dir,
            cover_path=cover_path,
            primary_audio_dir=primary_audio_dir,
            embed_art=embed_art,
            tracks=tracks,
            defeat_cache=defeat_cache,
            expected_sizes=expected_sizes,
            ar_verifier=ar_verifier,
            fast_first_pass_active=fast_pass_active,
            disc_track_count=disc_track_count,
            total_units=total_units,
            htoa_info=htoa_info,
            rg_tracker=rg_tracker,
        )

    def _stage_htoa(self, ctx: RipRunContext) -> None:
        """Extract and encode Hidden Track One Audio when present."""
        htoa_info = ctx.htoa_info
        if htoa_info is None or self._cancelled:
            return
        assert ctx.tmp_path is not None
        report = ctx.report
        unit_index = ctx.unit_index
        report(
            0,
            RipState.RIPPING,
            index=unit_index,
            sub=0.0,
            message=htoa_info.message,
        )
        htoa_ok, htoa_path, htoa_paths, htoa_notes = self._rip_htoa_unit(
            ctx,
            htoa_info,
            report=lambda state, sub, msg: report(
                0,
                state,
                index=unit_index,
                sub=sub,
                message=msg,
            ),
        )
        ctx.notes.extend(htoa_notes)
        if htoa_ok and htoa_paths:
            ctx.outputs.extend(htoa_paths)
            if ctx.rg_tracker is not None:
                for hp in htoa_paths:
                    ctx.rg_tracker.submit(hp)
            ctx.htoa_ripped = True
            ctx.htoa_paths = list(htoa_paths)
            ctx.htoa_path = htoa_path if htoa_path is not None else htoa_paths[0]
            if any('burst' in n.lower() for n in htoa_notes):
                if 0 not in ctx.burst_tracks:
                    ctx.burst_tracks.append(0)
        elif not htoa_ok and any(
            n.startswith('HTOA pregap is digitally silent') for n in htoa_notes
        ):
            # Digitally silent pregap — not an archival failure.
            pass
        elif not htoa_ok:
            if htoa_paths:
                ctx.outputs.extend(path for path in htoa_paths if path not in ctx.outputs)
                if ctx.rg_tracker is not None:
                    for hp in htoa_paths:
                        ctx.rg_tracker.submit(hp)
                ctx.htoa_paths = list(htoa_paths)
                ctx.htoa_path = htoa_path if htoa_path is not None else htoa_paths[0]
                ctx.htoa_ripped = True
            reason = next(
                (n for n in htoa_notes if 'fail' in n.lower() or 'mismatch' in n.lower()),
                'HTOA extract failed',
            )
            if self._tracks_should_stop_on_failure(ctx.job):
                raise RuntimeError(reason)
            ctx.htoa_error = reason
            if reason not in ctx.notes:
                ctx.notes.append(reason)
            if ctx.rip_log is not None and reason not in ctx.rip_log.notes:
                ctx.rip_log.notes.append(reason)
            ctx.unit_index += 1.0
            return
        ctx.htoa_done = True
        ctx.unit_index += 1.0

    def _stage_tracks(self, ctx: RipRunContext) -> None:
        """Secure test&copy / encode for every selected audio track."""
        try:
            ctx.album_dir = self._rip_tracks_phase(ctx)
        except _CrcMismatch as crc_exc:
            if crc_exc.track_number not in ctx.test_copy_mismatches:
                ctx.test_copy_mismatches.append(crc_exc.track_number)
            raise RuntimeError(crc_exc.message) from crc_exc

    def _stage_data_tracks(self, ctx: RipRunContext) -> None:
        """Copy mixed-mode / CD-Extra data tracks into album folders."""
        job = ctx.job
        htoa_info = ctx.htoa_info
        data_index = float(len(ctx.tracks) + (1 if htoa_info else 0))
        album_dirs = unique_album_dirs(ctx.outputs, ctx.album_dir)
        data_output_pairs, data_paths = self._rip_data_tracks(
            job,
            album_dirs,
            notes=ctx.notes,
            rip_log=ctx.rip_log,
            report=lambda state, sub, msg: ctx.report(
                0,
                state,
                index=data_index,
                sub=sub,
                message=msg,
            ),
        )
        ctx.data_output_pairs = data_output_pairs
        ctx.outputs.extend(data_paths)
        ctx.data_done = not self._cancelled and bool(album_dirs)

    @staticmethod
    def _retry_sibling_file(
        canonical: Path,
        previous: list[Path] | None,
        taken: set[Path] | None = None,
    ) -> Path | None:
        """Find the file the previous pass wrote for *canonical*."""
        if previous is not None:
            prefix = f'{canonical.stem} ('
            for path in reversed(previous):
                if path.parent != canonical.parent or path.suffix != canonical.suffix:
                    continue
                if taken and path in taken:
                    continue
                stem = path.stem
                versioned = (
                    stem.startswith(prefix)
                    and stem.endswith(')')
                    and stem[len(prefix) : -1].isdigit()
                )
                if (stem == canonical.stem or versioned) and path.is_file():
                    return path
            return None
        return canonical if canonical.is_file() else None

    def _stage_retry_siblings(self, ctx: RipRunContext) -> None:
        """Keep untouched album files in ReplayGain and the CUE after a track retry."""
        job = ctx.job
        if not bool(getattr(job, 'retry_pass', False)) or job.disc_info is None:
            return
        from ready2rip.disc.data import data_bin_name
        from ready2rip.disc.htoa import htoa_display_title

        recorded = getattr(job, 'retry_previous_outputs', None)
        previous = [Path(path) for path in recorded] if recorded is not None else None
        album_tracks = {int(n) for n in (getattr(job, 'retry_album_tracks', None) or [])}
        have = {int(number) for number, _path in ctx.track_output_pairs}
        ctx.carried_tracks.update(
            int(n) for n in (job.track_numbers or []) if int(n) > 0 and int(n) not in have
        )

        def keep(path: Path) -> None:
            if path not in ctx.outputs:
                ctx.outputs.append(path)
                if ctx.rg_tracker is not None:
                    ctx.rg_tracker.submit(path)

        known = {
            int(number): Path(path)
            for number, path in (getattr(job, 'retry_previous_tracks', None) or {}).items()
        }
        known_companions = {
            int(number): [Path(path) for path in paths]
            for number, paths in (getattr(job, 'retry_previous_companions', None) or {}).items()
        }
        taken = {path for _number, path in ctx.track_output_pairs} | set(known.values())
        for paths in (*known_companions.values(), *ctx.track_companions.values()):
            taken.update(paths)
        for track in job.disc_info.tracks:
            number = int(track.number)
            if number <= 0 or number in have:
                continue
            if album_tracks and number not in album_tracks:
                continue
            dests = self._probe_destinations_for_track(job, number)
            primary = next((dest for dest in dests if dest.primary), dests[0] if dests else None)
            if primary is None:
                continue
            if known:
                primary_path = known.get(number)
                if primary_path is not None and not primary_path.is_file():
                    primary_path = None
            else:
                primary_path = self._retry_sibling_file(primary.out_path, previous, taken)
            if primary_path is None:
                continue
            taken.add(primary_path)
            ctx.track_output_pairs.append((number, primary_path))
            keep(primary_path)
            if known_companions:
                for sibling in known_companions.get(number, []):
                    if sibling.is_file():
                        ctx.track_companions.setdefault(number, []).append(sibling)
                        keep(sibling)
                continue
            for dest in dests:
                if dest is primary:
                    continue
                sibling = self._retry_sibling_file(dest.out_path, previous, taken)
                if sibling is not None:
                    taken.add(sibling)
                    ctx.track_companions.setdefault(number, []).append(sibling)
                    keep(sibling)
        ctx.track_output_pairs.sort(key=lambda pair: int(pair[0]))

        album_dirs: list[Path] = []
        for _number, path in ctx.track_output_pairs:
            if path.parent not in album_dirs:
                album_dirs.append(path.parent)
        if ctx.album_dir is not None and ctx.album_dir not in album_dirs:
            album_dirs.append(ctx.album_dir)

        if not ctx.htoa_ripped:
            title = ''.join(c if c not in '<>:"/\\|?*' else '_' for c in htoa_display_title())
            htoa_dests = self._probe_destinations_for_track(job, 1, filename=f'00 - {title}')
            primary = next((dest for dest in htoa_dests if dest.primary), None)
            htoa = self._retry_sibling_file(primary.out_path, previous) if primary else None
            if htoa is None and previous is not None and primary is not None:
                htoa = next(
                    (
                        path
                        for path in reversed(previous)
                        if path.parent == primary.out_path.parent
                        and path.suffix == primary.out_path.suffix
                        and _is_htoa_output(path)
                        and path.is_file()
                    ),
                    None,
                )
            if htoa is not None:
                ctx.htoa_path = htoa
                ctx.htoa_paths = [htoa]
                ctx.htoa_ripped = True
                keep(htoa)
                for dest in htoa_dests:
                    if dest.primary:
                        continue
                    companion = self._retry_sibling_file(dest.out_path, previous)
                    if companion is not None and companion not in ctx.htoa_paths:
                        ctx.htoa_paths.append(companion)
                        keep(companion)

        if not ctx.data_output_pairs:
            data_tracks = list(getattr(job.disc_info, 'data_tracks', None) or [])
            for folder in album_dirs:
                found = []
                for track in data_tracks:
                    path = folder / data_bin_name(int(track.number))
                    if path.is_file() and (previous is None or path in previous):
                        found.append((int(track.number), path))
                if found:
                    ctx.data_output_pairs.extend(found)
                    break

    def _stage_replaygain(self, ctx: RipRunContext) -> None:
        """Album ReplayGain pass + tag writes after all encodes."""
        job = ctx.job
        if not job.apply_replaygain or not ctx.outputs or self._cancelled:
            return
        loud_msg = _('Analyzing ReplayGain (album + tags)…')
        ctx.report(
            ctx.tracks[-1] if ctx.tracks else 0,
            RipState.REPLAYGAIN,
            index=ctx.total_units - 1,
            sub=1.0,
            message=loud_msg,
        )
        audio_for_rg = [p for p in ctx.outputs if p.suffix.lower() in REPLAYGAIN_AUDIO_SUFFIXES]

        def _rg_pulse(*, _msg=loud_msg) -> None:
            ctx.report(
                ctx.tracks[-1] if ctx.tracks else 0,
                RipState.REPLAYGAIN,
                index=ctx.total_units - 1,
                sub=1.0,
                message=_msg,
                nudge=True,
            )

        with ProgressPulse(_rg_pulse):
            if ctx.rg_tracker is not None:
                rg_notes = ctx.rg_tracker.finish(
                    audio_for_rg or ctx.outputs,
                    write_rg_tags=job.apply_replaygain,
                )
                ctx.rg_tracker = None
            else:
                rg_notes = apply_replaygain(
                    audio_for_rg or ctx.outputs,
                    write_rg_tags=job.apply_replaygain,
                    run_ffmpeg=self._run_capture_text,
                    is_cancelled=lambda: self._cancelled,
                )
        if ctx.rip_log is not None:
            ctx.rip_log.replaygain_notes.extend(rg_notes)
        else:
            ctx.notes.extend(rg_notes)

    def _stage_cue(self, ctx: RipRunContext) -> None:
        """Write multi-file CUE sheets for lossless (and ALAC) encodes."""
        job = ctx.job
        if not job.write_cue_file or not ctx.track_output_pairs or self._cancelled:
            return
        by_group: dict[tuple[Path, str], list[tuple[int, Path]]] = defaultdict(list)
        for track_no, path in ctx.track_output_pairs:
            by_group[(path.parent, path.suffix.lower())].append((track_no, path))
        htoa_by_dir: dict[Path, Path] = {}
        if ctx.htoa_ripped:
            for hp in ctx.htoa_paths or ([ctx.htoa_path] if ctx.htoa_path is not None else []):
                htoa_by_dir[hp.parent] = hp
            if ctx.htoa_path is not None:
                htoa_by_dir[ctx.htoa_path.parent] = ctx.htoa_path
        wrote_cue = False
        for (cue_album_dir, cue_ext), pairs in by_group.items():
            # ALAC primary uses .m4a (AAC also-encode is never in pairs).
            if not is_lossless_extension(cue_ext) and cue_ext != '.m4a':
                continue
            try:
                cue_path = self._write_track_cue(
                    job,
                    album_dir=cue_album_dir,
                    track_files=pairs,
                    htoa_path=htoa_by_dir.get(cue_album_dir),
                    ext=cue_ext,
                    data_files=[
                        (n, cue_album_dir / p.name)
                        for n, p in ctx.data_output_pairs
                        if (cue_album_dir / p.name).is_file()
                    ],
                )
                if cue_path is not None:
                    wrote_cue = True
                    ctx.outputs.append(cue_path)
                    ctx.notes.append(f'CUE sheet: {cue_path.name}')
            except Exception as cue_exc:
                log.warning('Failed to write multi-file CUE: %s', cue_exc)
                ctx.notes.append(f'CUE sheet warning: {cue_exc}')
        if not wrote_cue:
            skip_note = 'CUE sheet skipped (lossless encode only)'
            ctx.notes.append(skip_note)
            if ctx.rip_log is not None:
                ctx.rip_log.notes.append(skip_note)

    def _stage_finish(
        self,
        ctx: RipRunContext,
        *,
        on_progress: ProgressCallback | None,
    ) -> RipResult:
        """Evaluate archival tiers and emit the final Done progress event."""
        job = ctx.job
        written = {int(number) for number, _path in ctx.track_output_pairs} - ctx.carried_tracks
        missing = [int(n) for n in ctx.tracks if int(n) > 0 and int(n) not in written]
        fail_reasons, tiers = evaluate_archival(
            job,
            ar_results=ctx.ar_results,
            burst_tracks=ctx.burst_tracks,
            notes=ctx.notes,
            skipped_unverified=ctx.skipped_unverified,
            ar_lookup_error=(ctx.ar_verifier.fetch_error if ctx.ar_verifier is not None else None),
            early_stop_track=ctx.early_stop_track,
            failed_tracks=sorted({*ctx.failed_tracks, *missing}),
        )
        if ctx.htoa_failed or ctx.htoa_error:
            htoa_reason = 'HTOA companion encode failed' if ctx.htoa_failed else ctx.htoa_error
            fail_reasons = [*fail_reasons, htoa_reason]
            tiers = replace(tiers, archival_ok=False, summary='Pass fail')
        truncated = sorted({int(n) for n in ctx.truncated_tracks if int(n) > 0})
        if truncated:
            tiers = replace(tiers, summary=f'{tiers.summary} · Recovery truncated')
        done_msg = format_done_message(
            job=job,
            outputs=ctx.outputs,
            tiers=tiers,
            ar_results=ctx.ar_results,
            burst_tracks=ctx.burst_tracks,
            htoa_ripped=ctx.htoa_ripped,
            data_count=len(ctx.data_output_pairs),
            test_copy_mismatches=ctx.test_copy_mismatches,
            # A track that failed extraction never completed Test & Copy.
            report_test_copy=bool(ctx.test_copy_mismatches) or not ctx.failed_tracks,
        )
        if truncated:
            done_msg = _('{message} · {summary}').format(
                message=done_msg, summary=_('Recovery truncated')
            )
        error = '; '.join(fail_reasons) if fail_reasons else None
        result = ctx.finish(
            tiers.archival_ok,
            error=error,
            secure_ok=tiers.secure_ok,
            db_verified=tiers.db_verified,
            archival_ok=tiers.archival_ok,
            outcome_summary=tiers.summary,
        )
        if result.log_path is not None:
            done_msg = _('{message} · log saved').format(message=done_msg)
            ctx.notes.append(f'Rip log: {result.log_path}')

        if on_progress is not None:
            on_progress(
                RipProgress(
                    track_number=ctx.tracks[-1] if ctx.tracks else 0,
                    state=RipState.DONE,
                    fraction=1.0,
                    message=done_msg,
                )
            )
        return result
