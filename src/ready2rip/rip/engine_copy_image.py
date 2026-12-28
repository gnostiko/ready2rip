# SPDX-License-Identifier: GPL-3.0-or-later
"""ImageExtractor methods for :class:`~ready2rip.rip.engine.RipEngine`."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from ready2rip.accuraterip import AccurateRipVerifier
from ready2rip.disc.cache import flush_drive_cache
from ready2rip.disc.htoa import detect_htoa
from ready2rip.disc.overread import overread_span
from ready2rip.disc.probe import DiscInfo
from ready2rip.i18n import _
from ready2rip.paths import build_output_paths
from ready2rip.replaygain import (
    REPLAYGAIN_AUDIO_SUFFIXES,
    apply_replaygain,
)
from ready2rip.rip.artwork_prep import prepare_artwork as _prepare_artwork
from ready2rip.rip.cue import (
    cue_file_type_for_extension,
    image_basename,
    write_cue_sheet,
)
from ready2rip.rip.encode_dest import is_lossless_extension
from ready2rip.rip.engine_helpers import _extract_timeout
from ready2rip.rip.engine_state import EngineCollaborator
from ready2rip.rip.engine_types import (
    RipProgress,
    RipResult,
    RipState,
)
from ready2rip.rip.job_extract import (
    job_extract_mode,
    recovery_timeout_seconds,
)
from ready2rip.rip.outcome import (
    evaluate_archival,
    format_done_message,
)
from ready2rip.rip.paranoia_stats import ParanoiaStats
from ready2rip.rip.plan import unique_album_dirs
from ready2rip.rip.progress_pulse import ProgressPulse
from ready2rip.rip.riplog import (
    RipLog,
    wav_pcm_crc,
)
from ready2rip.rip.run_context import RipRunContext
from ready2rip.rip.test_copy import run_secure_test_copy_session
from ready2rip.rip.tmpdir import rip_scratch_dir
from ready2rip.rip.wav_trim import trim_wav_to_expected
from ready2rip.settings_defs import normalize_existing_files_policy
from ready2rip.tags.artists import artist_style_for_container

log = logging.getLogger('ready2rip.rip.engine')

if TYPE_CHECKING:
    from ready2rip.accuraterip import AccurateRipResult
    from ready2rip.rip.engine_types import ProgressCallback, RipJob


@dataclass
class _CopyImageWork:
    """Copy Image–specific scratch state for one run."""

    disc: DiscInfo
    file_start: int
    end_sector: int
    total_sectors: int
    expected_bytes: int
    basename: str
    htoa_in_image: bool
    embed_art: object
    last_overall: float = 0.0
    test_wav: Path | None = None
    copy_wav: Path | None = None
    use_wav: Path | None = None
    mode: str = 'secure'
    img_stats: ParanoiaStats = field(default_factory=ParanoiaStats)
    image_test_copy_ok: bool = False
    image_sector_repaired: bool = False
    skipped_existing: bool = False
    truncated: bool = False
    read_start: int = 0
    read_end: int = 0
    progress_expected_bytes: int = 0
    span_timeout_secure: int = 600
    span_timeout_burst: int = 300
    img_span: Callable[..., tuple[str, ParanoiaStats]] | None = None


def _image_encode_status(enc_fmt: str, index: int, total: int) -> str:
    """Status line while a disc image is written or encoded."""
    if enc_fmt == 'wav':
        return _('Writing image WAV…')
    if enc_fmt == 'aiff':
        return _('Writing image AIFF…')
    codec = enc_fmt.upper()
    if total > 1:
        # Translators: {format} is the codec; {index} and {total} are encode counts.
        return _('Encoding disc image to {format} ({index}/{total})…').format(
            format=codec, index=index + 1, total=total
        )
    return _('Encoding disc image to {format}…').format(format=codec)


class ImageExtractor(EngineCollaborator):
    def _run_copy_image(
        self,
        job: RipJob,
        base: Path,
        fmt: str,
        on_progress: ProgressCallback | None,
        *,
        layout_notes: list[str] | None = None,
    ) -> RipResult:
        """Copy Image mode.

        Rips a continuous sector span to one file and encodes (FLAC/WAV).
        When *job.write_cue_file* is set, also writes a matching ``.cue``.
        Track 1 is never extended with a standard 2s pause; extended non-silent
        HTOA may start the image with INDEX 00.
        """
        setup = self._copy_image_setup(job, base, fmt, on_progress, layout_notes=layout_notes)
        if isinstance(setup, RipResult):
            return setup
        ctx, work = setup

        try:
            with rip_scratch_dir(job.output_directory) as tmp_path:
                ctx.tmp_path = tmp_path
                work.test_wav = tmp_path / 'image_test.wav'
                work.copy_wav = tmp_path / 'image_copy.wav'

                if self._cancelled:
                    return ctx.cancelled()

                skipped = self._copy_image_skip_existing(ctx, work)
                if skipped is not None:
                    return skipped

                extract_err = self._copy_image_extract(ctx, work)
                if extract_err is not None:
                    return extract_err

                tc_err = self._copy_image_test_copy(ctx, work)
                if tc_err is not None:
                    return tc_err

                self._copy_image_slice_stats(ctx, work)

                if self._cancelled:
                    return ctx.cancelled()

                verify_err = self._copy_image_verify(ctx, work)
                if verify_err is not None:
                    return verify_err

                if self._cancelled:
                    return ctx.cancelled()

                return self._copy_image_encode(ctx, work)
        except Exception as exc:
            log.exception('Copy Image failed')
            return ctx.failed(
                _('Cancelled') if self._cancelled else exc,
                cancelled=self._cancelled,
                secure_ok=False,
            )

    def _copy_image_setup(
        self,
        job: RipJob,
        base: Path,
        fmt: str,
        on_progress: ProgressCallback | None,
        *,
        layout_notes: list[str] | None = None,
    ) -> tuple[RipRunContext, _CopyImageWork] | RipResult:
        """Album folder, artwork, image span, progress reporter, and context."""
        notes: list[str] = list(layout_notes or [])
        disc = job.disc_info
        if disc is None or not disc.tracks:
            return RipResult(success=False, error=_('No disc TOC for Copy Image'))

        progress_lock = threading.Lock()
        work_holder: dict[str, _CopyImageWork | None] = {'work': None}

        def report(
            state: RipState,
            frac: float,
            message: str,
            *,
            nudge: bool = False,
            track_number: int = 0,
            verify_result: AccurateRipResult | None = None,
        ) -> None:
            """Whole-image progress: measured *frac*, with nudge creep to 0.99."""
            w = work_holder['work']
            if on_progress is None:
                return
            measured = max(0.0, min(1.0, frac))
            with progress_lock:
                last = w.last_overall if w is not None else 0.0
                if nudge:
                    overall = max(last, min(0.99, last + 0.0025))
                    overall = max(overall, measured)
                else:
                    overall = measured
                last = max(last, min(1.0, overall))
                if w is not None:
                    w.last_overall = last
                fraction = last
            tn = int(verify_result.track_number) if verify_result is not None else int(track_number)
            on_progress(
                RipProgress(
                    track_number=tn,
                    state=state,
                    fraction=fraction,
                    message=message,
                    verify_result=verify_result,
                )
            )

        ext = self.EXTENSIONS[fmt]
        path_style = artist_style_for_container(
            job.artist_style,
            encode_format=fmt,
            m4a_feat_artists=job.m4a_feat_artists,
        )
        album_dir, _track_path = build_output_paths(
            base_dir=base,
            album_folder_template=job.album_folder_template,
            filename_template=job.filename_template,
            album=job.album,
            track_number=1,
            extension=ext,
            artist_style=path_style,
        )
        try:
            album_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return RipResult(
                success=False, error=_('Cannot create album folder: {error}').format(error=exc)
            )

        report(RipState.PREPARING, 0.02, _('Preparing album folder (Copy Image)…'))
        embed_art, _folder_art, cover_path, art_notes = _prepare_artwork(job, album_dir)
        notes.extend(art_notes)

        t1 = disc.tracks[0]
        t_last = disc.tracks[-1]
        file_start = t1.start_sector
        htoa_in_image = False
        if job.rip_htoa:
            htoa = detect_htoa(disc)
            if htoa is not None:
                file_start = 0
                htoa_in_image = True

        end_sector = t_last.start_sector + t_last.length_sectors
        if end_sector <= file_start:
            return RipResult(success=False, error=_('Invalid disc span for Copy Image'))

        total_sectors = end_sector - file_start
        expected_bytes = 44 + total_sectors * 2352  # WAV header + CDDA
        basename = image_basename(job.album, disc)

        notes.append(
            f'Copy Image span: sectors [{file_start}, {end_sector}) '
            f'({total_sectors} sectors, {total_sectors / 75.0:.1f}s)'
        )
        if htoa_in_image:
            notes.append('Image includes track-1 pregap (HTOA region) for CUE INDEX 00')

        rip_log: RipLog | None = None
        if job.write_rip_log:
            rip_log = RipLog()
            rip_log.configure_from_job(job)
            rip_log.notes.append(
                'Mode: Copy Image' + (' + CUE sheet' if job.write_cue_file else '')
            )

        work = _CopyImageWork(
            disc=disc,
            file_start=file_start,
            end_sector=end_sector,
            total_sectors=total_sectors,
            expected_bytes=expected_bytes,
            basename=basename,
            htoa_in_image=htoa_in_image,
            embed_art=embed_art,
        )
        work_holder['work'] = work

        ctx = RipRunContext(
            job=job,
            report=report,
            rip_log=rip_log,
            notes=notes,
            album_dir=album_dir,
            cover_path=cover_path,
            primary_audio_dir=album_dir,
            embed_art=embed_art,
            htoa_ripped=htoa_in_image,
        )
        return ctx, work

    def _copy_image_extract(self, ctx: RipRunContext, work: _CopyImageWork) -> RipResult | None:
        """Extract the continuous disc-image span to the test WAV."""
        job = ctx.job
        notes = ctx.notes
        report = ctx.report
        assert work.test_wav is not None
        test_wav = work.test_wav
        file_start = work.file_start
        end_sector = work.end_sector
        total_sectors = work.total_sectors
        expected_bytes = work.expected_bytes

        report(
            RipState.RIPPING,
            0.05,
            _('Reading disc…'),
        )
        read_start, read_end = overread_span(
            file_start,
            end_sector,
            sample_offset=job.sample_offset,
            overread=job.overread,
            at_disc_start=True,
            at_disc_end=True,
        )
        if (read_start, read_end) != (file_start, end_sector):
            notes.append(
                f'Overread span: sectors [{read_start}, {read_end}) '
                f'(TOC image [{file_start}, {end_sector}))'
            )
        read_sectors = max(0, int(read_end) - int(read_start))
        work.read_start = read_start
        work.read_end = read_end
        work.progress_expected_bytes = 44 + read_sectors * 2352
        work.span_timeout_secure = max(600, total_sectors // 5)
        work.span_timeout_burst = max(300, total_sectors // 15)
        recovery_limit = recovery_timeout_seconds(job)
        track_count = max(1, len(work.disc.tracks))
        image_recovery_timeout = (
            None if recovery_limit is None else int(recovery_limit) * track_count
        )
        if job_extract_mode(job) == 'recovery':
            if image_recovery_timeout is None:
                limit_note = 'Image Recovery time limit: none'
            else:
                minutes = image_recovery_timeout // 60
                per_track = int(recovery_limit or 0) // 60
                limit_note = (
                    f'Image Recovery time limit: {minutes} minutes '
                    f'({per_track} minutes × {track_count} tracks)'
                )
            notes.append(limit_note)
            if ctx.rip_log is not None:
                ctx.rip_log.notes.append(limit_note)

        def _img_span(
            dest: Path,
            *,
            force_mode: str | None = None,
            on_extract_progress: Callable[[float], None] | None = None,
            read_speed: int | None = None,
        ) -> tuple[str, ParanoiaStats]:
            return self._rip_span(
                job.device,
                work.read_start,
                work.read_end,
                dest,
                expected_bytes=expected_bytes,
                progress_expected_bytes=work.progress_expected_bytes,
                min_ratio=job.min_wav_size_ratio,
                force_mode=force_mode,
                sample_offset=job.sample_offset,
                overread=job.overread,
                timeout_secure=(
                    image_recovery_timeout if force_mode == 'recovery' else work.span_timeout_secure
                ),
                timeout_burst=work.span_timeout_burst,
                recovery_timeout_set=force_mode == 'recovery',
                on_extract_progress=on_extract_progress,
                read_speed=read_speed,
            )

        work.img_span = _img_span

        def _img_extract_progress(local: float) -> None:
            local_c = max(0.0, min(1.0, local))
            report(
                RipState.RIPPING,
                0.15 + 0.25 * local_c,
                _('Reading disc…'),
            )

        image_primary = job_extract_mode(job)
        if job.burst_mode or image_primary == 'burst':
            report(RipState.RIPPING, 0.15, _('Reading disc…'))
            mode, img_stats = _img_span(
                test_wav,
                force_mode='burst',
                on_extract_progress=_img_extract_progress,
            )
            notes.append('Disc image extracted in Burst (no error recovery)')
        elif image_primary == 'recovery':
            report(RipState.RIPPING, 0.15, _('Reading disc…'))
            mode, img_stats = _img_span(
                test_wav,
                force_mode='recovery',
                on_extract_progress=_img_extract_progress,
            )
            notes.append('Disc image extracted in Recovery')
        else:
            report(RipState.RIPPING, 0.15, _('Reading disc…'))
            mode, img_stats = _img_span(
                test_wav,
                force_mode=image_primary,
                on_extract_progress=_img_extract_progress,
            )
        report(RipState.RIPPING, 0.40, _('Disc image extracted…'))
        trim_wav_to_expected(test_wav, expected_bytes)
        work.mode = mode
        work.img_stats = img_stats
        work.use_wav = test_wav
        if mode == 'recovery':
            self._note_recovery_image_truncation(ctx, work, test_wav)
        return None

    def _note_recovery_image_truncation(
        self,
        ctx: RipRunContext,
        work: _CopyImageWork,
        wav_path: Path,
    ) -> None:
        """Log a Recovery disc image that is shorter than the TOC length."""
        if not self._recovery_wav_truncated(wav_path, work.expected_bytes):
            return
        work.truncated = True
        try:
            got = int(wav_path.stat().st_size)
        except OSError:
            got = 0
        want = int(work.expected_bytes or 0)
        if got > 0 and want > 0:
            note = f'Recovery WAV is shorter than the TOC length ({got} of {want} bytes)'
        else:
            note = 'Recovery WAV is shorter than the TOC length'
        if note not in ctx.notes:
            ctx.notes.append(note)
        if ctx.rip_log is not None and note not in ctx.rip_log.notes:
            ctx.rip_log.notes.append(note)

    def _copy_image_test_copy(self, ctx: RipRunContext, work: _CopyImageWork) -> RipResult | None:
        """Optional secure test & copy CRC over the disc image."""
        job = ctx.job
        notes = ctx.notes
        report = ctx.report
        rip_log = ctx.rip_log
        assert work.test_wav is not None and work.copy_wav is not None
        test_wav = work.test_wav
        copy_wav = work.copy_wav
        disc = work.disc
        file_start = work.file_start
        end_sector = work.end_sector
        expected_bytes = work.expected_bytes
        mode = work.mode
        img_stats = work.img_stats
        _img_span = work.img_span
        assert _img_span is not None
        use_wav = work.use_wav

        if job.test_and_copy and not job.burst_mode and not self._cancelled:
            max_img_retries = max(0, int(job.test_copy_max_retries))
            img_attempts = 1 + max_img_retries

            def _img_flush() -> None:
                report(
                    RipState.RIPPING,
                    max(work.last_overall, 0.31),
                    _('Defeating drive cache…'),
                )
                flush_drive_cache(
                    job.device,
                    disc,
                    avoid_start=file_start,
                    avoid_end=end_sector,
                )

            def _extract_test(dest: Path, attempt: int, read_speed: int | None) -> str:
                extract_base = 0.66
                report(
                    RipState.RIPPING,
                    extract_base,
                    _('Retrying disc image test & copy (attempt {n})…').format(n=attempt + 1),
                )
                self._unlink_quiet(test_wav, copy_wav)
                if job.defeat_audio_cache:
                    flush_drive_cache(
                        job.device,
                        disc,
                        avoid_start=file_start,
                        avoid_end=end_sector,
                    )

                def _img_retry_progress(local: float, *, _base=extract_base) -> None:
                    local_c = max(0.0, min(1.0, local))
                    report(
                        RipState.RIPPING,
                        _base + 0.20 * local_c,
                        _('Retrying disc image…'),
                    )

                mode_l, retry_stats = _img_span(
                    dest,
                    force_mode='secure',
                    on_extract_progress=_img_retry_progress,
                    read_speed=read_speed,
                )
                img_stats.merge(retry_stats)
                report(
                    RipState.RIPPING,
                    work.last_overall,
                    _('Trimming disc image…'),
                )
                return mode_l

            def _after_test(path: Path) -> None:
                trim_wav_to_expected(path, expected_bytes)
                report(
                    RipState.RIPPING,
                    max(work.last_overall, 0.30),
                    _('Checking image CRC…'),
                )

            def _extract_copy(dest: Path, attempt: int, read_speed: int | None) -> str:
                copy_base = 0.32 if attempt == 0 else 0.75
                report(
                    RipState.RIPPING,
                    copy_base,
                    _('Copy pass for disc image…'),
                )

                def _img_copy_progress(local: float, *, _base=copy_base) -> None:
                    local_c = max(0.0, min(1.0, local))
                    report(
                        RipState.RIPPING,
                        _base + 0.20 * local_c,
                        _('Copy pass for disc image…'),
                    )

                report(
                    RipState.RIPPING,
                    0.45,
                    _('Copy pass for disc image…'),
                )
                mode_l, copy_stats = _img_span(
                    dest,
                    force_mode='secure',
                    on_extract_progress=_img_copy_progress,
                    read_speed=read_speed,
                )
                img_stats.merge(copy_stats)
                report(
                    RipState.RIPPING,
                    0.55,
                    _('Disc image copy complete…'),
                )
                return mode_l

            def _after_copy(path: Path) -> None:
                trim_wav_to_expected(path, expected_bytes)
                report(
                    RipState.RIPPING,
                    0.58,
                    _('Checking image CRC…'),
                )

            def _crc_tick() -> None:
                report(
                    RipState.RIPPING,
                    work.last_overall,
                    _('Checking image CRC…'),
                    nudge=True,
                )

            def _on_mismatch(t_crc: str, c_crc: str, img_attempt: int) -> None:
                notes.append(
                    f'Image test/copy CRC mismatch '
                    f'({t_crc} ≠ {c_crc})'
                    + ('; retrying' if img_attempt + 1 < img_attempts else '')
                )

            def _read_span(start: int, end: int, dest: Path, speed: int | None) -> ParanoiaStats:
                report(
                    RipState.RIPPING,
                    max(work.last_overall, 0.60),
                    _('Re-reading damaged sectors on the disc image…'),
                )
                span_bytes = 44 + max(0, end - start) * 2352
                return self._run_cdparanoia_span(
                    job.device,
                    start,
                    end,
                    dest,
                    mode='secure',
                    timeout=_extract_timeout(span_bytes, mode='secure'),
                    allow_nonzero=True,
                    sample_offset=job.sample_offset,
                    overread=job.overread,
                    expected_bytes=span_bytes,
                    read_speed=speed,
                )

            def _flush_range(start: int, end: int) -> None:
                flush_drive_cache(
                    job.device,
                    disc,
                    avoid_start=start,
                    avoid_end=end,
                )

            report(
                RipState.RIPPING,
                max(work.last_overall, 0.30),
                _('Checking image CRC…'),
            )
            # Copy Image stays on standard Secure test & copy. Fast First Pass
            # applies only to track-by-track rips.
            session = run_secure_test_copy_session(
                test_wav=test_wav,
                copy_wav=copy_wav,
                max_retries=max_img_retries,
                label='Image',
                extract_test=_extract_test,
                extract_copy=_extract_copy,
                flush=_img_flush,
                defeat_cache=bool(job.defeat_audio_cache),
                repair_length=int(work.total_sectors),
                repair_start_sector=overread_span(
                    file_start,
                    end_sector,
                    sample_offset=job.sample_offset,
                    overread=job.overread,
                    at_disc_start=True,
                    at_disc_end=True,
                )[0],
                repair_sample_offset=int(job.sample_offset),
                repair_read_span=_read_span,
                repair_flush_range=_flush_range,
                is_cancelled=lambda: self._cancelled,
                unlink=self._unlink_quiet,
                reuse_initial_test=True,
                after_test=_after_test,
                after_copy=_after_copy,
                test_crc_tick=_crc_tick,
                copy_crc_tick=_crc_tick,
                on_mismatch=_on_mismatch,
            )
            speed_notes = [
                line for line in session.attempt_log if line.startswith('Image: Secure retry')
            ]
            attempt_lines = [
                line for line in session.attempt_log if not line.startswith('Image: Secure retry')
            ]
            for line in speed_notes:
                notes.append(line)
                if rip_log is not None:
                    rip_log.notes.append(f'Image: {line}')
            if rip_log is not None:
                rip_log.image_attempt_log = list(attempt_lines)
            for line in attempt_lines:
                notes.append(f'Image: {line}')
            test_crc = session.test_crc
            copy_crc = session.copy_crc
            if self._cancelled:
                return ctx.cancelled()
            if not session.matched:
                return ctx.failed(
                    f'Image test/copy CRC mismatch '
                    f'({test_crc} ≠ {copy_crc}); '
                    f'secure retries exhausted',
                    secure_ok=False,
                )
            work.image_sector_repaired = bool(session.sector_repaired)
            if test_crc and copy_crc:
                if session.sector_repaired:
                    crc_note = (
                        f'Image Test CRC {test_crc.upper()} / '
                        f'Repaired Copy CRC {copy_crc.upper()} — verified by sector repair'
                    )
                else:
                    crc_note = (
                        f'Image Test CRC {test_crc.upper()} / Copy CRC {copy_crc.upper()}'
                        + (' — matched' if session.matched else ' — MISMATCH')
                    )
                notes.append(crc_note)
                if rip_log is not None:
                    rip_log.notes.append(crc_note)
                    rip_log.image_test_crc = test_crc
                    rip_log.image_copy_crc = copy_crc
                    rip_log.image_sector_repaired = bool(session.sector_repaired)
                    rip_log.image_crc_matched = (
                        bool(session.matched) and not session.sector_repaired
                    )
            self._unlink_quiet(test_wav)
            use_wav = copy_wav
        elif rip_log is not None and use_wav is not None:
            single_crc = wav_pcm_crc(use_wav)
            if single_crc:
                rip_log.image_copy_crc = single_crc

        work.mode = mode
        work.use_wav = use_wav
        work.img_stats = img_stats
        return None

    def _copy_image_slice_stats(self, ctx: RipRunContext, work: _CopyImageWork) -> None:
        """Record paranoia / burst notes after extract (pre-verify)."""
        job = ctx.job
        notes = ctx.notes
        rip_log = ctx.rip_log
        mode = work.mode
        img_stats = work.img_stats
        total_sectors = work.total_sectors

        image_start = 0
        disc = job.disc_info
        if disc is not None and disc.tracks:
            image_start = max(0, int(disc.tracks[0].start_sector or 0))
        for line in img_stats.summary_lines(
            length_sectors=total_sectors,
            track_start_sector=image_start,
        ):
            notes.append(line)
        if rip_log is not None:
            rip_log.image_extract_mode = (
                'Burst (no error recovery)'
                if mode == 'burst'
                else (
                    'Recovery'
                    if mode == 'recovery'
                    else (
                        'secure (test & copy)'
                        if job.test_and_copy and not job.burst_mode
                        else 'secure'
                    )
                )
            )
            for line in img_stats.summary_lines(
                length_sectors=total_sectors,
                track_start_sector=image_start,
            ):
                rip_log.notes.append(f'Image: {line}')
            if mode == 'burst' and job.burst_mode:
                rip_log.notes.append('Image: Burst (no error recovery)')

        ctx.burst_tracks = [0] if mode == 'burst' else []
        work.image_test_copy_ok = bool(job.test_and_copy and not job.burst_mode and mode != 'burst')

    def _copy_image_verify(self, ctx: RipRunContext, work: _CopyImageWork) -> RipResult | None:
        """AccurateRip / local verify over TOC-sliced image tracks."""
        job = ctx.job
        notes = ctx.notes
        report = ctx.report
        rip_log = ctx.rip_log
        disc = work.disc
        mode = work.mode
        assert work.use_wav is not None

        if work.skipped_existing:
            image_crc_verified: bool | None = None
        elif job.test_and_copy and not job.burst_mode:
            if work.image_sector_repaired:
                matched = bool(
                    rip_log is not None
                    and rip_log.image_test_crc
                    and rip_log.image_copy_crc
                    and rip_log.image_test_crc.lower() == rip_log.image_copy_crc.lower()
                )
                image_crc_verified = True if matched else None
            else:
                image_crc_verified = bool(work.image_test_copy_ok)
        else:
            image_crc_verified = None

        ar_verifier: AccurateRipVerifier | None = None
        if job.verify_accuraterip:
            ar_verifier = AccurateRipVerifier(sample_offset=0)
            ar_status = ar_verifier.prepare(disc)
            ar_verifier.set_total_tracks(disc.track_count)
            if rip_log is not None:
                rip_log.ar_status = ar_status
            if not job.offset_configured:
                notes.append(
                    'WARNING: Drive sample offset was not calibrated — '
                    'AccurateRip results may be unreliable'
                )
            report(RipState.VERIFYING, 0.68, ar_status)

        ctx.ar_verifier = ar_verifier
        self._verify_image_databases(
            work.use_wav,
            disc,
            file_start=work.file_start,
            extract_mode=mode,
            image_stats=None if work.skipped_existing else work.img_stats,
            ar_verifier=ar_verifier,
            ar_results=ctx.ar_results,
            notes=notes,
            rip_log=rip_log,
            report=report,
            crc_verified=image_crc_verified,
        )
        if work.truncated and rip_log is not None:
            for entry in rip_log.tracks:
                if int(getattr(entry, 'number', 0) or 0) > 0:
                    entry.truncated = True
                    note = 'Recovery WAV is shorter than the TOC length'
                    if not any(note in item for item in entry.notes):
                        entry.notes.append(note)
        return None

    def _copy_image_skip_existing(
        self,
        ctx: RipRunContext,
        work: _CopyImageWork,
    ) -> RipResult | None:
        """Finish from existing image files when Skip finds every target present."""
        job = ctx.job
        if normalize_existing_files_policy(job.existing_files) != 'skip':
            return None
        dests = self._destinations_for_track(job, 1, filename=work.basename)
        all_dests = self._probe_destinations_for_track(job, 1, filename=work.basename)
        if dests or not any(dest.out_path.is_file() for dest in all_dests):
            return None
        work.use_wav = None
        work.skipped_existing = True
        work.mode = 'existing file'
        if ctx.rip_log is not None:
            ctx.rip_log.image_extract_mode = 'existing file'
        work.image_test_copy_ok = False
        ctx.notes.append('Skipped existing Copy Image files; disc extraction not repeated')
        self._copy_image_reverify_existing(ctx, work, all_dests)
        if self._cancelled:
            return ctx.cancelled()
        return self._copy_image_encode(ctx, work)

    def _copy_image_reverify_existing(
        self,
        ctx: RipRunContext,
        work: _CopyImageWork,
        all_dests: list,
    ) -> None:
        """Decode a kept image and run Copy Image verification when possible."""
        job = ctx.job
        primary = next((dest for dest in all_dests if dest.primary), None)
        if primary is None and all_dests:
            primary = all_dests[0]
        if not job.verify_accuraterip:
            return

        def mark_unverified() -> None:
            verified = {int(row.track_number) for row in ctx.ar_results}
            for track in work.disc.tracks:
                number = int(track.number)
                if number > 0 and number not in verified and number not in ctx.skipped_unverified:
                    ctx.skipped_unverified.append(number)

        if primary is None or not primary.out_path.is_file() or ctx.tmp_path is None:
            mark_unverified()
            ctx.notes.append('Existing Copy Image file could not be re-verified')
            return
        wav = ctx.tmp_path / 'image_existing.wav'
        try:
            if not self._decode_existing(primary.out_path, wav):
                if not self._cancelled:
                    ctx.notes.append(
                        f'Could not decode existing {primary.out_path.name} '
                        'for Copy Image re-verify'
                    )
                    mark_unverified()
                return
            if self._cancelled:
                return
            work.use_wav = wav
            verify_err = self._copy_image_verify(ctx, work)
            if verify_err is not None:
                ctx.notes.append('Existing Copy Image re-verify failed')
            mark_unverified()
        except Exception as exc:
            if self._cancelled:
                raise
            log.warning('Re-verify existing Copy Image failed: %s', exc)
            ctx.notes.append(f'Re-verify failed for existing Copy Image: {exc}')
            mark_unverified()
        finally:
            work.use_wav = None
            try:
                wav.unlink(missing_ok=True)
            except OSError:
                pass

    def _copy_image_encode(self, ctx: RipRunContext, work: _CopyImageWork) -> RipResult:
        """Encode image, data tracks, CUE, ReplayGain, and finish."""
        job = ctx.job
        notes = ctx.notes
        report = ctx.report
        rip_log = ctx.rip_log
        disc = work.disc
        basename = work.basename
        use_wav = work.use_wav
        embed_art = work.embed_art
        if self._cancelled:
            return ctx.cancelled()
        htoa_in_image = work.htoa_in_image
        image_test_copy_ok = work.image_test_copy_ok

        all_dests = self._probe_destinations_for_track(job, 1, filename=basename)
        dests = self._destinations_for_track(job, 1, filename=basename)
        self._ensure_destination_dirs(dests or all_dests)
        for dest in dests:
            notes.append(f'Encode target: {dest.format.upper()} → {dest.album_dir}')
        n_targets = max(1, len(dests))

        def _img_progress(t_i: int, enc_fmt: str, _out_path: Path) -> None:
            enc_frac = 0.75 + (0.12 * (t_i / n_targets))
            report(
                RipState.ENCODING,
                enc_frac,
                _image_encode_status(enc_fmt, t_i, n_targets),
            )

        def _img_encode_activity(msg: str) -> None:
            report(RipState.ENCODING, work.last_overall, msg, nudge=True)

        output_files: list[Path] = []
        if dests:
            if use_wav is None:
                return ctx.failed(
                    'Image encode produced no output',
                    album_dir=all_dests[0].meta_dir if all_dests else ctx.album_dir,
                    secure_ok=not ctx.burst_tracks and not job.burst_mode,
                )
            try:
                output_files = self._encode_wav_to_destinations(
                    use_wav,
                    dests,
                    job,
                    track_number=1,
                    embed_art=embed_art,
                    disc_track_count=disc.track_count,
                    write_cover=True,
                    tag_as_image=True,
                    on_progress=_img_progress,
                    on_activity=_img_encode_activity,
                )
            except Exception as enc_exc:
                return ctx.failed(
                    enc_exc,
                    album_dir=all_dests[0].meta_dir if all_dests else ctx.album_dir,
                    secure_ok=not ctx.burst_tracks and not job.burst_mode,
                )

            for dest, this_out in zip(dests, output_files, strict=True):
                if not this_out.is_file() or this_out.stat().st_size < 1000:
                    return ctx.failed(
                        'Image encode produced no output',
                        outputs=output_files,
                        album_dir=dest.meta_dir,
                        secure_ok=not ctx.burst_tracks and not job.burst_mode,
                    )

        skip_existing = normalize_existing_files_policy(job.existing_files) == 'skip'
        encoded_paths = {dest.out_path for dest in dests}
        if skip_existing:
            for dest in all_dests:
                if dest.out_path in encoded_paths or not dest.out_path.is_file():
                    continue
                if dest.out_path not in output_files:
                    output_files.append(dest.out_path)
                notes.append(f'Skipped existing image file: {dest.out_path.name}')

        folder_dests = dests or (all_dests if skip_existing else dests)
        if rip_log is not None and folder_dests:
            primary_dest = next((d for d in folder_dests if d.primary), folder_dests[0])
            if primary_dest.out_path.is_file():
                rip_log.image_path = primary_dest.out_path
            elif output_files:
                rip_log.image_path = output_files[0]

        meta_dir = folder_dests[0].meta_dir if folder_dests else ctx.album_dir
        album_dirs = unique_album_dirs(output_files, meta_dir)
        data_pairs, data_paths = self._rip_data_tracks(
            job,
            album_dirs,
            notes=notes,
            rip_log=rip_log,
            report=lambda state, sub, msg: report(state, 0.88 + 0.06 * sub, msg),
        )
        output_files.extend(data_paths)
        ctx.data_output_pairs = data_pairs
        ctx.outputs = output_files
        if self._cancelled:
            return ctx.cancelled()

        for dest in folder_dests:
            encoded = [
                p
                for p in output_files
                if p.parent == dest.album_dir
                and (
                    is_lossless_extension(p.suffix)
                    or (p.suffix.lower() == '.m4a' and dest.format == 'alac')
                )
                and (p == dest.out_path or p.stem == dest.out_path.stem or p.stem == basename)
            ]
            if dest.out_path.is_file() and dest.out_path not in encoded:
                encoded.insert(0, dest.out_path)
            if not encoded:
                continue
            this_image = dest.out_path if dest.out_path.is_file() else encoded[0]
            if job.write_cue_file:
                this_cue = dest.album_dir / f'{this_image.stem}.cue'
                report(
                    RipState.ENCODING,
                    0.95,
                    _('Writing CUE sheet…'),
                )
                write_cue_sheet(
                    this_cue,
                    image_filename=this_image.name,
                    file_type=cue_file_type_for_extension(dest.extension),
                    disc=disc,
                    album=job.album,
                    file_start_sector=work.file_start,
                    htoa_index00=htoa_in_image,
                    data_files=[
                        (n, dest.album_dir / p.name)
                        for n, p in data_pairs
                        if (dest.album_dir / p.name).is_file()
                    ],
                )
                notes.append(f'CUE sheet: {this_cue.name}')
                output_files.append(this_cue)

        if not job.write_cue_file:
            notes.append('CUE sheet skipped (Write .cue file is off)')

        primary_album = folder_dests[0].album_dir if folder_dests else ctx.album_dir
        primary_out = None
        if folder_dests:
            primary_dest = next((d for d in folder_dests if d.primary), folder_dests[0])
            if primary_dest.out_path.is_file():
                primary_out = primary_dest.out_path
        if primary_out is None and output_files:
            primary_out = output_files[0]
        ctx.album_dir = primary_album
        ctx.primary_audio_dir = primary_album
        ctx.outputs = output_files

        if job.apply_replaygain and output_files and not self._cancelled:
            loud_msg = _('Analyzing ReplayGain (track + album)…')
            report(RipState.REPLAYGAIN, 0.94, loud_msg)
            audio_for_rg = [
                p for p in output_files if p.suffix.lower() in REPLAYGAIN_AUDIO_SUFFIXES
            ]

            def _img_rg_pulse(*, _msg=loud_msg) -> None:
                report(RipState.REPLAYGAIN, 0.94, _msg, nudge=True)

            with ProgressPulse(_img_rg_pulse):
                rg_notes = apply_replaygain(
                    audio_for_rg or [p for p in output_files if p.suffix.lower() != '.cue'],
                    write_rg_tags=job.apply_replaygain,
                    run_ffmpeg=self._run_capture_text,
                    is_cancelled=lambda: self._cancelled,
                )
            if rip_log is not None:
                rip_log.replaygain_notes.extend(rg_notes)
            else:
                notes.extend(rg_notes)

        if self._cancelled:
            return ctx.cancelled()
        done_label = primary_out.name if primary_out else 'image'
        if job.write_cue_file and primary_out is not None:
            done_label = f'{primary_out.name} + {primary_out.stem}.cue'
        if len(folder_dests) > 1:
            done_label = f'{done_label} · {len(folder_dests)} encodes'
        fail_reasons, tiers = evaluate_archival(
            job,
            ar_results=ctx.ar_results,
            burst_tracks=ctx.burst_tracks,
            notes=notes,
            skipped_unverified=ctx.skipped_unverified,
            ar_lookup_error=(ctx.ar_verifier.fetch_error if ctx.ar_verifier is not None else None),
        )
        db_verified = bool(tiers.db_verified)
        archival_ok = bool(tiers.archival_ok)
        success = archival_ok
        error = '; '.join(fail_reasons) if fail_reasons else None
        if work.use_wav is None and not output_files:
            success = False
            archival_ok = False
            error = error or 'Existing image file was not found'
        banner_tiers = (
            tiers
            if archival_ok == bool(tiers.archival_ok)
            else replace(tiers, archival_ok=archival_ok, summary='Pass fail')
        )
        if work.truncated:
            banner_tiers = replace(
                banner_tiers, summary=f'{banner_tiers.summary} · Recovery truncated'
            )
        done_msg = format_done_message(
            job=job,
            outputs=output_files,
            tiers=banner_tiers,
            ar_results=ctx.ar_results,
            burst_tracks=ctx.burst_tracks,
            htoa_ripped=htoa_in_image,
            data_count=len(data_pairs),
            test_copy_mismatches=([] if image_test_copy_ok or work.skipped_existing else [0]),
            copy_image=True,
            image_label=done_label,
            report_test_copy=not work.skipped_existing,
        )
        result = ctx.finish(
            success,
            error=error,
            secure_ok=tiers.secure_ok,
            db_verified=db_verified,
            archival_ok=archival_ok,
            outcome_summary=banner_tiers.summary,
            htoa_ripped=htoa_in_image,
        )
        if work.truncated:
            result.image_truncated_tracks = [
                int(track.number) for track in disc.tracks if int(track.number) > 0
            ]
            done_msg = _('{message} · {summary}').format(
                message=done_msg, summary=_('Recovery truncated')
            )
        if result.log_path is not None:
            done_msg = _('{message} · log saved').format(message=done_msg)
        report(RipState.DONE, 1.0, done_msg)
        return result
