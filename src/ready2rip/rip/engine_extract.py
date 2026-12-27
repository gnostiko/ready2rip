# SPDX-License-Identifier: GPL-3.0-or-later
"""ExtractMixin methods for :class:`~ready2rip.rip.engine.RipEngine`."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ready2rip.i18n import _
from ready2rip.rip._engine_shared import (
    FRAMES_PER_SECTOR,
    SECURE_MIN_WAV_RATIO,
    OverlapStatus,
    OverreadCapability,
    ParanoiaStats,
    ProgressPulse,
    RipProgress,
    RipRunContext,
    RipState,
    ThreadPoolExecutor,
    _CrcMismatch,
    _extract_timeout,
    _PendingEncode,
    _track_avoid_span,
    _TrackExtract,
    analyze_wav_for_log,
    attach_mmc_toc,
    cue_file_type_for_extension,
    enrich_pregaps,
    extract_data_tracks,
    extract_htoa,
    extraction_speed_x,
    flush_drive_cache,
    format_overread_progress,
    htoa_display_title,
    is_digitally_silent,
    job_extract_mode,
    local_verify_fail,
    local_verify_ok,
    log,
    multi_file_cue_basename,
    normalize_existing_files_policy,
    per_track_overread_read_span,
    probe_overread,
    record_secure_retry_speed,
    replace,
    run_secure_test_and_copy,
    secure_retry_read_speed,
    shutil,
    time,
    title_for_track,
    trim_wav_to_expected,
    wav_pcm_crc,
    write_multi_file_cue_sheet,
)

if TYPE_CHECKING:
    from ready2rip.disc.probe import DiscInfo
    from ready2rip.rip.engine_types import (
        ProgressCallback,
        RipJob,
        TrackReportFn,
    )
    from ready2rip.rip.riplog import RipLog
    from ready2rip.rip.test_copy import SecureTestCopyResult

# NOTE: This mixin is composed onto RipEngine. Method bodies expect the full
# RipEngine attribute/helper surface; shared names are imported from _engine_shared.


@dataclass
class _HtoaExtractState:
    """Scratch state for one HTOA extract / encode."""

    test_wav: Path
    copy_wav: Path
    title: str
    notes: list[str]
    log_entry: Any
    report: Callable
    mode: str
    burst_recovered: bool = False
    dual_pass: bool = False
    session: SecureTestCopyResult | None = None
    peak: float | None = None
    test_crc: str = ''
    copy_crc: str = ''
    wav_for_encode: Path | None = None
    elapsed: float = 0.0


@dataclass
class _TrackPhaseRun:
    """Overlap-encode state for :meth:`ExtractMixin._rip_tracks_phase`."""

    pending: _PendingEncode | None = None
    status: OverlapStatus | None = None
    pool: Any = None
    album_dir: Path | None = None
    rg_tracker: Any = None


class ExtractMixin:
    def _htoa_unit_report(self, ctx: RipRunContext) -> Callable:
        def report(state, sub, msg):
            ctx.report(
                0,
                state,
                index=ctx.unit_index,
                sub=sub,
                message=msg,
            )

        return report

    def _htoa_extract_wav(
        self,
        ctx: RipRunContext,
        htoa_info,
        dest: Path,
        *,
        pass_mode: str,
        read_speed: int | None = None,
    ) -> None:
        job = ctx.job
        extract_htoa(
            job.device,
            htoa_info,
            dest,
            mode=pass_mode,
            sample_offset=job.sample_offset,
            overread=job.overread,
            read_speed=read_speed,
        )

    def _htoa_extract_first_pass(
        self,
        ctx: RipRunContext,
        htoa_info,
        state: _HtoaExtractState,
    ) -> bool:
        """Extract the first HTOA WAV, with optional burst fallback."""
        job = ctx.job
        htoa_mode = job_extract_mode(job)
        try:
            state.report(
                RipState.RIPPING,
                0.05,
                (
                    _('Burst extracting HTOA ({duration})…').format(
                        duration=htoa_info.duration_label
                    )
                    if htoa_mode == 'burst'
                    else _('Extracting HTOA ({duration})…').format(
                        duration=htoa_info.duration_label
                    )
                ),
            )
            self._htoa_extract_wav(ctx, htoa_info, state.test_wav, pass_mode=htoa_mode)
            if htoa_mode == 'burst':
                state.mode = 'burst'
                state.notes.append('HTOA extracted in burst mode')
            return True
        except Exception as exc:
            if job.burst_mode:
                state.notes.append(f'HTOA extract failed: {exc}')
                if state.log_entry is not None:
                    state.log_entry.status = 'FAILED'
                    state.log_entry.notes.append(str(exc))
                return False
            if job.burst_fallback:
                try:
                    self._htoa_extract_wav(ctx, htoa_info, state.test_wav, pass_mode='burst')
                    state.mode = 'burst'
                    state.burst_recovered = True
                    state.notes.append(
                        f'Secure HTOA extract failed ({exc}); recovered in burst mode'
                    )
                    return True
                except Exception as exc2:
                    state.notes.append(f'HTOA extract failed: {exc2}')
                    if state.log_entry is not None:
                        state.log_entry.status = 'FAILED'
                        state.log_entry.notes.append(str(exc2))
                    return False
            state.notes.append(f'HTOA extract failed: {exc}')
            if state.log_entry is not None:
                state.log_entry.status = 'FAILED'
                state.log_entry.notes.append(str(exc))
            return False

    def _htoa_skip_if_silent(
        self,
        htoa_info,
        state: _HtoaExtractState,
    ) -> bool:
        if not is_digitally_silent(state.test_wav):
            return False
        state.notes.append(
            f'HTOA pregap is digitally silent ({htoa_info.length_sectors} sectors) — not saved'
        )
        if state.log_entry is not None:
            state.log_entry.status = 'SKIPPED (silence)'
            state.log_entry.notes.append('Digitally silent pregap')
        try:
            state.test_wav.unlink(missing_ok=True)
        except OSError:
            pass
        return True

    def _htoa_test_and_copy(
        self,
        ctx: RipRunContext,
        htoa_info,
        state: _HtoaExtractState,
    ) -> None:
        """Secure dual-pass HTOA, or single-pass CRC/peak when dual-pass is skipped."""
        job = ctx.job
        t0 = time.monotonic()
        if job.test_and_copy and not job.burst_mode and state.mode != 'burst':
            state.dual_pass = True
            htoa_attempt = {'n': 0}
            htoa_speed_notes: list[str] = []

            def _htoa_on_attempt(attempt: int) -> None:
                htoa_attempt['n'] = attempt
                record_secure_retry_speed(attempt, 'HTOA', htoa_speed_notes)

            def _htoa_read_speed() -> int | None:
                return secure_retry_read_speed(htoa_attempt['n'])

            def _htoa_flush() -> None:
                if not ctx.defeat_cache:
                    return
                state.report(RipState.RIPPING, 0.25, _('Defeating drive cache before HTOA copy…'))
                flush_drive_cache(
                    job.device,
                    job.disc_info,
                    avoid_start=0,
                    avoid_end=htoa_info.length_sectors,
                )

            def _extract_test(dest: Path) -> str:
                self._htoa_extract_wav(
                    ctx,
                    htoa_info,
                    dest,
                    pass_mode='secure',
                    read_speed=_htoa_read_speed(),
                )
                return 'secure'

            def _extract_copy(dest: Path) -> str:
                state.report(RipState.RIPPING, 0.35, _('Copying HTOA…'))
                self._htoa_extract_wav(
                    ctx,
                    htoa_info,
                    dest,
                    pass_mode='secure',
                    read_speed=_htoa_read_speed(),
                )
                return 'secure'

            def _extract_burst(dest: Path) -> str:
                self._htoa_extract_wav(ctx, htoa_info, dest, pass_mode='burst')
                return 'burst'

            session = run_secure_test_and_copy(
                test_wav=state.test_wav,
                copy_wav=state.copy_wav,
                max_retries=max(0, int(job.test_copy_max_retries)),
                burst_fallback=bool(job.burst_fallback),
                extract_test=_extract_test,
                extract_copy=_extract_copy,
                extract_burst=_extract_burst if job.burst_fallback else None,
                flush=_htoa_flush if ctx.defeat_cache else None,
                is_cancelled=lambda: self._cancelled,
                unlink=self._unlink_quiet,
                reuse_initial_test=True,
                on_attempt=_htoa_on_attempt,
                compute_peak=True,
                label='HTOA',
            )
            if htoa_speed_notes:
                session.attempt_log[:0] = htoa_speed_notes
            state.session = session
            if session.burst_recovered:
                state.mode = 'burst'
                state.burst_recovered = True
                if session.error and 'recovered in burst' in session.error:
                    state.notes.append(session.error)
            elif not session.matched:
                raise RuntimeError(
                    f'HTOA test/copy CRC mismatch '
                    f'(test={session.test_crc} copy={session.copy_crc}); '
                    f'secure retries exhausted'
                )
            else:
                for line in session.attempt_log:
                    if 'CRC match' in line and 'pass 1:' not in line:
                        try:
                            pass_n = int(line.split(':', 1)[0].split()[-1])
                        except ValueError:
                            pass_n = 0
                        if pass_n > 1:
                            state.notes.append(f'HTOA test/copy CRC matched on retry {pass_n - 1}')
            state.test_crc = session.test_crc
            state.copy_crc = session.copy_crc
            state.peak = session.peak
            state.wav_for_encode = state.copy_wav if state.copy_wav.is_file() else state.test_wav
        else:
            state.wav_for_encode = state.test_wav
            state.copy_crc, state.peak = analyze_wav_for_log(state.test_wav)
            state.test_crc = '' if state.mode == 'burst' else state.copy_crc
        state.elapsed = time.monotonic() - t0

    def _htoa_encode_outputs(
        self,
        ctx: RipRunContext,
        htoa_info,
        state: _HtoaExtractState,
    ) -> tuple[bool, Path | None, list[Path], list[str]]:
        job = ctx.job
        assert state.wav_for_encode is not None
        safe_title = ''.join(c if c not in '<>:"/\\|?*' else '_' for c in state.title)
        dests = self._destinations_for_track(job, 1, filename=f'00 - {safe_title}')
        self._ensure_destination_dirs(dests)
        n_targets = max(1, len(dests))

        def _htoa_progress(t_i: int, enc_fmt: str, _out_path: Path) -> None:
            enc_frac = 0.7 + (0.15 * (t_i / n_targets))
            codec = enc_fmt.upper()
            if n_targets > 1:
                # Translators: {format} is the codec; {index} and {total} are encode counts.
                status = _('Encoding HTOA to {format} ({index}/{total})…').format(
                    format=codec, index=t_i + 1, total=n_targets
                )
            else:
                status = _('Encoding HTOA to {format}…').format(format=codec)
            state.report(RipState.ENCODING, enc_frac, status)

        htoa_outputs = self._encode_wav_to_destinations(
            state.wav_for_encode,
            dests,
            job,
            track_number=0,
            embed_art=ctx.embed_art,
            disc_track_count=job.disc_track_count or 0,
            retitle=state.title,
            write_cover=True,
            on_progress=_htoa_progress,
        )
        primary_out = htoa_outputs[0] if htoa_outputs else None
        if primary_out is None:
            self._unlink_quiet(state.test_wav, state.copy_wav)
            return False, None, [], state.notes

        if state.log_entry is not None:
            session = state.session
            extracted = _TrackExtract(
                mode=state.mode,
                test_crc=state.test_crc if state.dual_pass and not state.burst_recovered else '',
                copy_crc=state.copy_crc or state.test_crc,
                peak=state.peak,
                elapsed=state.elapsed,
                stats=ParanoiaStats(),
                matched=bool(
                    state.dual_pass
                    and session is not None
                    and session.matched
                    and not state.burst_recovered
                ),
                copy_wav=state.wav_for_encode,
                test_wav=state.test_wav,
                dual_pass=state.dual_pass and not state.burst_recovered,
                test_mode=(session.test_mode if session is not None else ''),
                copy_mode=(
                    session.copy_mode
                    if session is not None
                    else ('burst' if state.mode == 'burst' else state.mode)
                ),
                attempt_log=list(session.attempt_log) if session is not None else [],
                expected_wav_bytes=44 + int(htoa_info.length_sectors) * 2352,
            )
            self._apply_extract_to_log(
                state.log_entry,
                extracted=extracted,
                sectors=int(htoa_info.length_sectors),
                expected_bytes=extracted.expected_wav_bytes,
                test_and_copy=bool(job.test_and_copy and not job.burst_mode),
                intentional_burst=bool(job.burst_mode),
                rip_log=ctx.rip_log,
            )
            self._fill_log_entry_outputs(state.log_entry, dests, htoa_outputs)
            state.log_entry.notes.append('Hidden Track One Audio (non-silent pregap)')

        self._unlink_quiet(state.test_wav, state.copy_wav)
        saved = ', '.join(p.name for p in htoa_outputs)
        state.notes.append(f'HTOA saved: {saved}')
        state.report(
            RipState.DONE,
            1.0,
            _('Finished HTOA → {name}').format(name=primary_out.name),
        )
        return True, primary_out, htoa_outputs, state.notes

    def _rip_htoa_unit(
        self,
        ctx: RipRunContext,
        htoa_info,
        *,
        report: Callable | None = None,
    ) -> tuple[bool, Path | None, list[Path], list[str]]:
        """Test & copy HTOA; skip if digitally silent.

        Returns ``(ok, primary_path, all_paths, notes)``.
        """
        assert ctx.tmp_path is not None
        if report is None:
            report = self._htoa_unit_report(ctx)
        title = htoa_display_title()
        log_entry = None
        if ctx.rip_log is not None:
            log_entry = ctx.rip_log.begin_track(0, title=title)
        state = _HtoaExtractState(
            test_wav=ctx.tmp_path / 'htoa_test.wav',
            copy_wav=ctx.tmp_path / 'htoa_copy.wav',
            title=title,
            notes=[],
            log_entry=log_entry,
            report=report,
            mode=job_extract_mode(ctx.job),
        )
        if not self._htoa_extract_first_pass(ctx, htoa_info, state):
            return False, None, [], state.notes
        if self._htoa_skip_if_silent(htoa_info, state):
            return False, None, [], state.notes

        state.notes.append(f'Non-silent HTOA detected ({htoa_info.duration_label}) — ripping')
        # Mirror Copy Image: first-pass burst skips CRC theater (no burst↔secure compare).
        if state.burst_recovered:
            state.mode = 'burst'
            if not ctx.job.burst_mode:
                state.notes.append(
                    'HTOA extracted in burst mode (secure mode failed; disc may be scratched)'
                )

        self._htoa_test_and_copy(ctx, htoa_info, state)
        return self._htoa_encode_outputs(ctx, htoa_info, state)

    def _write_track_cue(
        self,
        job: RipJob,
        *,
        album_dir: Path,
        track_files: list[tuple[int, Path]],
        htoa_path: Path | None,
        ext: str,
        data_files: list[tuple[int, Path]] | None = None,
    ) -> Path | None:
        """Write multi-file CUE for per-track outputs. Returns cue path or None."""
        pairs = [(n, p) for n, p in track_files if n > 0]
        if not pairs:
            return None

        basename = multi_file_cue_basename(job.album, job.disc_info)
        # Multi-disc per-folder sheets are plain CD1.cue; single-disc keeps
        # the encode format in the name when useful (Artist - Album.flac.cue).
        fmt = (ext or pairs[0][1].suffix).lstrip('.').lower() or 'audio'
        if basename.startswith('CD') and basename[2:].isdigit():
            cue_path = album_dir / f'{basename}.cue'
        else:
            cue_path = album_dir / f'{basename}.{fmt}.cue'
        write_multi_file_cue_sheet(
            cue_path,
            track_files=pairs,
            file_type=cue_file_type_for_extension(ext),
            disc=job.disc_info,
            album=job.album,
            htoa_file=htoa_path if htoa_path is not None else None,
            data_files=data_files or [],
        )
        return cue_path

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
            extracted = extract_data_tracks(
                job.device,
                disc.data_tracks,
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

        pairs: list[tuple[int, Path]] = []
        all_paths: list[Path] = []
        updated: list = []
        for item in extracted:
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

        for dest in album_dirs[1:]:
            dest.mkdir(parents=True, exist_ok=True)
            for _num, src in pairs:
                copied = dest / src.name
                if copied.resolve() != src.resolve():
                    shutil.copy2(src, copied)
                    all_paths.append(copied)
        return pairs, all_paths

    def _tracks_finish_pending(
        self,
        ctx: RipRunContext,
        run: _TrackPhaseRun,
        *,
        abandon: bool = False,
    ) -> Path | None:
        """Join the overlapped encode worker and publish finished outputs."""
        job = ctx.job
        report = run.status
        assert report is not None
        album_dir = run.album_dir
        if run.pending is None:
            ctx.album_dir = album_dir
            return album_dir
        job_pending = run.pending
        run.pending = None
        self._encode_pending = None
        if abandon or self._cancelled:
            written: list[Path] | None = None
            try:
                written = job_pending.future.result(timeout=120)
            except Exception:
                written = None
            if written:
                primary_out: Path | None = None
                for dest, out_path in zip(job_pending.dests, written, strict=True):
                    ctx.outputs.append(out_path)
                    if run.rg_tracker is not None:
                        run.rg_tracker.submit(out_path)
                    if dest.primary:
                        ctx.track_output_pairs.append((job_pending.track_no, out_path))
                        if primary_out is None:
                            primary_out = out_path
                            album_dir = dest.meta_dir
                self._unlink_quiet(job_pending.test_wav, job_pending.copy_wav)
                if job_pending.log_entry is not None and primary_out is not None:
                    self._fill_log_entry_outputs(
                        job_pending.log_entry,
                        job_pending.dests,
                        written,
                    )
                    if job_pending.log_entry.status != 'finished with errors':
                        job_pending.log_entry.status = 'OK'
                run.album_dir = album_dir
                ctx.album_dir = album_dir
                return album_dir
            self._unlink_quiet(job_pending.test_wav, job_pending.copy_wav)
            run.album_dir = album_dir
            ctx.album_dir = album_dir
            return album_dir

        def _wait_encode_tick(
            *,
            _tn=job_pending.track_no,
            _idx=job_pending.idx,
        ) -> None:
            report(
                _tn,
                RipState.ENCODING,
                index=_idx,
                sub=0.95,
                message=_('Finishing encode for track {n}…').format(n=_tn),
                nudge=True,
            )

        if not job_pending.future.done():
            report(
                job_pending.track_no,
                RipState.ENCODING,
                index=job_pending.idx,
                sub=0.95,
                message=_('Finishing encode for track {n}…').format(n=job_pending.track_no),
            )
            with ProgressPulse(_wait_encode_tick):
                written = job_pending.future.result()
        else:
            written = job_pending.future.result()
        primary_out = None
        for dest, out_path in zip(job_pending.dests, written, strict=True):
            ctx.outputs.append(out_path)
            if run.rg_tracker is not None:
                run.rg_tracker.submit(out_path)
            if dest.primary:
                ctx.track_output_pairs.append((job_pending.track_no, out_path))
                if primary_out is None:
                    primary_out = out_path
                    album_dir = dest.meta_dir
        self._unlink_quiet(job_pending.test_wav, job_pending.copy_wav)
        if job_pending.log_entry is not None and primary_out is not None:
            self._fill_log_entry_outputs(
                job_pending.log_entry,
                job_pending.dests,
                written,
            )
            if job_pending.log_entry.status != 'finished with errors':
                job_pending.log_entry.status = 'OK'
        done_extra = ''
        if job_pending.extracted.mode == 'burst':
            done_extra = _(' (burst)')
        elif job.test_and_copy and job_pending.extracted.copy_crc:
            # Translators: {crc} is the copy-pass CRC.
            done_extra = _(' (test=copy CRC {crc})').format(crc=job_pending.extracted.copy_crc)
        if len(job_pending.dests) > 1:
            # Translators: {extra} is an earlier status suffix; {n} is the encode count.
            done_extra = _('{extra} · {n} encodes').format(
                extra=done_extra, n=len(job_pending.dests)
            )
        report(
            job_pending.track_no,
            RipState.DONE,
            index=job_pending.idx,
            sub=1.0,
            # Translators: {n} is the track number; {extra} is an optional status suffix.
            message=_('Finished track {n}{extra}').format(n=job_pending.track_no, extra=done_extra),
        )
        run.album_dir = album_dir
        ctx.album_dir = album_dir
        return album_dir

    def _tracks_skip_existing(
        self,
        ctx: RipRunContext,
        run: _TrackPhaseRun,
        *,
        track_no: int,
        idx: float,
        log_entry,
    ) -> bool:
        """Skip extract when every destination exists; re-verify when possible."""
        job = ctx.job
        report = run.status
        assert report is not None
        assert ctx.tmp_path is not None
        early_dests = self._destinations_for_track(job, track_no)
        if not (normalize_existing_files_policy(job.existing_files) == 'skip' and not early_dests):
            return False
        self._tracks_finish_pending(ctx, run)
        re_ok = self._reverify_existing_track(
            job=job,
            track_no=track_no,
            tmp_path=ctx.tmp_path,
            ar_verifier=ctx.ar_verifier,
            ar_results=ctx.ar_results,
            log_entry=log_entry,
            idx=idx,
            report=report,
            outputs=ctx.outputs,
            track_output_pairs=ctx.track_output_pairs,
            notes=ctx.notes,
        )
        if not re_ok:
            if track_no not in ctx.skipped_unverified:
                ctx.skipped_unverified.append(track_no)
            ctx.notes.append(f'Skipped track {track_no} (exists; not re-verified — non-archival)')
            if log_entry is not None:
                log_entry.status = 'skipped (exists, unverified)'
        else:
            ctx.notes.append(f'Skipped track {track_no} (exists; re-verified from file)')
            if log_entry is not None:
                log_entry.status = 'skipped (exists, re-verified)'
        skip_verify = None
        if re_ok and ctx.ar_verifier is None:
            skip_verify = local_verify_ok(
                track_no, message=_('Track {n} already present').format(n=track_no)
            )
        elif not re_ok:
            skip_verify = local_verify_fail(
                track_no,
                f'Track {track_no} exists but was not re-verified',
            )
        report(
            track_no,
            RipState.DONE,
            index=idx,
            sub=1.0,
            message=(
                _('Skipped track {n} (exists; re-verified)').format(n=track_no)
                if re_ok
                else _('Skipped track {n} (exists; unverified)').format(n=track_no)
            ),
            verify_result=skip_verify,
        )
        return True

    def _tracks_reject_mismatch(
        self,
        ctx: RipRunContext,
        run: _TrackPhaseRun,
        *,
        track_no: int,
        idx: float,
        extracted: _TrackExtract,
    ) -> None:
        job = ctx.job
        report = run.status
        assert report is not None
        if track_no not in ctx.test_copy_mismatches:
            ctx.test_copy_mismatches.append(track_no)
        accept_burst = (
            extracted.mode == 'burst' and job.burst_fallback and extracted.copy_wav.is_file()
        )
        if accept_burst:
            return
        self._tracks_finish_pending(ctx, run, abandon=True)
        fail_msg = extracted.error or (
            # Translators: {n} is the track number.
            _(
                'Test & copy CRC mismatch on track {n} '
                '(secure retries exhausted; enable Burst '
                'Fallback to allow insecure recovery)'
            ).format(n=track_no)
        )
        from ready2rip.verify_mark import attach_crc_verified

        fail_verify = attach_crc_verified(local_verify_fail(track_no, fail_msg), False)
        report(
            track_no,
            RipState.DONE,
            index=idx,
            sub=1.0,
            message=fail_msg,
            verify_result=fail_verify,
        )
        raise _CrcMismatch(track_no, fail_msg)

    def _tracks_verify_and_report(
        self,
        ctx: RipRunContext,
        run: _TrackPhaseRun,
        *,
        track_no: int,
        idx: float,
        extracted: _TrackExtract,
        log_entry,
        sectors: int,
        expected: int | None,
    ) -> None:
        job = ctx.job
        report = run.status
        assert report is not None
        if extracted.mode == 'burst' and track_no not in ctx.burst_tracks:
            ctx.burst_tracks.append(track_no)

        self._apply_extract_to_log(
            log_entry,
            extracted=extracted,
            sectors=sectors,
            expected_bytes=expected,
            test_and_copy=job.test_and_copy,
            intentional_burst=bool(job.burst_mode),
            rip_log=ctx.rip_log,
        )

        def _verify_tick(*, _tn=track_no, _idx=idx) -> None:
            report(
                _tn,
                RipState.VERIFYING,
                index=_idx,
                sub=0.84,
                message=_('Verifying track {n}…').format(n=_tn),
                nudge=True,
            )

        with ProgressPulse(_verify_tick):
            self._verify_track_databases(
                extracted.copy_wav,
                track_no,
                ar_verifier=ctx.ar_verifier,
                ar_results=ctx.ar_results,
                log_entry=log_entry,
                idx=idx,
                report=report,
            )

        from ready2rip.verify_mark import attach_crc_verified

        done_verify = None
        if ctx.ar_verifier is None:
            done_verify = local_verify_ok(
                track_no, message=_('Track {n} ripped OK').format(n=track_no)
            )
        else:
            for r in reversed(ctx.ar_results):
                if int(r.track_number) == int(track_no):
                    done_verify = r
                    break
        crc_now = log_entry.crc_verified if log_entry is not None else None
        attach_crc_verified(done_verify, crc_now)
        report(
            track_no,
            RipState.DONE,
            index=idx,
            sub=1.0,
            message=_('Ripped track {n}').format(n=track_no),
            verify_result=done_verify,
        )

    def _tracks_skip_encode_existing(
        self,
        ctx: RipRunContext,
        run: _TrackPhaseRun,
        *,
        track_no: int,
        idx: float,
        extracted: _TrackExtract,
        log_entry,
    ) -> bool:
        job = ctx.job
        report = run.status
        assert report is not None
        dests = self._destinations_for_track(job, track_no)
        if dests:
            return False
        ctx.notes.append(
            f'Skipped encode for track {track_no} (output already exists; extract was verified)'
        )
        if log_entry is not None:
            log_entry.status = 'skipped (exists, verified from extract)'
        probe = replace(job, existing_files='overwrite')
        existing = self._destinations_for_track(probe, track_no)
        if existing:
            primary = next((d for d in existing if d.primary), existing[0])
            if primary.out_path.is_file():
                ctx.outputs.append(primary.out_path)
                if primary.primary:
                    ctx.track_output_pairs.append((track_no, primary.out_path))
                    run.album_dir = primary.meta_dir
                    ctx.album_dir = run.album_dir
                if log_entry is not None:
                    log_entry.output_path = primary.out_path
                    log_entry.filename = primary.out_path.name
        self._unlink_quiet(extracted.test_wav, extracted.copy_wav)
        report(
            track_no,
            RipState.DONE,
            index=idx,
            sub=1.0,
            message=_('Skipped encode track {n} (exists)').format(n=track_no),
        )
        return True

    def _tracks_queue_encode(
        self,
        ctx: RipRunContext,
        run: _TrackPhaseRun,
        *,
        track_no: int,
        idx: float,
        extracted: _TrackExtract,
        log_entry,
    ) -> None:
        job = ctx.job
        report = run.status
        status = run.status
        assert report is not None and status is not None and run.pool is not None
        dests = self._destinations_for_track(job, track_no)
        self._ensure_destination_dirs(dests)
        n_targets = max(1, len(dests))
        if n_targets > 1:
            # Translators: {n} is the track number; {formats} is how many encodes.
            pending_label = _('Encoding track {n} ({formats} formats)…').format(
                n=track_no, formats=n_targets
            )
        else:
            pending_label = _('Encoding track {n}…').format(n=track_no)
        report(
            track_no,
            RipState.ENCODING,
            index=idx,
            sub=0.90,
            message=pending_label,
        )

        def _encode_activity(msg: str, *, _tn=track_no, _idx=idx) -> None:
            status.background(
                _tn,
                RipState.ENCODING,
                index=_idx,
                sub=0.92,
                message=msg,
                nudge=True,
            )

        future = run.pool.submit(
            self._encode_wav_to_destinations,
            extracted.copy_wav,
            dests,
            job,
            track_number=track_no,
            embed_art=ctx.embed_art,
            disc_track_count=ctx.disc_track_count,
            write_cover=True,
            on_progress=None,
            on_activity=_encode_activity,
        )
        pending = _PendingEncode(
            future=future,
            track_no=track_no,
            idx=idx,
            dests=dests,
            extracted=extracted,
            test_wav=extracted.test_wav,
            copy_wav=extracted.copy_wav,
            log_entry=log_entry,
        )
        run.pending = pending
        self._encode_pending = pending
        status.encode_started(track_no, pending_label)
        future.add_done_callback(lambda _f, _tn=track_no: status.encode_finished(_tn))

    def _tracks_process_one(
        self,
        ctx: RipRunContext,
        run: _TrackPhaseRun,
        *,
        track_no: int,
        idx: float,
    ) -> bool:
        """Extract, verify, and queue encode for one track.

        Returns False when the phase should stop (cancel).
        """
        job = ctx.job
        report = run.status
        assert report is not None
        assert ctx.tmp_path is not None
        toc_track = self._toc_track(job.disc_info, track_no)
        sectors = toc_track.length_sectors if toc_track else 0

        log_entry = None
        if ctx.rip_log is not None:
            log_entry = ctx.rip_log.begin_track(
                track_no,
                title=title_for_track(job.album, track_no),
            )

        test_wav = ctx.tmp_path / f'track{track_no:02d}_test.wav'
        copy_wav = ctx.tmp_path / f'track{track_no:02d}_copy.wav'
        expected = ctx.expected_sizes.get(track_no)

        if self._tracks_skip_existing(ctx, run, track_no=track_no, idx=idx, log_entry=log_entry):
            return True

        extracted = self._extract_track_secure(
            job=job,
            track_no=track_no,
            test_wav=test_wav,
            copy_wav=copy_wav,
            expected=expected,
            sectors=sectors,
            defeat_cache=ctx.defeat_cache,
            idx=idx,
            report=report,
            notes=ctx.notes,
            ar_verifier=ctx.ar_verifier,
            adaptive_secure=bool(ctx.adaptive_secure_active),
        )
        if self._cancelled:
            self._tracks_finish_pending(ctx, run, abandon=True)
            return False
        if job.test_and_copy and not job.burst_mode and not extracted.matched:
            self._tracks_reject_mismatch(ctx, run, track_no=track_no, idx=idx, extracted=extracted)

        self._tracks_verify_and_report(
            ctx,
            run,
            track_no=track_no,
            idx=idx,
            extracted=extracted,
            log_entry=log_entry,
            sectors=sectors,
            expected=expected,
        )

        if self._cancelled:
            self._tracks_finish_pending(ctx, run, abandon=True)
            return False

        self._tracks_finish_pending(ctx, run)
        if self._cancelled:
            return False

        if self._tracks_skip_encode_existing(
            ctx,
            run,
            track_no=track_no,
            idx=idx,
            extracted=extracted,
            log_entry=log_entry,
        ):
            return True

        self._tracks_queue_encode(
            ctx,
            run,
            track_no=track_no,
            idx=idx,
            extracted=extracted,
            log_entry=log_entry,
        )
        return True

    def _rip_tracks_phase(self, ctx: RipRunContext) -> Path | None:
        """Process every selected track with secure test & copy.

        Encode of track N overlaps extraction of track N+1 (drive-bound rip
        with CPU-bound encode). AccurateRip uses one PCM load per track.
        """
        assert ctx.tmp_path is not None
        status = OverlapStatus(ctx.report)
        run = _TrackPhaseRun(
            status=status,
            album_dir=ctx.album_dir,
            rg_tracker=ctx.rg_tracker,
        )
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix='r2r-enc') as pool:
            run.pool = pool
            for i, track_no in enumerate(ctx.tracks):
                if self._cancelled:
                    self._tracks_finish_pending(ctx, run, abandon=True)
                    ctx.album_dir = run.album_dir
                    return run.album_dir
                if not self._tracks_process_one(
                    ctx, run, track_no=track_no, idx=ctx.unit_index + i
                ):
                    return run.album_dir
            self._tracks_finish_pending(ctx, run, abandon=self._cancelled)

        return run.album_dir

    def _extract_track_secure(
        self,
        *,
        job: RipJob,
        track_no: int,
        test_wav: Path,
        copy_wav: Path,
        expected: int | None,
        sectors: int,
        defeat_cache: bool,
        idx: float,
        report: TrackReportFn,
        notes: list[str],
        ar_verifier: Any = None,
        adaptive_secure: bool = False,
    ) -> _TrackExtract:
        """Secure test&copy. Both passes use paranoia only; CRC retry, then per-track burst.

        When *job.burst_mode* is on, skips secure passes and uses a single -Z extract.
        When *adaptive_secure* is set, a fast first pass is kept only after AccurateRip
        matches; otherwise that WAV is discarded and test & copy starts from scratch.
        """
        if job.burst_mode:
            notes.append(f'Track {track_no}: burst mode (-Z)')
            recovered = self._extract_track_burst(
                job=job,
                track_no=track_no,
                copy_wav=copy_wav,
                expected=expected,
                sectors=sectors,
                idx=idx,
                report=report,
            )
            # Single intentional -Z pass — treat as accepted (no test & copy).
            recovered.matched = True
            return recovered

        fast_fallback = False
        if adaptive_secure and ar_verifier is not None and job.test_and_copy:
            accepted = self._try_fast_first_pass(
                job=job,
                track_no=track_no,
                copy_wav=copy_wav,
                test_wav=test_wav,
                expected=expected,
                sectors=sectors,
                idx=idx,
                report=report,
                ar_verifier=ar_verifier,
            )
            if accepted is not None:
                return accepted
            fast_fallback = True
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.0,
                message=_('Secure re-reading track {n}…').format(n=track_no),
            )

        track_stats = ParanoiaStats()
        attempt_idx = {'n': 0}
        speed_notes: list[str] = []
        t0 = time.monotonic()

        def _on_attempt(attempt: int) -> None:
            attempt_idx['n'] = attempt
            record_secure_retry_speed(attempt, f'Track {track_no}', speed_notes)

        def _retry_speed() -> int | None:
            return secure_retry_read_speed(attempt_idx['n'])

        def _extract_test(dest: Path) -> str:
            attempt = attempt_idx['n']
            if attempt:
                # Translators: {n} is the track number; {attempt} is the retry count.
                test_label = _('Testing track {n} (retry {attempt})…').format(
                    n=track_no, attempt=attempt
                )
            else:
                test_label = _('Testing track {n}…').format(n=track_no)
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.0,
                message=test_label,
            )

            def _test_progress(local: float, *, _label=test_label) -> None:
                local_c = max(0.0, min(1.0, local))
                report(
                    track_no,
                    RipState.RIPPING,
                    index=idx,
                    sub=0.32 * local_c,
                    message=_label,
                )

            mode, st = self._rip_track(
                job.device,
                track_no,
                dest,
                job=job,
                expected_bytes=expected,
                min_ratio=job.min_wav_size_ratio,
                burst_fallback=False,
                force_mode='secure',
                sample_offset=job.sample_offset,
                on_extract_progress=_test_progress,
                expected_sectors=sectors,
                read_speed=_retry_speed(),
            )
            track_stats.merge(st)
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.33,
                message=_('Checking test CRC for track {n}…').format(n=track_no),
            )
            return mode

        def _extract_copy(dest: Path) -> str:
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.35,
                message=_('Copying track {n}…').format(n=track_no),
            )

            def _copy_progress(local: float) -> None:
                local_c = max(0.0, min(1.0, local))
                report(
                    track_no,
                    RipState.RIPPING,
                    index=idx,
                    sub=0.35 + 0.45 * local_c,
                    message=_('Copying track {n}…').format(n=track_no),
                )

            mode, st = self._rip_track(
                job.device,
                track_no,
                dest,
                job=job,
                expected_bytes=expected,
                min_ratio=job.min_wav_size_ratio,
                burst_fallback=False,
                force_mode='secure',
                sample_offset=job.sample_offset,
                on_extract_progress=_copy_progress,
                expected_sectors=sectors,
                read_speed=_retry_speed(),
            )
            track_stats.merge(st)
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.81,
                message=_('Checking CRC for track {n}…').format(n=track_no),
            )
            return mode

        def _flush() -> None:
            if not defeat_cache:
                return
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.33,
                message=_('Defeating drive cache…'),
            )
            avoid0, avoid1 = _track_avoid_span(job.disc_info, track_no)
            flush_drive_cache(
                job.device,
                job.disc_info,
                avoid_start=avoid0,
                avoid_end=avoid1,
            )

        def _test_crc_tick() -> None:
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.33,
                message=_('Checking test CRC for track {n}…').format(n=track_no),
                nudge=True,
            )

        def _copy_crc_tick() -> None:
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.81,
                message=_('Checking CRC for track {n}…').format(n=track_no),
                nudge=True,
            )

        def _on_mismatch(test_crc: str, copy_crc: str, _attempt: int) -> None:
            msg = f'Test/Copy CRC mismatch on track {track_no}: test={test_crc} copy={copy_crc}'
            log.warning('%s', msg)
            notes.append(msg)

        def _on_before_burst() -> None:
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.40,
                message=(
                    _('Test & copy failed on track {n} — recovering that track in burst…').format(
                        n=track_no
                    )
                ),
            )

        def _extract_burst(dest: Path) -> str:
            recovered = self._extract_track_burst(
                job=job,
                track_no=track_no,
                copy_wav=dest,
                expected=expected,
                sectors=sectors,
                idx=idx,
                report=report,
            )
            track_stats.merge(recovered.stats)
            notes.append(f'Track {track_no}: recovered in burst after secure test & copy mismatch')
            return 'burst'

        session = run_secure_test_and_copy(
            test_wav=test_wav,
            copy_wav=copy_wav,
            max_retries=max(0, int(job.test_copy_max_retries)),
            burst_fallback=bool(job.burst_fallback),
            extract_test=_extract_test,
            extract_copy=_extract_copy,
            extract_burst=_extract_burst if job.burst_fallback else None,
            flush=_flush if defeat_cache else None,
            is_cancelled=lambda: self._cancelled,
            unlink=self._unlink_quiet,
            test_crc_tick=_test_crc_tick,
            copy_crc_tick=_copy_crc_tick,
            on_mismatch=_on_mismatch,
            on_attempt=_on_attempt,
            on_before_burst=_on_before_burst,
            label=f'track {track_no}',
        )
        elapsed = time.monotonic() - t0
        attempt_log = speed_notes + list(session.attempt_log)
        if fast_fallback:
            attempt_log.insert(
                0,
                'fast first pass not confirmed; Secure test & copy re-extraction',
            )
        return _TrackExtract(
            mode=session.mode,
            test_crc=session.test_crc if not session.burst_recovered else '',
            copy_crc=session.copy_crc,
            peak=session.peak,
            elapsed=elapsed,
            stats=track_stats,
            matched=session.matched,
            copy_wav=copy_wav,
            test_wav=test_wav,
            error=session.error,
            dual_pass=True,
            test_mode=session.test_mode,
            copy_mode=session.copy_mode,
            attempt_log=attempt_log,
            expected_wav_bytes=int(expected or 0),
            fast_pass_fallback=fast_fallback,
        )

    def _try_fast_first_pass(
        self,
        *,
        job: RipJob,
        track_no: int,
        copy_wav: Path,
        test_wav: Path,
        expected: int | None,
        sectors: int,
        idx: float,
        report: TrackReportFn,
        ar_verifier: Any,
    ) -> _TrackExtract | None:
        """One fast read. Keep it only when AccurateRip matches; otherwise discard."""
        fast_wav = copy_wav.with_name(f'track{track_no:02d}_fast.wav')
        self._unlink_quiet(fast_wav, copy_wav, test_wav)
        report(
            track_no,
            RipState.RIPPING,
            index=idx,
            sub=0.0,
            message=_('Fast first pass on track {n}…').format(n=track_no),
        )

        def _fast_progress(local: float) -> None:
            local_c = max(0.0, min(1.0, local))
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.70 * local_c,
                message=_('Fast first pass on track {n}…').format(n=track_no),
            )

        t0 = time.monotonic()
        try:
            _mode, stats = self._rip_track(
                job.device,
                track_no,
                fast_wav,
                job=job,
                expected_bytes=expected,
                min_ratio=job.min_wav_size_ratio,
                burst_fallback=False,
                force_mode='burst',
                sample_offset=job.sample_offset,
                on_extract_progress=_fast_progress,
                expected_sectors=sectors,
            )
        except Exception:
            self._unlink_quiet(fast_wav, copy_wav, test_wav)
            if self._cancelled:
                raise
            log.info('Fast first pass failed for track %s; Secure re-read', track_no)
            return None

        report(
            track_no,
            RipState.VERIFYING,
            index=idx,
            sub=0.75,
            message=_('Checking AccurateRip for track {n}…').format(n=track_no),
        )
        confirmed = self._fast_first_pass_confirmed(ar_verifier, fast_wav, track_no)
        if not confirmed:
            # Never reuse this WAV as pass 1 of test & copy.
            self._unlink_quiet(fast_wav, copy_wav, test_wav)
            return None

        try:
            fast_wav.replace(copy_wav)
        except OSError:
            self._unlink_quiet(fast_wav, copy_wav, test_wav)
            return None
        elapsed = time.monotonic() - t0
        copy_crc = wav_pcm_crc(copy_wav)
        return _TrackExtract(
            mode='fast-first-pass',
            test_crc='',
            copy_crc=copy_crc,
            peak=None,
            elapsed=elapsed,
            stats=stats,
            matched=True,
            copy_wav=copy_wav,
            test_wav=test_wav,
            dual_pass=False,
            test_mode='',
            copy_mode='fast-first-pass',
            attempt_log=[
                f'fast first pass CRC={copy_crc.upper()} AccurateRip match ({elapsed:.1f}s)'
            ],
            expected_wav_bytes=int(expected or 0),
        )

    def _extract_track_burst(
        self,
        *,
        job: RipJob,
        track_no: int,
        copy_wav: Path,
        expected: int | None,
        sectors: int,
        idx: float,
        report: TrackReportFn,
    ) -> _TrackExtract:
        """Single burst (-Z) extract used for per-track CRC recovery."""
        report(
            track_no,
            RipState.RIPPING,
            index=idx,
            sub=0.40,
            message=_('Burst ripping track {n}…').format(n=track_no),
        )

        def _burst_progress(local: float) -> None:
            local_c = max(0.0, min(1.0, local))
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.40 + 0.15 * local_c,
                message=_('Burst ripping track {n}…').format(n=track_no),
            )

        t0 = time.monotonic()
        mode, st = self._rip_track(
            job.device,
            track_no,
            copy_wav,
            job=job,
            expected_bytes=expected,
            min_ratio=job.min_wav_size_ratio,
            burst_fallback=False,
            force_mode='burst',
            sample_offset=job.sample_offset,
            on_extract_progress=_burst_progress,
            expected_sectors=sectors,
        )
        elapsed = time.monotonic() - t0
        copy_crc = wav_pcm_crc(copy_wav)
        return _TrackExtract(
            mode=mode,
            test_crc='',  # no dual-pass — do not fake a matching test CRC
            copy_crc=copy_crc,
            peak=None,
            elapsed=elapsed,
            stats=st,
            matched=False,
            copy_wav=copy_wav,
            test_wav=copy_wav,
            dual_pass=False,
            test_mode='',
            copy_mode='burst',
            attempt_log=[f'burst extract CRC={copy_crc.upper()} ({elapsed:.1f}s)'],
            expected_wav_bytes=int(expected or 0),
        )

    @staticmethod
    def _unlink_quiet(*paths: Path) -> None:
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _toc_track(disc: DiscInfo | None, track_no: int):
        if disc is None:
            return None
        for t in disc.tracks:
            if t.number == track_no:
                return t
        return None

    @staticmethod
    def _format_extract_mode(
        extracted: _TrackExtract,
        *,
        test_and_copy: bool,
    ) -> str:
        """Human-readable extraction mode for the archival log."""
        if extracted.mode == 'fast-first-pass':
            return 'fast first pass (AccurateRip verified)'
        if not test_and_copy or not extracted.dual_pass:
            if extracted.mode == 'burst':
                return 'burst (-Z, no test & copy)'
            return 'secure (single pass)'
        test_m = extracted.test_mode or 'secure'
        copy_m = extracted.copy_mode or extracted.mode or 'secure'
        if extracted.matched and test_m == 'secure' and copy_m == 'secure':
            if extracted.fast_pass_fallback:
                return 'secure (test & copy) after fast first pass'
            return 'secure (test & copy)'
        if extracted.mode == 'burst' or copy_m == 'burst':
            return 'burst (per-track recovery after CRC mismatch)'
        return (
            f'mixed (test={test_m}, copy={copy_m}; test & copy CRC verified)'
            if extracted.matched
            else f'mixed (test={test_m}, copy={copy_m})'
        )

    @staticmethod
    def _fill_log_entry_outputs(log_entry, dests, written: list[Path]) -> None:
        """Primary path → Filename; non-primary also-encode paths → Also."""
        if log_entry is None:
            return
        primary: Path | None = None
        extras: list[Path] = []
        for dest, out_path in zip(dests, written, strict=True):
            if dest.primary and primary is None:
                primary = out_path
            else:
                extras.append(out_path)
        if primary is None and written:
            primary = written[0]
            extras = list(written[1:])
        if primary is not None:
            log_entry.output_path = primary
            log_entry.filename = primary.name
        log_entry.extra_outputs = extras

    @staticmethod
    def _apply_extract_to_log(
        log_entry,
        *,
        extracted: _TrackExtract,
        sectors: int,
        expected_bytes: int | None,
        test_and_copy: bool,
        intentional_burst: bool = False,
        rip_log=None,
    ) -> None:
        if log_entry is None:
            return
        log_entry.extract_mode = ExtractMixin._format_extract_mode(
            extracted,
            test_and_copy=test_and_copy,
        )
        log_entry.extract_seconds = extracted.elapsed
        log_entry.extract_speed_x = extraction_speed_x(sectors, extracted.elapsed)
        # Only record a test CRC when a real dual-pass was performed.
        if extracted.dual_pass:
            log_entry.test_crc = extracted.test_crc
            log_entry.copy_crc = extracted.copy_crc
            log_entry.crc_verified = bool(extracted.matched)
        else:
            log_entry.test_crc = ''
            log_entry.copy_crc = extracted.copy_crc
            log_entry.crc_verified = None
        log_entry.peak_percent = extracted.peak
        log_entry.quality_percent = extracted.stats.quality_percent(sectors)
        log_entry.error_correction_lines = extracted.stats.summary_lines(length_sectors=sectors)
        recovered_burst = extracted.mode == 'burst' and not intentional_burst
        log_entry.had_errors = bool(
            extracted.stats.had_errors
            or recovered_burst
            or (extracted.dual_pass and not extracted.matched)
        )
        if extracted.stats.had_errors or recovered_burst:
            log_entry.status = 'finished with errors'
        else:
            log_entry.status = 'OK'
        log_entry.expected_wav_bytes = int(expected_bytes or extracted.expected_wav_bytes or 0)
        try:
            log_entry.wav_bytes = extracted.copy_wav.stat().st_size
        except OSError:
            pass
        log_entry.attempt_log = list(extracted.attempt_log)
        if extracted.mode == 'fast-first-pass':
            log_entry.notes.append('Verified by AccurateRip on the fast first pass')
        elif extracted.fast_pass_fallback:
            log_entry.notes.append(
                'Fast first pass was not confirmed; Secure test & copy re-extraction'
            )
        if extracted.dual_pass and extracted.matched:
            log_entry.notes.append(f'Test and copy CRCs match ({extracted.copy_crc.upper()})')
        elif extracted.mode == 'burst' and extracted.dual_pass:
            log_entry.notes.append(
                'Secure test & copy mismatched; this track recovered in burst (-Z)'
            )
        elif extracted.mode == 'burst' and intentional_burst:
            log_entry.notes.append('Burst mode (-Z); paranoia disabled')
        elif extracted.mode == 'burst':
            log_entry.notes.append('Secure paranoia failed — burst (-Z) used for final audio')
        if recovered_burst and rip_log is not None:
            rip_log.history.append(
                f'Track {log_entry.number}: secure pass superseded by burst (-Z) recovery'
            )
        if (
            log_entry.expected_wav_bytes > 0
            and log_entry.wav_bytes > 0
            and abs(log_entry.wav_bytes - log_entry.expected_wav_bytes) > 44
        ):
            log_entry.notes.append(
                f'WAV size differs from TOC estimate by '
                f'{log_entry.wav_bytes - log_entry.expected_wav_bytes:+d} bytes'
            )

    def _rip_track(
        self,
        device: str,
        track_number: int,
        wav_path: Path,
        *,
        job: RipJob | None = None,
        expected_bytes: int | None = None,
        min_ratio: float = SECURE_MIN_WAV_RATIO,
        burst_fallback: bool = False,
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
          - ``None`` — archival secure first, optional ``-Z`` on extract failure
          - ``'burst'`` — burst only (``-Z``)
          - ``'secure'`` — archival secure only (``-X``, no burst)
        """
        primary_mode = force_mode if force_mode in ('secure', 'burst') else 'secure'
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
                burst_fallback=burst_fallback and primary_mode != 'secure',
                force_mode=primary_mode,
                sample_offset=sample_offset,
                overread=job.overread if job is not None else None,
                on_burst=on_burst,
                on_extract_progress=on_extract_progress,
                read_speed=read_speed if primary_mode != 'burst' else None,
            )
            if assert_expected:
                trim_wav_to_expected(wav_path, int(assert_expected))
            return mode, stats

        primary_timeout = _extract_timeout(expected_bytes, mode=primary_mode)
        burst_timeout = _extract_timeout(expected_bytes, mode='burst')
        expected_frames = max(0, int(expected_sectors)) * FRAMES_PER_SECTOR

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
                read_speed=read_speed if primary_mode != 'burst' else None,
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

        return self._extract_with_burst_fallback(
            wav_path,
            track_number=track_number,
            expected_bytes=expected_bytes,
            min_ratio=min_ratio,
            burst_fallback=burst_fallback and primary_mode != 'secure',
            primary_mode=primary_mode,
            run_primary=run_primary,
            run_burst=run_burst,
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
        burst_fallback: bool = False,
        force_mode: str | None = None,
        sample_offset: int = 0,
        overread: OverreadCapability | None = None,
        on_burst: Callable[[], None] | None = None,
        on_extract_progress: Callable[[float], None] | None = None,
        timeout_secure: int | None = None,
        timeout_burst: int | None = None,
        read_speed: int | None = None,
    ) -> tuple[str, ParanoiaStats]:
        """Extract a sector span (Copy Image / continuous audio).

        *expected_bytes* gates WAV completeness (TOC size).
        *progress_expected_bytes* should match the actual read span when
        overread widens the extract (defaults to *expected_bytes*).
        """
        primary_mode = force_mode if force_mode in ('secure', 'burst') else 'secure'
        if timeout_secure is None:
            timeout_secure = _extract_timeout(expected_bytes, mode=primary_mode)
        if timeout_burst is None:
            timeout_burst = _extract_timeout(expected_bytes, mode='burst')
        expected_frames = max(0, int(end_sector) - int(start_sector)) * FRAMES_PER_SECTOR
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
                0,
                expected_bytes=expected_bytes,
                min_ratio=max(0.5, min_ratio * 0.85),
                label='burst',
            )
            return 'burst', burst_stats

        return self._extract_with_burst_fallback(
            wav_path,
            track_number=0,
            expected_bytes=expected_bytes,
            min_ratio=min_ratio,
            burst_fallback=burst_fallback and primary_mode != 'secure',
            primary_mode=primary_mode,
            run_primary=run_primary,
            run_burst=run_burst,
            on_burst=on_burst,
            what=f'span [{start_sector}, {end_sector})',
        )

    def _extract_with_burst_fallback(
        self,
        wav_path: Path,
        *,
        track_number: int,
        expected_bytes: int | None,
        min_ratio: float,
        burst_fallback: bool,
        primary_mode: str,
        run_primary: Callable[[], ParanoiaStats],
        run_burst: Callable[[], ParanoiaStats],
        on_burst: Callable[[], None] | None,
        what: str,
    ) -> tuple[str, ParanoiaStats]:
        """Primary extract first; on incomplete/failure, optional ``-Z`` burst."""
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
            if self._secure_pass_needs_burst(primary_stats, wav_path, expected_bytes):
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
            if not self._secure_pass_needs_burst(primary_stats, wav_path, expected_bytes):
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

        if not burst_fallback:
            raise RuntimeError(f'{mode_label.capitalize()} rip failed for {what}: {primary_err}')

        if on_burst is not None:
            on_burst()

        try:
            if wav_path.exists():
                wav_path.unlink()
        except OSError:
            pass

        try:
            burst_stats = run_burst()
            self._assert_wav_ok(
                wav_path,
                track_number,
                expected_bytes=expected_bytes,
                min_ratio=max(0.5, min_ratio * 0.85),
                label='burst',
            )
        except Exception as exc:
            raise RuntimeError(
                f'{mode_label.capitalize()} and burst rip both failed for {what}. '
                f'{mode_label.capitalize()}: {primary_err}; burst: {exc}'
            ) from exc

        log.info('%s recovered via burst mode (-Z)', what)
        combined = primary_stats.merge(burst_stats) if primary_stats.reads else burst_stats
        return 'burst', combined

    @staticmethod
    def _secure_pass_needs_burst(
        stats: ParanoiaStats,
        wav_path: Path,
        expected_bytes: int | None,
    ) -> bool:
        """True when a size-OK secure pass still should try burst.

        cdparanoia with ``-X`` can leave a large but truncated WAV after skips;
        prefer burst recovery on hard errors even when the process "finished".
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
