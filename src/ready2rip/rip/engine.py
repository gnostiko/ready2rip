# SPDX-License-Identifier: GPL-3.0-or-later
"""RipEngine: mixin composition for extract, encode, verify, and copy-image."""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from collections import defaultdict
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
from ready2rip.rip.engine_copy_image import CopyImageMixin
from ready2rip.rip.engine_encode import EncodeMixin
from ready2rip.rip.engine_extract import ExtractMixin
from ready2rip.rip.engine_helpers import _expected_wav_sizes
from ready2rip.rip.engine_paranoia import ParanoiaMixin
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
    _PendingEncode,
)
from ready2rip.rip.engine_verify import VerifyMixin
from ready2rip.rip.job_extract import adaptive_secure_ready, sync_job_extract_flags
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
from ready2rip.tags.writer import TagWriter
from ready2rip.util import find_cdparanoia, validate_device_path

log = logging.getLogger(__name__)


class RipEngine(
    VerifyMixin,
    CopyImageMixin,
    ExtractMixin,
    EncodeMixin,
    ParanoiaMixin,
):
    """Coordinates test&copy, HTOA, AccurateRip, encode, tag, ReplayGain, art."""

    EXTENSIONS = ENCODE_EXTENSIONS

    def __init__(self) -> None:
        self._cancelled = False
        self._proc_lock = threading.Lock()
        self._procs: set[subprocess.Popen] = set()
        self._encode_pending: _PendingEncode | None = None
        self._tags = TagWriter()
        self._claimed_outputs: set[Path] = set()
        self._dest_memo: dict[tuple[int, str], list] = {}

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
        if not tracks and not job.rip_htoa and not job.copy_image:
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
                    self._stage_data_tracks(ctx)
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

        first_for_paths = tracks[0] if tracks else 1
        try:
            dests0 = self._destinations_for_track(job, first_for_paths)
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
            if rip_log is not None:
                rip_log.notes.append(f'Cover art saved before rip: {cover_path}')

        ar_verifier: AccurateRipVerifier | None = None
        if job.verify_accuraterip and job.disc_info is not None:
            ar_verifier = AccurateRipVerifier(sample_offset=0)
            status = ar_verifier.prepare(job.disc_info)
            notes.append(status)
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
        adaptive_active = adaptive_secure_ready(job, disc_in_database=disc_in_database)
        if (
            bool(getattr(job, 'adaptive_secure', False))
            and not adaptive_active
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
            adaptive_secure_active=adaptive_active,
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
        elif not htoa_ok and any('silent' in n.lower() or 'SKIPPED' in n for n in htoa_notes):
            # Digitally silent pregap — not an archival failure.
            pass
        elif not htoa_ok:
            raise RuntimeError(
                next(
                    (n for n in htoa_notes if 'fail' in n.lower() or 'mismatch' in n.lower()),
                    'HTOA extract failed',
                )
            )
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
        ctx.notes.extend(rg_notes)
        if ctx.rip_log is not None:
            ctx.rip_log.replaygain_notes.extend(rg_notes)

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
                    if ctx.rip_log is not None:
                        ctx.rip_log.notes.append(f'CUE sheet (multi-file): {cue_path.name}')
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
        fail_reasons, tiers = evaluate_archival(
            job,
            ar_results=ctx.ar_results,
            burst_tracks=ctx.burst_tracks,
            notes=ctx.notes,
            skipped_unverified=ctx.skipped_unverified,
            ar_lookup_error=(ctx.ar_verifier.fetch_error if ctx.ar_verifier is not None else None),
        )
        done_msg = format_done_message(
            job=job,
            outputs=ctx.outputs,
            tiers=tiers,
            ar_results=ctx.ar_results,
            burst_tracks=ctx.burst_tracks,
            htoa_ripped=ctx.htoa_ripped,
            data_count=len(ctx.data_output_pairs),
            test_copy_mismatches=ctx.test_copy_mismatches,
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
