# SPDX-License-Identifier: GPL-3.0-or-later
"""HTOA extraction, validation, and Test & Copy wiring."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ready2rip.disc.cache import flush_drive_cache
from ready2rip.disc.htoa import (
    htoa_display_title,
    is_digitally_silent,
)
from ready2rip.disc.overread import OverreadCapability, overread_span
from ready2rip.i18n import _
from ready2rip.rip.engine_helpers import _extract_timeout
from ready2rip.rip.engine_state import EngineCollaborator
from ready2rip.rip.engine_types import (
    RipState,
    _TrackExtract,
)
from ready2rip.rip.job_extract import (
    job_extract_mode,
    recovery_timeout_seconds,
)
from ready2rip.rip.paranoia_stats import ParanoiaStats
from ready2rip.rip.riplog import analyze_wav_for_log
from ready2rip.rip.run_context import RipRunContext
from ready2rip.rip.test_copy import run_secure_test_copy_session
from ready2rip.settings_defs import normalize_existing_files_policy

if TYPE_CHECKING:
    from ready2rip.rip.test_copy import SecureTestCopyResult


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
    dual_pass: bool = False
    session: SecureTestCopyResult | None = None
    peak: float | None = None
    test_crc: str = ''
    copy_crc: str = ''
    wav_for_encode: Path | None = None
    elapsed: float = 0.0
    stats: ParanoiaStats = field(default_factory=ParanoiaStats)


def _facade_extract_htoa():
    """Resolve extract_htoa through the facade so tests can patch it."""
    from ready2rip.rip import engine_extract

    return engine_extract.extract_htoa


class HtoaExtractor(EngineCollaborator):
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
    ) -> ParanoiaStats:
        job = ctx.job
        extract = _facade_extract_htoa()
        expected = 44 + int(htoa_info.length_sectors) * 2352

        def _read(speed: int | None, timeout: int) -> ParanoiaStats:
            stats = extract(
                job.device,
                htoa_info,
                dest,
                timeout=timeout,
                mode=pass_mode,
                sample_offset=job.sample_offset,
                overread=job.overread,
                read_speed=speed,
                is_cancelled=lambda: self._cancelled,
                register_proc=self._register_paranoia_proc,
                unregister_proc=self._unregister_paranoia_proc,
            )
            if not isinstance(stats, ParanoiaStats):
                stats = ParanoiaStats()
            if pass_mode == 'secure' and self._secure_pass_aborted(stats, dest, expected):
                raise RuntimeError('HTOA secure pass aborted or incomplete after skips')
            return stats

        if pass_mode == 'recovery':
            limited = recovery_timeout_seconds(job)
            timeout = None if limited is None else limited

            def _run_at_speed(speed_timeout: tuple[int | None, int | None]) -> ParanoiaStats:
                speed, remaining = speed_timeout
                attempt_timeout = 10**9 if remaining is None else max(1, int(remaining))
                chosen = read_speed if read_speed is not None else speed
                return _read(chosen, attempt_timeout)

            _mode, stats = self._extract_recovery_with_retries(
                dest,
                track_number=0,
                expected_bytes=None,
                min_ratio=1.0,
                timeout=timeout,
                run_at_speed=_run_at_speed,
                check_wav=False,
                raise_last=True,
                unlink=False,
                speeds=(read_speed,) if read_speed is not None else None,
                keep_trying_after_deadline=True,
                log_retries=False,
            )
            return stats
        return _read(read_speed, 600)

    def _htoa_extract_first_pass(
        self,
        ctx: RipRunContext,
        htoa_info,
        state: _HtoaExtractState,
    ) -> bool:
        """Extract the first HTOA WAV in the job's extract mode."""
        job = ctx.job
        htoa_mode = job_extract_mode(job)
        try:
            state.report(
                RipState.RIPPING,
                0.05,
                _('Reading HTOA…'),
            )
            state.stats.merge(
                self._htoa_extract_wav(ctx, htoa_info, state.test_wav, pass_mode=htoa_mode)
            )
            if htoa_mode == 'burst':
                state.mode = 'burst'
                state.notes.append('HTOA extracted in burst mode')
            return True
        except Exception as exc:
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
            length = int(htoa_info.length_sectors)

            def _htoa_flush() -> None:
                state.report(RipState.RIPPING, 0.25, _('Defeating drive cache before HTOA copy…'))
                flush_drive_cache(
                    job.device,
                    job.disc_info,
                    avoid_start=0,
                    avoid_end=htoa_info.length_sectors,
                )

            def _extract_test(dest: Path, _attempt: int, read_speed: int | None) -> str:
                state.stats.merge(
                    self._htoa_extract_wav(
                        ctx,
                        htoa_info,
                        dest,
                        pass_mode='secure',
                        read_speed=read_speed,
                    )
                )
                return 'secure'

            def _extract_copy(dest: Path, _attempt: int, read_speed: int | None) -> str:
                state.report(RipState.RIPPING, 0.35, _('Copying HTOA…'))
                state.stats.merge(
                    self._htoa_extract_wav(
                        ctx,
                        htoa_info,
                        dest,
                        pass_mode='secure',
                        read_speed=read_speed,
                    )
                )
                return 'secure'

            def _read_span(start: int, end: int, dest: Path, speed: int | None) -> ParanoiaStats:
                state.report(
                    RipState.RIPPING,
                    0.55,
                    _('Re-reading damaged sectors on HTOA…'),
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

            def _flush_range() -> None:
                flush_drive_cache(
                    job.device,
                    job.disc_info,
                    avoid_start=0,
                    avoid_end=length,
                )

            session = run_secure_test_copy_session(
                test_wav=state.test_wav,
                copy_wav=state.copy_wav,
                max_retries=max(0, int(job.test_copy_max_retries)),
                label='HTOA',
                extract_test=_extract_test,
                extract_copy=_extract_copy,
                flush=_htoa_flush,
                defeat_cache=bool(ctx.defeat_cache),
                repair_length=length,
                repair_start_sector=overread_span(
                    0,
                    length,
                    sample_offset=int(job.sample_offset),
                    overread=(
                        job.overread
                        if isinstance(job.overread, OverreadCapability)
                        else OverreadCapability()
                    ),
                    at_disc_start=True,
                    at_disc_end=False,
                )[0],
                repair_sample_offset=int(job.sample_offset),
                repair_read_span=_read_span,
                repair_flush=_flush_range,
                is_cancelled=lambda: self._cancelled,
                unlink=self._unlink_quiet,
                reuse_initial_test=True,
                compute_peak=True,
            )
            state.session = session
            if not session.matched:
                raise RuntimeError(
                    f'HTOA test/copy CRC mismatch '
                    f'(test={session.test_crc} copy={session.copy_crc}); '
                    f'secure retries exhausted'
                )
            if session.sector_repaired:
                state.notes.append(
                    f'HTOA Test CRC {session.test_crc.upper()} / '
                    f'Repaired Copy CRC {session.copy_crc.upper()} — verified by sector repair'
                )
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

    def _htoa_skip_existing(
        self,
        ctx: RipRunContext,
        state: _HtoaExtractState,
    ) -> tuple[bool, Path | None, list[Path], list[str]] | None:
        """Return existing HTOA outputs when Skip finds every target present."""
        job = ctx.job
        if normalize_existing_files_policy(job.existing_files) != 'skip':
            return None
        safe_title = ''.join(c if c not in '<>:"/\\|?*' else '_' for c in state.title)
        filename = f'00 - {safe_title}'
        dests = self._destinations_for_track(job, 1, filename=filename)
        all_dests = self._probe_destinations_for_track(job, 1, filename=filename)
        existing_paths = [dest.out_path for dest in all_dests if dest.out_path.is_file()]
        if dests or not existing_paths:
            return None
        primary = next((dest for dest in all_dests if dest.primary), None)
        primary_out = (
            primary.out_path
            if primary is not None and primary.out_path.is_file()
            else existing_paths[0]
        )
        state.notes.append(
            f'Skipped existing HTOA file: {", ".join(path.name for path in existing_paths)}'
        )
        if state.log_entry is not None:
            state.log_entry.status = 'skipped (exists)'
            state.log_entry.output_path = primary_out
            state.log_entry.filename = primary_out.name
            state.log_entry.extra_outputs = [path for path in existing_paths if path != primary_out]
        state.report(
            RipState.DONE,
            1.0,
            _('Skipped existing HTOA → {name}').format(name=primary_out.name),
        )
        return True, primary_out, existing_paths, state.notes

    def _htoa_encode_missing_companions(
        self,
        ctx: RipRunContext,
        htoa_info,
        state: _HtoaExtractState,
    ) -> tuple[bool, Path | None, list[Path], list[str]] | None:
        """Encode missing HTOA companions from the existing primary file."""
        job = ctx.job
        if (
            normalize_existing_files_policy(job.existing_files) != 'skip'
            or not job.also_encode
            or ctx.tmp_path is None
        ):
            return None
        safe_title = ''.join(c if c not in '<>:"/\\|?*' else '_' for c in state.title)
        filename = f'00 - {safe_title}'
        dests = self._destinations_for_track(job, 1, filename=filename)
        if not dests or any(dest.primary for dest in dests):
            return None
        all_dests = self._probe_destinations_for_track(job, 1, filename=filename)
        primary = next((dest for dest in all_dests if dest.primary), None)
        if primary is None or not primary.out_path.is_file():
            return None
        wav = ctx.tmp_path / 'htoa_from_existing.wav'
        decoded = self._decode_existing(primary.out_path, wav)
        if self._cancelled:
            self._unlink_quiet(wav)
            raise RuntimeError('Rip cancelled')
        if not decoded:
            self._unlink_quiet(wav)
            reason = f'HTOA companion encode failed: could not decode {primary.out_path.name}'
            state.notes.append(reason)
            kept = [dest.out_path for dest in all_dests if dest.out_path.is_file()]
            if state.log_entry is not None:
                state.log_entry.status = 'FAILED'
                state.log_entry.output_path = primary.out_path
                state.log_entry.filename = primary.out_path.name
                state.log_entry.notes.append(reason)
            ctx.htoa_failed = True
            return False, primary.out_path, kept, state.notes
        state.wav_for_encode = wav
        state.notes.append('Encoding missing HTOA companion from existing primary')
        try:
            result = self._htoa_encode_outputs(ctx, htoa_info, state)
            if state.log_entry is not None:
                state.log_entry.extract_mode = 'existing file (companion encode)'
                state.log_entry.truncated = False
                state.log_entry.notes = [
                    note
                    for note in state.log_entry.notes
                    if not note.startswith(('Recovery', 'Burst (no error recovery)'))
                ]
            return result
        finally:
            try:
                wav.unlink(missing_ok=True)
            except OSError:
                pass

    def _htoa_encode_outputs(
        self,
        ctx: RipRunContext,
        htoa_info,
        state: _HtoaExtractState,
    ) -> tuple[bool, Path | None, list[Path], list[str]]:
        job = ctx.job
        assert state.wav_for_encode is not None
        safe_title = ''.join(c if c not in '<>:"/\\|?*' else '_' for c in state.title)
        filename = f'00 - {safe_title}'
        all_dests = self._probe_destinations_for_track(job, 1, filename=filename)
        dests = self._destinations_for_track(job, 1, filename=filename)
        skip_existing = normalize_existing_files_policy(job.existing_files) == 'skip'
        if skip_existing and not dests:
            existing_paths = [dest.out_path for dest in all_dests if dest.out_path.is_file()]
            primary = next((dest for dest in all_dests if dest.primary), None)
            primary_out = (
                primary.out_path
                if primary is not None and primary.out_path.is_file()
                else (existing_paths[0] if existing_paths else None)
            )
            if primary_out is not None:
                state.notes.append(
                    f'Skipped existing HTOA file: {", ".join(path.name for path in existing_paths)}'
                )
                if state.log_entry is not None:
                    state.log_entry.status = 'skipped (exists)'
                    state.log_entry.output_path = primary_out
                    state.log_entry.filename = primary_out.name
                self._unlink_quiet(state.test_wav, state.copy_wav)
                state.report(
                    RipState.DONE,
                    1.0,
                    _('Skipped existing HTOA → {name}').format(name=primary_out.name),
                )
                return True, primary_out, existing_paths, state.notes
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
        if skip_existing:
            encoded_paths = {dest.out_path for dest in dests}
            for dest in all_dests:
                if dest.out_path in encoded_paths or not dest.out_path.is_file():
                    continue
                if dest.out_path not in htoa_outputs:
                    htoa_outputs.append(dest.out_path)
                state.notes.append(f'Skipped existing HTOA file: {dest.out_path.name}')
        primary_dest = next(
            (dest for dest in (all_dests if skip_existing else dests) if dest.primary), None
        )
        if primary_dest is not None and primary_dest.out_path.is_file():
            primary_out = primary_dest.out_path
        else:
            primary_out = htoa_outputs[0] if htoa_outputs else None
        if primary_out is None:
            self._unlink_quiet(state.test_wav, state.copy_wav)
            return False, None, [], state.notes

        if state.log_entry is not None:
            session = state.session
            extracted = _TrackExtract(
                mode=state.mode,
                test_crc=state.test_crc if state.dual_pass else '',
                copy_crc=state.copy_crc or state.test_crc,
                peak=state.peak,
                elapsed=state.elapsed,
                stats=state.stats,
                matched=bool(state.dual_pass and session is not None and session.matched),
                sector_repaired=bool(session is not None and session.sector_repaired),
                copy_wav=state.wav_for_encode,
                test_wav=state.test_wav,
                dual_pass=state.dual_pass,
                test_mode=(session.test_mode if session is not None else ''),
                copy_mode=(
                    session.copy_mode
                    if session is not None
                    else ('burst' if state.mode == 'burst' else state.mode)
                ),
                attempt_log=list(session.attempt_log) if session is not None else [],
                expected_wav_bytes=44 + int(htoa_info.length_sectors) * 2352,
                truncated=(
                    state.mode == 'recovery'
                    and state.wav_for_encode is not None
                    and self._recovery_wav_truncated(
                        state.wav_for_encode,
                        44 + int(htoa_info.length_sectors) * 2352,
                    )
                ),
            )
            self._apply_extract_to_log(
                state.log_entry,
                extracted=extracted,
                sectors=int(htoa_info.length_sectors),
                expected_bytes=extracted.expected_wav_bytes,
                test_and_copy=bool(job.test_and_copy and not job.burst_mode),
                intentional_burst=bool(job.burst_mode),
                rip_log=ctx.rip_log,
                track_start_sector=0,
            )
            if skip_existing:
                log_dests = [dest for dest in all_dests if dest.out_path.is_file()]
                log_paths = [dest.out_path for dest in log_dests]
                self._fill_log_entry_outputs(
                    state.log_entry,
                    log_dests or dests,
                    log_paths or htoa_outputs,
                )
            else:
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
        skipped = self._htoa_skip_existing(ctx, state)
        if skipped is not None:
            return skipped
        companions = self._htoa_encode_missing_companions(ctx, htoa_info, state)
        if companions is not None:
            return companions
        if not self._htoa_extract_first_pass(ctx, htoa_info, state):
            return False, None, [], state.notes
        if self._htoa_skip_if_silent(htoa_info, state):
            return False, None, [], state.notes

        state.notes.append(f'Non-silent HTOA detected ({htoa_info.duration_label}) — ripping')

        try:
            self._htoa_test_and_copy(ctx, htoa_info, state)
        except Exception as exc:
            if self._cancelled:
                raise
            state.notes.append(f'HTOA extract failed: {exc}')
            if state.log_entry is not None:
                state.log_entry.status = 'FAILED'
                state.log_entry.notes.append(str(exc))
            self._unlink_quiet(state.test_wav, state.copy_wav)
            return False, None, [], state.notes
        return self._htoa_encode_outputs(ctx, htoa_info, state)
