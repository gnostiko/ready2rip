# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-track Secure, Recovery, and Burst extraction."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ready2rip.accuraterip import (
    AccurateRipConfidence,
    local_verify_fail,
    local_verify_ok,
)
from ready2rip.disc.cache import flush_drive_cache
from ready2rip.i18n import _
from ready2rip.rip.cue import (
    cue_file_type_for_extension,
    multi_file_cue_basename,
    write_multi_file_cue_sheet,
)
from ready2rip.rip.engine_helpers import (
    _extract_timeout,
    _track_avoid_span,
)
from ready2rip.rip.engine_state import EngineCollaborator
from ready2rip.rip.engine_types import (
    RipState,
    _PendingEncode,
    _TrackExtract,
)
from ready2rip.rip.job_extract import job_extract_mode
from ready2rip.rip.paranoia_stats import ParanoiaStats
from ready2rip.rip.progress_pulse import ProgressPulse
from ready2rip.rip.riplog import (
    analyze_wav_for_log,
    extraction_speed_x,
    title_for_track,
    wav_pcm_crc,
)
from ready2rip.rip.run_context import RipRunContext
from ready2rip.rip.secure import (
    RECOVERY_MIN_WAV_RATIO,
    wav_size_minimum,
)
from ready2rip.rip.status_text import OverlapStatus
from ready2rip.rip.test_copy import run_secure_test_copy_session
from ready2rip.settings_defs import normalize_existing_files_policy

log = logging.getLogger('ready2rip.rip.engine')

if TYPE_CHECKING:
    from ready2rip.accuraterip import AccurateRipResult
    from ready2rip.disc.probe import DiscInfo
    from ready2rip.rip.engine_types import (
        RipJob,
        TrackReportFn,
    )


@dataclass
class _TrackPhaseRun:
    """Overlap-encode state for :meth:`TrackPass._rip_tracks_phase`."""

    pending: _PendingEncode | None = None
    status: OverlapStatus | None = None
    pool: Any = None
    album_dir: Path | None = None
    rg_tracker: Any = None


class TrackPass(EngineCollaborator):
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
            except Exception as enc_exc:
                written = None
                if not self._cancelled:
                    failed_no = int(job_pending.track_no)
                    if failed_no not in ctx.failed_tracks:
                        ctx.failed_tracks.append(failed_no)
                    if job_pending.log_entry is not None:
                        job_pending.log_entry.status = 'FAILED'
                        if str(enc_exc) and str(enc_exc) not in job_pending.log_entry.notes:
                            job_pending.log_entry.notes.append(str(enc_exc))
            if written:
                ctx.encoded_outputs.extend(written)
                self._tracks_note_companions(ctx, job_pending.track_no, job_pending.dests, written)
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
                kept_primary, kept_dir = self._tracks_keep_skipped_primary(ctx, run, job_pending)
                if kept_primary is not None:
                    primary_out = kept_primary
                    album_dir = kept_dir or album_dir
                self._unlink_quiet(job_pending.test_wav, job_pending.copy_wav)
                if job_pending.log_entry is not None and primary_out is not None:
                    self._fill_log_entry_outputs(
                        job_pending.log_entry,
                        job_pending.dests,
                        written,
                    )
                    if kept_primary is not None:
                        job_pending.log_entry.output_path = kept_primary
                        job_pending.log_entry.filename = kept_primary.name
                        job_pending.log_entry.extra_outputs = [
                            path for path in written if path != kept_primary
                        ]
                    self._tracks_note_skipped_companions(ctx.job, job_pending)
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

        try:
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
        except Exception as enc_exc:
            failed_no = int(job_pending.track_no)
            if normalize_existing_files_policy(job.existing_files) == 'skip':
                # Skip only queues absent or rewritable files, so any present now came from us.
                ctx.encoded_outputs.extend(
                    dest.out_path for dest in job_pending.dests if dest.out_path.is_file()
                )
            if not self._cancelled:
                if failed_no not in ctx.failed_tracks:
                    ctx.failed_tracks.append(failed_no)
                # No output was written, so the extract's verify result no longer applies.
                ctx.ar_results[:] = [
                    row for row in ctx.ar_results if int(row.track_number) != failed_no
                ]
                if job_pending.log_entry is not None:
                    job_pending.log_entry.accuraterip = None
            if job_pending.log_entry is not None:
                job_pending.log_entry.status = 'FAILED'
                if str(enc_exc) and str(enc_exc) not in job_pending.log_entry.notes:
                    job_pending.log_entry.notes.append(str(enc_exc))
            self._unlink_quiet(job_pending.test_wav, job_pending.copy_wav)
            raise
        ctx.encoded_outputs.extend(written)
        self._tracks_note_companions(ctx, job_pending.track_no, job_pending.dests, written)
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
        kept_primary, kept_dir = self._tracks_keep_skipped_primary(ctx, run, job_pending)
        if kept_primary is not None:
            primary_out = kept_primary
            album_dir = kept_dir or album_dir
        self._unlink_quiet(job_pending.test_wav, job_pending.copy_wav)
        if job_pending.log_entry is not None and primary_out is not None:
            self._fill_log_entry_outputs(
                job_pending.log_entry,
                job_pending.dests,
                written,
            )
            if kept_primary is not None:
                job_pending.log_entry.output_path = kept_primary
                job_pending.log_entry.filename = kept_primary.name
                job_pending.log_entry.extra_outputs = [
                    path for path in written if path != kept_primary
                ]
            self._tracks_note_skipped_companions(ctx.job, job_pending)
            if job_pending.log_entry.status != 'finished with errors':
                job_pending.log_entry.status = 'OK'
        done_extra = ''
        if job_pending.extracted.mode == 'burst':
            done_extra = _(' (burst)')
        elif job.test_and_copy and job_pending.extracted.sector_repaired:
            done_extra = _(' (verified by sector repair)')
        elif (
            job.test_and_copy
            and job_pending.extracted.copy_crc
            and job_pending.extracted.test_crc
            and job_pending.extracted.test_crc.lower() == job_pending.extracted.copy_crc.lower()
        ):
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

    @staticmethod
    def _tracks_note_companions(ctx: RipRunContext, track_no: int, dests, paths) -> None:
        """Remember which companion files belong to *track_no*."""
        for dest, path in zip(dests, paths, strict=True):
            if dest.primary:
                continue
            companions = ctx.track_companions.setdefault(int(track_no), [])
            if path not in companions:
                companions.append(path)

    def _tracks_note_kept_companions(self, ctx: RipRunContext, track_no: int) -> None:
        kept = [
            dest
            for dest in self._probe_destinations_for_track(ctx.job, track_no)
            if not dest.primary and dest.out_path.is_file()
        ]
        self._tracks_note_companions(ctx, track_no, kept, [dest.out_path for dest in kept])

    def _tracks_keep_skipped_primary(
        self,
        ctx: RipRunContext,
        run: _TrackPhaseRun,
        job_pending: _PendingEncode,
    ) -> tuple[Path | None, Path | None]:
        """Keep an existing primary file when Skip encoded only companion formats."""
        job = ctx.job
        if normalize_existing_files_policy(job.existing_files) != 'skip':
            return None, None
        all_dests = self._probe_destinations_for_track(job, job_pending.track_no)
        self._tracks_note_kept_companions(ctx, job_pending.track_no)
        extras: list[Path] = []
        primary = next((dest for dest in all_dests if dest.primary), None)
        for dest in all_dests:
            if not dest.out_path.is_file():
                continue
            if dest.out_path not in ctx.outputs:
                ctx.outputs.append(dest.out_path)
            if run.rg_tracker is not None:
                run.rg_tracker.submit(dest.out_path)
            if not dest.primary:
                extras.append(dest.out_path)
        if primary is None or not primary.out_path.is_file():
            return None, None
        if not any(
            int(number) == int(job_pending.track_no) for number, _path in ctx.track_output_pairs
        ):
            ctx.track_output_pairs.append((job_pending.track_no, primary.out_path))
        if not any(dest.primary for dest in job_pending.dests):
            return primary.out_path, primary.meta_dir
        return None, None

    def _tracks_note_skipped_companions(self, job, job_pending: _PendingEncode) -> None:
        """Add already-present companion files to the rip-log Also list."""
        if job_pending.log_entry is None:
            return
        if normalize_existing_files_policy(job.existing_files) != 'skip':
            return
        extras = list(job_pending.log_entry.extra_outputs)
        for dest in self._probe_destinations_for_track(job, job_pending.track_no):
            if dest.primary or not dest.out_path.is_file():
                continue
            if dest.out_path not in extras:
                extras.append(dest.out_path)
        job_pending.log_entry.extra_outputs = extras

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
        self._tracks_note_kept_companions(ctx, track_no)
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
        if run.rg_tracker is not None:
            for dest in self._probe_destinations_for_track(job, track_no):
                if dest.out_path.is_file():
                    run.rg_tracker.submit(dest.out_path)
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
        if self._tracks_verification_failed(ctx, track_no) and self._tracks_should_stop_on_failure(
            job
        ):
            self._tracks_stop_after_failure(
                ctx,
                run,
                track_no=track_no,
                idx=idx,
                log_entry=log_entry,
                reason=f'Track {track_no} failed Secure verification',
                already_verified=True,
            )
            return True
        return True

    def _tracks_encode_missing_companions(
        self,
        ctx: RipRunContext,
        run: _TrackPhaseRun,
        *,
        track_no: int,
        idx: float,
        log_entry,
    ) -> bool:
        """Encode missing also-encode files from the existing primary, without re-ripping."""
        job = ctx.job
        report = run.status
        assert report is not None
        assert ctx.tmp_path is not None
        if normalize_existing_files_policy(job.existing_files) != 'skip' or not job.also_encode:
            return False
        dests = self._destinations_for_track(job, track_no)
        if not dests or any(dest.primary for dest in dests):
            return False
        existing = self._probe_destinations_for_track(job, track_no)
        primary = next((dest for dest in existing if dest.primary), None)
        if primary is None or not primary.out_path.is_file():
            return False
        self._tracks_finish_pending(ctx, run)
        if self._cancelled:
            return True
        wav = ctx.tmp_path / f'track{track_no:02d}_from_existing.wav'
        decoded = self._decode_existing(primary.out_path, wav)
        if self._cancelled:
            self._unlink_quiet(wav)
            return True
        if not decoded:
            self._unlink_quiet(wav)
            reason = (
                f'Could not decode existing {primary.out_path.name} '
                f'to encode missing companion for track {track_no}'
            )
            ctx.notes.append(reason)
            if track_no not in ctx.failed_tracks:
                ctx.failed_tracks.append(int(track_no))
            ctx.undecodable_tracks.append(int(track_no))
            if log_entry is not None:
                log_entry.status = 'FAILED'
                log_entry.output_path = primary.out_path
                log_entry.filename = primary.out_path.name
                log_entry.notes.append('Could not decode existing primary for companion encode')
            if primary.out_path not in ctx.outputs:
                ctx.outputs.append(primary.out_path)
            ctx.track_output_pairs.append((track_no, primary.out_path))
            run.album_dir = primary.meta_dir
            ctx.album_dir = run.album_dir
            if run.rg_tracker is not None:
                run.rg_tracker.submit(primary.out_path)
            report(
                track_no,
                RipState.DONE,
                index=idx,
                sub=1.0,
                message=_('Track {n}: could not encode companion from existing file').format(
                    n=track_no
                ),
                verify_result=local_verify_fail(track_no, reason),
            )
            if self._tracks_should_stop_on_failure(job):
                self._tracks_stop_after_failure(
                    ctx,
                    run,
                    track_no=track_no,
                    idx=idx,
                    log_entry=log_entry,
                    reason=reason,
                    already_verified=True,
                )
            return True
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
            decoded_wav=wav,
        )
        if self._cancelled:
            self._unlink_quiet(wav)
            return True
        self._tracks_note_kept_companions(ctx, track_no)
        run.album_dir = primary.meta_dir
        ctx.album_dir = run.album_dir
        if run.rg_tracker is not None:
            for dest in existing:
                if dest.out_path.is_file():
                    run.rg_tracker.submit(dest.out_path)
        if not re_ok:
            if track_no not in ctx.skipped_unverified:
                ctx.skipped_unverified.append(track_no)
            ctx.notes.append(
                f'Existing track {track_no} was not re-verified before companion encode'
            )
        note = f'Encoding missing companion for track {track_no} from existing primary'
        ctx.notes.append(note)
        if log_entry is not None:
            log_entry.extract_mode = 'existing file (companion encode)'
            log_entry.notes.append(note)
        if self._tracks_verification_failed(ctx, track_no) and self._tracks_should_stop_on_failure(
            job
        ):
            self._unlink_quiet(wav)
            self._tracks_stop_after_failure(
                ctx,
                run,
                track_no=track_no,
                idx=idx,
                log_entry=log_entry,
                reason=f'Track {track_no} failed Secure verification',
                already_verified=True,
            )
            return True
        if ctx.ar_verifier is None:
            report(
                track_no,
                RipState.DONE,
                index=idx,
                sub=0.85,
                message=_('Track {n} already present').format(n=track_no),
                verify_result=local_verify_ok(
                    track_no, message=_('Track {n} already present').format(n=track_no)
                ),
            )
        extracted = _TrackExtract(
            mode=job_extract_mode(job),
            test_crc='',
            copy_crc='',
            peak=None,
            elapsed=0.0,
            stats=ParanoiaStats(),
            matched=True,
            copy_wav=wav,
            test_wav=wav,
            dual_pass=False,
        )
        self._tracks_queue_encode(
            ctx,
            run,
            track_no=track_no,
            idx=idx,
            extracted=extracted,
            log_entry=log_entry,
        )
        return True

    def _tracks_should_stop_on_failure(self, job: RipJob) -> bool:
        """Secure only: stop the disc after a failed track when the preference is on."""
        return (
            bool(getattr(job, 'stop_on_failed_track', False)) and job_extract_mode(job) == 'secure'
        )

    def _tracks_verification_failed(self, ctx: RipRunContext, track_no: int) -> bool:
        """True when the latest AccurateRip result for *track_no* is a hard failure.

        A pressing mismatch is a soft warning. Stop Disc on Failed Track only
        treats AccurateRip errors, extraction failures, and Test & Copy CRC
        mismatches as hard failures.
        """
        from ready2rip.accuraterip import AccurateRipConfidence

        # An unreachable database is a disc-wide lookup problem, not a bad track.
        if ctx.ar_verifier is not None and getattr(ctx.ar_verifier, 'fetch_error', None):
            return False
        for result in reversed(ctx.ar_results):
            if int(result.track_number) == int(track_no):
                return result.confidence == AccurateRipConfidence.ERROR
        return False

    def _tracks_stop_after_failure(
        self,
        ctx: RipRunContext,
        run: _TrackPhaseRun,
        *,
        track_no: int,
        idx: float,
        log_entry,
        reason: str,
        already_verified: bool = False,
    ) -> bool:
        """Record an early Secure stop and skip the remaining tracks."""
        report = run.status
        assert report is not None
        ctx.early_stop_track = int(track_no)
        if int(track_no) not in ctx.failed_tracks:
            ctx.failed_tracks.append(int(track_no))
        if log_entry is not None:
            log_entry.status = 'FAILED'
        self._tracks_finish_pending(ctx, run)
        note = f'Stopped after track {track_no} failed Secure extraction or verification: {reason}'
        if note not in ctx.notes:
            ctx.notes.append(note)
        if ctx.rip_log is not None and note not in ctx.rip_log.notes:
            ctx.rip_log.notes.append(note)
        if log_entry is not None:
            log_entry.status = 'FAILED'
            if reason and reason not in log_entry.notes:
                log_entry.notes.append(reason)
        if not already_verified:
            report(
                track_no,
                RipState.DONE,
                index=idx,
                sub=1.0,
                message=reason,
                verify_result=local_verify_fail(track_no, reason),
            )
        log.warning('%s', note)
        return False

    @staticmethod
    def _is_crc_mismatch(extracted: _TrackExtract) -> bool:
        """True when both passes produced CRCs and those CRCs differ."""
        return bool(
            extracted.test_crc and extracted.copy_crc and extracted.test_crc != extracted.copy_crc
        )

    def _tracks_reject_mismatch(
        self,
        ctx: RipRunContext,
        run: _TrackPhaseRun,
        *,
        track_no: int,
        idx: float,
        extracted: _TrackExtract,
    ) -> None:
        report = run.status
        assert report is not None
        is_crc_mismatch = self._is_crc_mismatch(extracted)
        if is_crc_mismatch and track_no not in ctx.test_copy_mismatches:
            ctx.test_copy_mismatches.append(track_no)
        # Keep the previous track's overlapped encode; this track is not encoded.
        self._tracks_finish_pending(ctx, run)
        if is_crc_mismatch:
            fail_msg = extracted.error or (
                # Translators: {n} is the track number.
                _(
                    'Test & copy CRC mismatch on track {n} '
                    '(secure retries exhausted; retry the failed track in Recovery or Burst)'
                ).format(n=track_no)
            )
            from ready2rip.verify_mark import attach_crc_verified

            fail_verify = attach_crc_verified(local_verify_fail(track_no, fail_msg), False)
        else:
            fail_msg = extracted.error or _('Track {n} extraction failed').format(n=track_no)
            fail_verify = local_verify_fail(track_no, fail_msg)
        report(
            track_no,
            RipState.DONE,
            index=idx,
            sub=1.0,
            message=fail_msg,
            verify_result=fail_verify,
        )
        if int(track_no) not in ctx.failed_tracks:
            ctx.failed_tracks.append(int(track_no))
        self._unlink_quiet(extracted.test_wav, extracted.copy_wav)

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
            track_start_sector=TrackPass._track_start_sector(job, track_no),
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

        cached = extracted.ar_result
        if cached is not None and ctx.ar_verifier is not None:
            self._reuse_fast_pass_accuraterip(
                track_no=track_no,
                ar_result=cached,
                ar_results=ctx.ar_results,
                log_entry=log_entry,
                idx=idx,
                report=report,
            )
        else:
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
        if log_entry is not None and log_entry.sector_repaired and crc_now is not True:
            # Repair accepted the track; do not label unequal CRCs as a match or a hard fail.
            crc_now = None
        attach_crc_verified(done_verify, crc_now)
        report(
            track_no,
            RipState.DONE,
            index=idx,
            sub=1.0,
            message=_('Ripped track {n}').format(n=track_no),
            verify_result=done_verify,
        )
        if ctx.ar_verifier is not None:
            self._note_fast_pass_accuraterip(ctx, done_verify)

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
        existing = self._probe_destinations_for_track(job, track_no)
        self._tracks_note_kept_companions(ctx, track_no)
        if existing:
            primary = next((d for d in existing if d.primary), existing[0])
            extras: list[Path] = []
            for dest in existing:
                if not dest.out_path.is_file():
                    continue
                if dest.out_path not in ctx.outputs:
                    ctx.outputs.append(dest.out_path)
                if run.rg_tracker is not None:
                    run.rg_tracker.submit(dest.out_path)
                if not dest.primary:
                    extras.append(dest.out_path)
            if primary.out_path.is_file():
                if primary.primary:
                    ctx.track_output_pairs.append((track_no, primary.out_path))
                    run.album_dir = primary.meta_dir
                    ctx.album_dir = run.album_dir
                if log_entry is not None:
                    log_entry.output_path = primary.out_path
                    log_entry.filename = primary.out_path.name
                    log_entry.extra_outputs = extras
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
            return ctx.early_stop_track is None and not self._cancelled
        if self._tracks_encode_missing_companions(
            ctx, run, track_no=track_no, idx=idx, log_entry=log_entry
        ):
            return ctx.early_stop_track is None and not self._cancelled

        try:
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
                fast_first_pass=bool(ctx.fast_first_pass_active),
            )
        except Exception as exc:
            if self._cancelled:
                self._tracks_finish_pending(ctx, run, abandon=True)
                return False
            if self._tracks_should_stop_on_failure(job):
                return self._tracks_stop_after_failure(
                    ctx,
                    run,
                    track_no=track_no,
                    idx=idx,
                    log_entry=log_entry,
                    reason=str(exc),
                )
            if int(track_no) not in ctx.failed_tracks:
                ctx.failed_tracks.append(int(track_no))
            if log_entry is not None:
                log_entry.status = 'FAILED'
                if str(exc) and str(exc) not in log_entry.notes:
                    log_entry.notes.append(str(exc))
            self._unlink_quiet(test_wav, copy_wav)
            self._tracks_finish_pending(ctx, run)
            report(
                track_no,
                RipState.DONE,
                index=idx,
                sub=1.0,
                message=str(exc),
                verify_result=local_verify_fail(track_no, str(exc)),
            )
            return True
        if self._cancelled:
            self._tracks_finish_pending(ctx, run, abandon=True)
            return False
        if extracted.truncated and int(track_no) not in ctx.truncated_tracks:
            ctx.truncated_tracks.append(int(track_no))
        recovered_burst = extracted.mode == 'burst' and not job.burst_mode
        if (
            extracted.stats.had_errors
            or recovered_burst
            or (extracted.dual_pass and not extracted.matched)
        ):
            ctx.track_errors[int(track_no)] = int(extracted.stats.hard_errors) + int(
                extracted.stats.repair
            )
        if job.test_and_copy and not job.burst_mode and not extracted.matched:
            self._apply_extract_to_log(
                log_entry,
                extracted=extracted,
                sectors=sectors,
                expected_bytes=expected,
                test_and_copy=job.test_and_copy,
                intentional_burst=bool(job.burst_mode),
                rip_log=ctx.rip_log,
                track_start_sector=TrackPass._track_start_sector(job, track_no),
            )
            if self._tracks_should_stop_on_failure(job):
                is_crc_mismatch = self._is_crc_mismatch(extracted)
                if is_crc_mismatch and track_no not in ctx.test_copy_mismatches:
                    ctx.test_copy_mismatches.append(track_no)
                fallback = (
                    f'Test & copy mismatch on track {track_no}'
                    if is_crc_mismatch
                    else f'Track {track_no} extraction failed'
                )
                return self._tracks_stop_after_failure(
                    ctx,
                    run,
                    track_no=track_no,
                    idx=idx,
                    log_entry=log_entry,
                    reason=extracted.error or fallback,
                )
            self._tracks_reject_mismatch(ctx, run, track_no=track_no, idx=idx, extracted=extracted)
            return True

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
        if self._tracks_verification_failed(ctx, track_no) and self._tracks_should_stop_on_failure(
            job
        ):
            return self._tracks_stop_after_failure(
                ctx,
                run,
                track_no=track_no,
                idx=idx,
                log_entry=log_entry,
                reason=f'Track {track_no} failed Secure verification',
                already_verified=True,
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
        try:
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix='r2r-enc') as pool:
                run.pool = pool
                try:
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
                except BaseException:
                    # Settle an encode that was still running when the phase aborted.
                    if run.pending is not None:
                        self._tracks_finish_pending(ctx, run, abandon=True)
                    if not self._cancelled and ctx.rip_log is not None:
                        written = {int(number) for number, _path in ctx.track_output_pairs}
                        requested = {int(n) for n in ctx.tracks}
                        for entry in ctx.rip_log.tracks:
                            number = int(getattr(entry, 'number', 0) or 0)
                            if (
                                number in requested
                                and number not in written
                                and entry.status in {'OK', 'finished with errors'}
                            ):
                                entry.status = 'aborted'
                                entry.notes.append('Track output was not written')
                    raise
        finally:
            self._tracks_drop_unwritten_matches(ctx)

        return run.album_dir

    @staticmethod
    def _tracks_drop_unwritten_matches(ctx: RipRunContext) -> None:
        """Forget verify results for tracks whose output was never written."""
        from ready2rip.accuraterip import AccurateRipConfidence
        from ready2rip.rip.outcome import drop_unwritten_matches

        written = {int(number) for number, _path in ctx.track_output_pairs}
        unwritten = {int(n) for n in ctx.tracks if int(n) > 0 and int(n) not in written}
        unwritten |= {int(n) for n in ctx.failed_tracks if int(n) > 0}
        if not unwritten:
            return
        ctx.ar_results[:] = drop_unwritten_matches(ctx.ar_results, unwritten)
        if ctx.rip_log is None:
            return
        for entry in ctx.rip_log.tracks:
            row = getattr(entry, 'accuraterip', None)
            if (
                int(getattr(entry, 'number', 0) or 0) in unwritten
                and row is not None
                and getattr(row, 'confidence', None) != AccurateRipConfidence.ERROR
            ):
                entry.accuraterip = None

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
        fast_first_pass: bool = False,
    ) -> _TrackExtract:
        """Secure test&copy. Both passes use paranoia only; CRC retry, then sector repair.

        When *job.burst_mode* is on, skips secure passes and uses a single -Z extract.
        Recovery uses a single paranoia pass without abort-on-skip or Test & Copy.
        When *fast_first_pass* is set, a fast first pass is kept only after AccurateRip
        matches; otherwise that WAV is discarded and test & copy starts from scratch.
        """
        if job_extract_mode(job) == 'recovery':
            notes.append(f'Track {track_no}: Recovery')
            return self._extract_track_recovery(
                job=job,
                track_no=track_no,
                copy_wav=copy_wav,
                expected=expected,
                sectors=sectors,
                idx=idx,
                report=report,
            )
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
        if fast_first_pass and ar_verifier is not None and job.test_and_copy:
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
        t0 = time.monotonic()
        repair_length = int(sectors or 0)
        toc = None
        if job.disc_info is not None:
            toc = next((t for t in job.disc_info.tracks if t.number == track_no), None)
        if toc is not None and int(toc.length_sectors) > 0:
            repair_length = int(toc.length_sectors)

        def _extract_test(dest: Path, attempt: int, read_speed: int | None) -> str:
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
                force_mode='secure',
                sample_offset=job.sample_offset,
                on_extract_progress=_test_progress,
                expected_sectors=sectors,
                read_speed=read_speed,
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

        def _extract_copy(dest: Path, _attempt: int, read_speed: int | None) -> str:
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
                force_mode='secure',
                sample_offset=job.sample_offset,
                on_extract_progress=_copy_progress,
                expected_sectors=sectors,
                read_speed=read_speed,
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

        def _read_span(start: int, end: int, dest: Path, speed: int | None) -> ParanoiaStats:
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.82,
                message=_('Re-reading damaged sectors on track {n}…').format(n=track_no),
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
            avoid0, avoid1 = _track_avoid_span(job.disc_info, track_no)
            flush_drive_cache(
                job.device,
                job.disc_info,
                avoid_start=avoid0,
                avoid_end=avoid1,
            )

        session = run_secure_test_copy_session(
            test_wav=test_wav,
            copy_wav=copy_wav,
            max_retries=max(0, int(job.test_copy_max_retries)),
            label=f'track {track_no}',
            speed_label=f'Track {track_no}',
            extract_test=_extract_test,
            extract_copy=_extract_copy,
            flush=_flush,
            defeat_cache=bool(defeat_cache),
            repair_length=repair_length,
            repair_start_sector=TrackPass._track_wav_start_sector(job, track_no),
            repair_sample_offset=int(job.sample_offset),
            repair_read_span=_read_span,
            repair_flush=_flush_range,
            is_cancelled=lambda: self._cancelled,
            unlink=self._unlink_quiet,
            test_crc_tick=_test_crc_tick,
            copy_crc_tick=_copy_crc_tick,
            on_mismatch=_on_mismatch,
        )
        elapsed = time.monotonic() - t0
        attempt_log = list(session.attempt_log)
        if fast_fallback:
            attempt_log.insert(
                0,
                'fast first pass not confirmed; Secure test & copy re-extraction',
            )
        return _TrackExtract(
            mode=session.mode,
            test_crc=session.test_crc,
            copy_crc=session.copy_crc,
            peak=session.peak,
            elapsed=elapsed,
            stats=track_stats,
            matched=session.matched,
            sector_repaired=bool(session.sector_repaired),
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
            message=_('Reading track {n}…').format(n=track_no),
        )

        def _fast_progress(local: float) -> None:
            local_c = max(0.0, min(1.0, local))
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.70 * local_c,
                message=_('Reading track {n}…').format(n=track_no),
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
        if (
            confirmed is None
            or confirmed.confidence != AccurateRipConfidence.MATCH
            or bool(confirmed.local)
        ):
            # Never reuse this WAV as pass 1 of test & copy.
            self._unlink_quiet(fast_wav, copy_wav, test_wav)
            return None

        try:
            fast_wav.replace(copy_wav)
        except OSError:
            self._unlink_quiet(fast_wav, copy_wav, test_wav)
            return None
        elapsed = time.monotonic() - t0
        copy_crc, peak = analyze_wav_for_log(copy_wav)
        if not copy_crc:
            copy_crc = wav_pcm_crc(copy_wav)
        return _TrackExtract(
            mode='fast-first-pass',
            test_crc='',
            copy_crc=copy_crc,
            peak=peak,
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
            ar_result=confirmed,
        )

    def _extract_track_recovery(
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
        """Single Recovery pass: paranoia on, no abort-on-skip, no Test & Copy."""
        report(
            track_no,
            RipState.RIPPING,
            index=idx,
            sub=0.0,
            message=_('Recovery reading track {n}…').format(n=track_no),
        )

        def _progress(local: float) -> None:
            local_c = max(0.0, min(1.0, local))
            report(
                track_no,
                RipState.RIPPING,
                index=idx,
                sub=0.80 * local_c,
                message=_('Recovery reading track {n}…').format(n=track_no),
            )

        t0 = time.monotonic()
        mode, stats = self._rip_track(
            job.device,
            track_no,
            copy_wav,
            job=job,
            expected_bytes=expected,
            min_ratio=RECOVERY_MIN_WAV_RATIO,
            force_mode='recovery',
            sample_offset=job.sample_offset,
            on_extract_progress=_progress,
            expected_sectors=sectors,
        )
        elapsed = time.monotonic() - t0
        copy_crc = wav_pcm_crc(copy_wav)
        return _TrackExtract(
            mode=mode,
            test_crc='',
            copy_crc=copy_crc,
            peak=None,
            elapsed=elapsed,
            stats=stats,
            matched=True,
            copy_wav=copy_wav,
            test_wav=copy_wav,
            dual_pass=False,
            expected_wav_bytes=int(expected or 0),
            truncated=self._recovery_wav_truncated(copy_wav, expected),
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
        """Single burst (-Z) extract used for intentional Burst mode."""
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
    def _recovery_wav_truncated(copy_wav: Path, expected: int | None) -> bool:
        """True when Recovery kept a WAV that is shorter than the TOC length."""
        if not expected or int(expected) <= 0 or not copy_wav.is_file():
            return False
        try:
            size = int(copy_wav.stat().st_size)
        except OSError:
            return False
        minimum = wav_size_minimum(int(expected), RECOVERY_MIN_WAV_RATIO)
        return minimum <= size < int(expected)

    @staticmethod
    def _accuraterip_matched(result: AccurateRipResult | None) -> bool:
        return (
            result is not None
            and result.confidence == AccurateRipConfidence.MATCH
            and not bool(result.local)
        )

    def _note_fast_pass_accuraterip(
        self,
        ctx: RipRunContext,
        result: AccurateRipResult | None,
    ) -> None:
        """Reset or advance the Fast First Pass miss streak for this disc."""
        if not ctx.fast_first_pass_active or result is None or bool(result.local):
            return
        if self._accuraterip_matched(result):
            ctx.fast_pass_misses = 0
            return
        ctx.fast_pass_misses += 1
        if ctx.fast_pass_misses < 3:
            return
        ctx.fast_first_pass_active = False
        note = 'Fast first pass disabled after 3 consecutive AccurateRip misses'
        if note not in ctx.notes:
            ctx.notes.append(note)
        if ctx.rip_log is not None:
            ctx.rip_log.fast_first_pass_disabled = True
            if note not in ctx.rip_log.notes:
                ctx.rip_log.notes.append(note)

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
        if extracted.mode == 'recovery':
            return 'Recovery'
        if not test_and_copy or not extracted.dual_pass:
            if extracted.mode == 'burst':
                return 'Burst (no error recovery)'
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
    def _track_wav_start_sector(job, track_no: int) -> int:
        """Disc sector that the extracted track WAV begins at."""
        from ready2rip.disc.overread import OverreadCapability, per_track_overread_read_span

        disc = getattr(job, 'disc_info', None)
        tracks = list(getattr(disc, 'tracks', None) or [])
        toc = next((t for t in tracks if int(t.number) == int(track_no)), None)
        if toc is not None:
            edge = per_track_overread_read_span(
                track_no=track_no,
                track_start=int(toc.start_sector),
                track_length=int(toc.length_sectors),
                first_track_no=int(tracks[0].number),
                last_track_no=int(tracks[-1].number),
                sample_offset=int(getattr(job, 'sample_offset', 0) or 0),
                overread=getattr(job, 'overread', None) or OverreadCapability(),
            )
            if edge is not None:
                return int(edge[0])
        return TrackPass._track_start_sector(job, track_no)

    @staticmethod
    def _track_start_sector(job, track_no: int) -> int:
        disc = getattr(job, 'disc_info', None) if job is not None else None
        if disc is None:
            return 0
        for track in getattr(disc, 'tracks', None) or []:
            if int(getattr(track, 'number', 0) or 0) == int(track_no):
                return max(0, int(getattr(track, 'start_sector', 0) or 0))
        return 0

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
        track_start_sector: int = 0,
    ) -> None:
        if log_entry is None:
            return
        log_entry.extract_mode = TrackPass._format_extract_mode(
            extracted,
            test_and_copy=test_and_copy,
        )
        log_entry.extract_seconds = extracted.elapsed
        log_entry.extract_speed_x = extraction_speed_x(sectors, extracted.elapsed)
        # Only record a test CRC when a real dual-pass was performed.
        if extracted.dual_pass:
            log_entry.test_crc = extracted.test_crc
            log_entry.copy_crc = extracted.copy_crc
            crcs_equal = (
                bool(extracted.test_crc)
                and bool(extracted.copy_crc)
                and (extracted.test_crc.lower() == extracted.copy_crc.lower())
            )
            # Sector repair can accept a copy whose CRC still differs from the test CRC.
            log_entry.crc_verified = bool(extracted.matched) and crcs_equal
            if not extracted.matched and not TrackPass._is_crc_mismatch(extracted):
                log_entry.crc_verified = None
            log_entry.sector_repaired = bool(extracted.sector_repaired)
        else:
            log_entry.test_crc = ''
            log_entry.copy_crc = extracted.copy_crc
            log_entry.crc_verified = None
            log_entry.sector_repaired = False
        log_entry.peak_percent = extracted.peak
        log_entry.quality_percent = extracted.stats.quality_percent(sectors)
        log_entry.error_correction_lines = extracted.stats.summary_lines(
            length_sectors=sectors,
            track_start_sector=track_start_sector,
        )
        log_entry.hard_errors = int(extracted.stats.hard_errors)
        log_entry.repair = int(extracted.stats.repair)
        recovered_burst = extracted.mode == 'burst' and not intentional_burst
        log_entry.had_errors = bool(
            extracted.stats.had_errors
            or recovered_burst
            or (extracted.dual_pass and not extracted.matched)
        )
        if (
            extracted.dual_pass
            and not extracted.matched
            and not TrackPass._is_crc_mismatch(extracted)
        ):
            log_entry.status = 'FAILED'
            reason = extracted.error or 'Extraction failed'
            if reason not in log_entry.notes:
                log_entry.notes.append(reason)
        elif extracted.stats.had_errors or recovered_burst:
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
        if extracted.dual_pass and extracted.matched and extracted.sector_repaired:
            log_entry.notes.append(
                f'Test CRC {extracted.test_crc.upper()} / '
                f'Repaired Copy CRC {extracted.copy_crc.upper()} — verified by sector repair'
            )
        elif extracted.dual_pass and extracted.matched:
            log_entry.notes.append(f'Test and copy CRCs match ({extracted.copy_crc.upper()})')
        elif extracted.mode == 'burst' and extracted.dual_pass:
            log_entry.notes.append(
                'Secure test & copy mismatched; this track recovered in burst (-Z)'
            )
        elif extracted.mode == 'recovery':
            log_entry.notes.append('Recovery; single-pass paranoia, no Test & Copy')
            if extracted.truncated:
                log_entry.truncated = True
                got = log_entry.wav_bytes
                want = log_entry.expected_wav_bytes
                if got > 0 and want > 0:
                    log_entry.notes.append(
                        f'Recovery WAV is shorter than the TOC length ({got} of {want} bytes)'
                    )
                else:
                    log_entry.notes.append('Recovery WAV is shorter than the TOC length')
        elif extracted.mode == 'burst' and intentional_burst:
            log_entry.notes.append('Burst (no error recovery); paranoia disabled')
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
