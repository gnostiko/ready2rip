# SPDX-License-Identifier: GPL-3.0-or-later
"""Archival outcome tiers, fail reasons, and shared rip finish helpers."""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult
from ready2rip.i18n import _

if TYPE_CHECKING:
    from ready2rip.rip.engine_types import RipJob, RipResult
    from ready2rip.rip.riplog import RipLog

log = logging.getLogger(__name__)

STATUS_ACCURATERIP = 'accuraterip'
STATUS_SECURE = 'secure'
STATUS_RECOVERED = 'recovered'
STATUS_BURST = 'burst'
STATUS_FAILED = 'failed'
STATUS_UNVERIFIED = 'unverified'


@dataclass(frozen=True)
class TrackRipStatus:
    """Per-track badge after a rip finishes."""

    number: int
    category: str
    label: str
    error_count: int = 0
    had_errors: bool = False
    truncated: bool = False


@dataclass(frozen=True)
class OutcomeTiers:
    """Three distinct “OK” signals for a finished rip."""

    secure_ok: bool
    db_verified: bool
    archival_ok: bool
    summary: str = ''


def _tracks_csv(nums: list[int]) -> str:
    return ', '.join(str(n) for n in nums)


def _ar_mismatch_tracks(ar_results: list[AccurateRipResult]) -> list[int]:
    return [r.track_number for r in ar_results if r.confidence == AccurateRipConfidence.MISMATCH]


def _ar_error_tracks(ar_results: list[AccurateRipResult]) -> list[int]:
    return [r.track_number for r in ar_results if r.confidence == AccurateRipConfidence.ERROR]


def archival_db_warnings(
    job: RipJob,
    *,
    ar_results: list[AccurateRipResult],
) -> list[str]:
    """Pressing/DB mismatch notes (soft: they never fail the rip)."""
    warnings: list[str] = []
    if job.verify_accuraterip and ar_results:
        bad = _ar_mismatch_tracks(ar_results)
        if bad:
            warnings.append(f'AccurateRip mismatch on track(s) {_tracks_csv(bad)}')
    return warnings


def archival_fail_reasons(
    job: RipJob,
    *,
    ar_results: list[AccurateRipResult],
    burst_tracks: list[int],
    skipped_unverified: list[int] | None = None,
    ar_lookup_error: str | None = None,
    early_stop_track: int | None = None,
    failed_tracks: list[int] | None = None,
) -> list[str]:
    """Reasons a finished rip is not archival-grade.

    Hard-fail on insecure extract / verify infrastructure errors only.
    AccurateRip *mismatches* and discs missing from the database are soft:
    they are noted in the log and summary but never fail the rip.
    A fast first pass that AccurateRip confirmed is not a burst extraction.
    A missing AccurateRip entry after Secure re-reading is not an extract error.
    """
    reasons: list[str] = []
    # Intentional Burst mode already opted out of secure extract — do not
    # fail solely because every track used -Z. Fallback burst still fails.
    if burst_tracks and not job.burst_mode:
        reasons.append(f'Insecure burst (-Z) extraction on track(s) {_tracks_csv(burst_tracks)}')
    if skipped_unverified:
        reasons.append(
            f'Skipped existing track(s) {_tracks_csv(list(skipped_unverified))} '
            'without re-verification'
        )
    expect_verify = bool(job.track_numbers) or bool(job.copy_image)
    if job.verify_accuraterip:
        if ar_lookup_error and not ar_results:
            reasons.append(f'AccurateRip lookup failed: {ar_lookup_error}')
        if ar_results:
            errors = _ar_error_tracks(ar_results)
            if errors:
                reasons.append(f'AccurateRip error on track(s) {_tracks_csv(errors)}')
        elif expect_verify:
            reasons.append('AccurateRip: verification produced no results')
    if early_stop_track:
        reasons.append(
            f'Stopped after track {int(early_stop_track)} failed Secure extraction or verification'
        )
    failed = [int(n) for n in (failed_tracks or []) if int(n) > 0]
    if failed and not early_stop_track:
        mode = (getattr(job, 'rip_mode', '') or 'archival').strip().lower()
        if mode == 'recovery':
            label = 'Recovery extraction'
        elif mode == 'burst' or job.burst_mode:
            label = 'Burst extraction'
        else:
            label = 'Secure extraction'
        reasons.append(f'{label} failed on track(s) {_tracks_csv(failed)}')
    return reasons


def summarize_ar(results: list[AccurateRipResult]) -> str:
    if not results:
        return ''
    matches = sum(1 for r in results if r.confidence == AccurateRipConfidence.MATCH)
    mismatches = sum(1 for r in results if r.confidence == AccurateRipConfidence.MISMATCH)
    missing = sum(1 for r in results if r.confidence == AccurateRipConfidence.NOT_IN_DB)
    errors = sum(1 for r in results if r.confidence == AccurateRipConfidence.ERROR)
    parts = [f'AR {matches}/{len(results)} match']
    if mismatches:
        parts.append(f'{mismatches} mismatch')
    if missing:
        parts.append(f'{missing} not in DB')
    if errors:
        parts.append(f'{errors} error')
    return ', '.join(parts)


def compute_tiers(
    job: RipJob,
    *,
    ar_results: list[AccurateRipResult],
    burst_tracks: list[int],
    fail_reasons: list[str],
) -> OutcomeTiers:
    """Derive secure / DB / archival tiers and a short summary label."""
    from ready2rip.settings_defs import normalize_rip_mode

    rip_mode = normalize_rip_mode(job.rip_mode)
    # Secure OK for archival without burst recovery. A track kept after a
    # fast first pass AccurateRip match is fully verified and stays Secure OK.
    secure_ok = rip_mode == 'archival' and not bool(burst_tracks) and not bool(job.burst_mode)
    db_verified = _db_verified(job, ar_results=ar_results)
    archival_ok = not fail_reasons
    summary = _tier_summary(
        job,
        secure_ok=secure_ok,
        db_verified=db_verified,
        archival_ok=archival_ok,
        ar_results=ar_results,
        burst_tracks=burst_tracks,
    )
    return OutcomeTiers(
        secure_ok=secure_ok,
        db_verified=db_verified,
        archival_ok=archival_ok,
        summary=summary,
    )


def _db_verified(
    job: RipJob,
    *,
    ar_results: list[AccurateRipResult],
) -> bool:
    """True when every enabled DB check returned MATCH for all checked tracks."""
    checked = False
    if job.verify_accuraterip and ar_results:
        checked = True
        if any(r.confidence != AccurateRipConfidence.MATCH for r in ar_results):
            return False
    return checked


def _all_not_in_db(
    *,
    ar_results: list[AccurateRipResult],
    verify_ar: bool,
) -> bool:
    """True when every checked result is NOT_IN_DB (no match / mismatch / error)."""
    has_any = False
    if verify_ar and ar_results:
        has_any = True
        if any(r.confidence != AccurateRipConfidence.NOT_IN_DB for r in ar_results):
            return False
    return has_any


def _tier_summary(
    job: RipJob,
    *,
    secure_ok: bool,
    db_verified: bool,
    archival_ok: bool,
    ar_results: list[AccurateRipResult],
    burst_tracks: list[int],
) -> str:
    from ready2rip.settings_defs import normalize_rip_mode

    rip_mode = normalize_rip_mode(job.rip_mode)
    if not archival_ok:
        # Mode-neutral Pass fail (Outcome uses Pass OK/FAIL for every rip mode).
        return 'Pass fail'
    parts: list[str] = []
    if secure_ok:
        parts.append('Secure OK')
    elif job.burst_mode or rip_mode == 'burst':
        parts.append('Burst (no error recovery)')
    elif rip_mode == 'recovery':
        parts.append('Recovery')
    elif burst_tracks:
        parts.append('Insecure burst')
    if db_verified:
        parts.append('DB verified')
    elif _all_not_in_db(
        ar_results=ar_results,
        verify_ar=bool(job.verify_accuraterip),
    ):
        parts.append('not in AccurateRip')
    else:
        ar = summarize_ar(ar_results) if job.verify_accuraterip else ''
        if ar:
            parts.append(ar)
    return ' · '.join(parts) if parts else 'Done'


def format_done_message(
    *,
    job: RipJob,
    outputs: list[Path],
    tiers: OutcomeTiers,
    ar_results: list[AccurateRipResult],
    burst_tracks: list[int],
    htoa_ripped: bool = False,
    data_count: int = 0,
    test_copy_mismatches: list[int] | None = None,
    copy_image: bool = False,
    image_label: str = '',
    report_test_copy: bool = True,
) -> str:
    """Banner/progress Done string shared by per-track and Copy Image paths."""
    if copy_image:
        label = image_label or _('image')
        if tiers.archival_ok:
            # Translators: {label} is the disc-image file name.
            done_msg = _('Copy Image complete → {label}').format(label=label)
        else:
            done_msg = _('Copy Image failed Secure checks → {label}').format(label=label)
    elif tiers.archival_ok:
        done_msg = _('Done — {n} file(s)').format(n=len(outputs))
    else:
        done_msg = _('Rip failed Secure checks — {n} file(s) kept').format(n=len(outputs))
    if htoa_ripped:
        done_msg = _('{message} (incl. HTOA)').format(message=done_msg)
    if data_count:
        done_msg = _('{message} · {n} data').format(message=done_msg, n=data_count)
    ar_summary = summarize_ar(ar_results)
    if ar_summary:
        done_msg = _('{message} · {summary}').format(message=done_msg, summary=ar_summary)
    if burst_tracks:
        if copy_image and burst_tracks == [0]:
            done_msg = _('{message} · burst (-Z) on disc image').format(message=done_msg)
        else:
            tracks_txt = ', '.join(str(n) for n in burst_tracks)
            # Translators: {tracks} is a comma-separated list of track numbers.
            done_msg = _('{message} · burst (-Z) on track(s) {tracks}').format(
                message=done_msg, tracks=tracks_txt
            )
    mismatches = test_copy_mismatches or []
    if report_test_copy and job.test_and_copy and not job.burst_mode:
        if mismatches:
            tracks_txt = ', '.join(str(n) for n in mismatches)
            done_msg = _(
                '{message} · test & copy mismatch on track(s) {tracks} (burst recovery)'
            ).format(message=done_msg, tracks=tracks_txt)
        else:
            done_msg = _('{message} · test & copy OK').format(message=done_msg)
    # Prefix Secure OK when local CRC passed but DB did not confirm.
    if tiers.archival_ok and tiers.secure_ok and not tiers.db_verified and ar_results:
        if _('Secure OK') not in done_msg:
            done_msg = _('Secure OK · {message}').format(message=done_msg)
    return done_msg


def track_status_label(category: str, *, error_count: int = 0) -> str:
    """User-facing badge text for a finished track."""
    if category == STATUS_ACCURATERIP:
        return _('AccurateRip Verified')
    if category == STATUS_SECURE:
        return _('Secure')
    if category == STATUS_RECOVERED:
        if error_count > 0:
            # Translators: {n} is how many read errors Recovery recorded.
            return _('Recovered ({n} errors)').format(n=int(error_count))
        return _('Recovered')
    if category == STATUS_BURST:
        return _('Burst')
    if category == STATUS_UNVERIFIED:
        return _('Not verified')
    return _('Failed')


def _is_data_entry(entry) -> bool:
    return str(getattr(entry, 'extract_mode', '') or '').startswith('raw ')


def _entry_failed(entry) -> bool:
    status = str(getattr(entry, 'status', '') or '').strip().lower()
    return status in {'failed', 'aborted'} or status.startswith('fail')


def drop_unwritten_matches(
    ar_results: list[AccurateRipResult],
    unwritten: set[int],
) -> list[AccurateRipResult]:
    """Remove AccurateRip matches for tracks that produced no usable output.

    Error results stay so the reason a track failed remains visible.
    """
    if not unwritten:
        return ar_results
    return [
        row
        for row in ar_results
        if int(getattr(row, 'track_number', 0) or 0) not in unwritten
        or getattr(row, 'confidence', None) == AccurateRipConfidence.ERROR
    ]


def classify_track_statuses(
    *,
    rip_mode: str,
    ar_results: list[AccurateRipResult],
    rip_log: RipLog | None,
    failed_tracks: list[int] | None = None,
    requested_tracks: list[int] | None = None,
    burst_tracks: list[int] | None = None,
    cancelled: bool = False,
    success: bool = True,
    completed_tracks: list[int] | None = None,
    truncated_tracks: list[int] | None = None,
    track_errors: dict[int, int] | None = None,
    skipped_unverified: list[int] | None = None,
) -> list[TrackRipStatus]:
    """Classify each finished (or failed) track for the badge column."""
    mode = (rip_mode or 'archival').strip().lower()
    if mode == 'normal':
        mode = 'archival'
    failed = {int(n) for n in (failed_tracks or []) if int(n) > 0}
    burst = {int(n) for n in (burst_tracks or []) if int(n) > 0}
    completed = {int(n) for n in (completed_tracks or []) if int(n) > 0}
    truncated_known = {int(n) for n in (truncated_tracks or []) if int(n) > 0}
    ar_by: dict[int, AccurateRipResult] = {}
    for row in ar_results or []:
        if getattr(row, 'local', False):
            continue
        try:
            number = int(row.track_number)
        except (TypeError, ValueError):
            continue
        if number > 0:
            ar_by[number] = row

    entries = {}
    if rip_log is not None:
        for entry in rip_log.tracks:
            number = int(getattr(entry, 'number', 0) or 0)
            if number > 0 and not _is_data_entry(entry):
                entries[number] = entry

    errors_known = track_errors or {}
    unverified = {int(n) for n in (skipped_unverified or []) if int(n) > 0}
    numbers = set(entries) | set(ar_by) | failed | completed | unverified
    for number in requested_tracks or []:
        if int(number) > 0:
            numbers.add(int(number))

    statuses: list[TrackRipStatus] = []
    for number in sorted(numbers):
        entry = entries.get(number)
        hard = int(getattr(entry, 'hard_errors', 0) or 0) if entry is not None else 0
        repair = int(getattr(entry, 'repair', 0) or 0) if entry is not None else 0
        error_count = hard + repair
        had_errors = bool(getattr(entry, 'had_errors', False)) if entry is not None else False
        if entry is None and number in errors_known:
            error_count = int(errors_known[number])
            had_errors = True
        if had_errors and error_count <= 0:
            error_count = 1
        extract_mode = str(getattr(entry, 'extract_mode', '') or '').lower() if entry else ''
        ar = ar_by.get(number)
        if entry is not None and getattr(entry, 'accuraterip', None) is not None and ar is None:
            ar = entry.accuraterip

        if completed_tracks is not None:
            unfinished = number not in completed
        else:
            unfinished = entry is None and number not in ar_by
        requested = {int(n) for n in (requested_tracks or []) if int(n) > 0}
        failed_track = number in failed or (entry is not None and _entry_failed(entry))
        if unfinished and (
            number in failed or (number in requested and (cancelled or not success))
        ):
            failed_track = True

        if failed_track:
            category = STATUS_FAILED
        elif ar is not None and ar.confidence == AccurateRipConfidence.MATCH:
            category = STATUS_ACCURATERIP
        elif number in unverified:
            category = STATUS_UNVERIFIED
        elif mode == 'burst' or number in burst or 'burst' in extract_mode:
            category = STATUS_BURST
        elif mode == 'recovery' or extract_mode.startswith('recovery'):
            category = STATUS_RECOVERED
        else:
            category = STATUS_SECURE

        label_errors = error_count if category == STATUS_RECOVERED else 0
        statuses.append(
            TrackRipStatus(
                number=number,
                category=category,
                label=track_status_label(category, error_count=label_errors),
                error_count=error_count,
                had_errors=had_errors or error_count > 0,
                truncated=(
                    bool(getattr(entry, 'truncated', False))
                    if entry is not None
                    else number in truncated_known
                ),
            )
        )
    return statuses


def finish_result(
    *,
    success: bool,
    outputs: list[Path],
    album_dir: Path | None,
    ar_results: list[AccurateRipResult],
    notes: list[str],
    burst_tracks: list[int],
    rip_log: RipLog | None,
    error: str | None = None,
    cancelled: bool = False,
    cover_path: Path | None = None,
    htoa_ripped: bool = False,
    test_copy_mismatches: list[int] | None = None,
    log_dir: Path | None = None,
    secure_ok: bool = True,
    db_verified: bool = False,
    archival_ok: bool | None = None,
    outcome_summary: str = '',
    track_count: int = 0,
    rip_mode: str = 'archival',
    copy_image: bool = False,
    requested_tracks: list[int] | None = None,
    failed_tracks: list[int] | None = None,
    skipped_unverified: list[int] | None = None,
    ar_lookup_error: str | None = None,
    completed_tracks: list[int] | None = None,
    truncated_tracks: list[int] | None = None,
    track_errors: dict[int, int] | None = None,
) -> RipResult:
    """Build a RipResult; write the rip log beside the *first* encode only.

    *log_dir* / *album_dir* should be the primary encode album folder. Falls
    back to the first output's parent when needed.
    """
    from ready2rip.rip.engine_types import RipResult

    log_path: Path | None = None
    ok_archival = success if archival_ok is None else archival_ok
    failed = [int(n) for n in (failed_tracks or []) if int(n) > 0]
    if rip_log is not None:
        for entry in rip_log.tracks:
            number = int(getattr(entry, 'number', 0) or 0)
            if number > 0 and _entry_failed(entry) and number not in failed:
                failed.append(number)
    requested = [int(n) for n in (requested_tracks or []) if int(n) > 0]
    statuses = []
    if not copy_image:
        statuses = classify_track_statuses(
            rip_mode=rip_mode,
            ar_results=ar_results,
            rip_log=rip_log,
            failed_tracks=failed,
            requested_tracks=requested,
            burst_tracks=burst_tracks,
            cancelled=cancelled,
            success=success,
            completed_tracks=completed_tracks,
            truncated_tracks=truncated_tracks,
            track_errors=track_errors,
            skipped_unverified=skipped_unverified,
        )
        unwritten = {status.number for status in statuses if status.category == STATUS_FAILED}
        if completed_tracks is not None:
            written = {int(n) for n in completed_tracks}
            unwritten |= {n for n in requested if n not in written}
        if unwritten:
            ar_results = drop_unwritten_matches(ar_results, unwritten)
            db_verified = False
            if rip_log is not None:
                for entry in rip_log.tracks:
                    row = getattr(entry, 'accuraterip', None)
                    if (
                        int(getattr(entry, 'number', 0) or 0) in unwritten
                        and row is not None
                        and getattr(row, 'confidence', None) != AccurateRipConfidence.ERROR
                    ):
                        entry.accuraterip = None
    if rip_log is not None:
        rip_log.notes.extend(n for n in notes if n not in rip_log.notes)
        rip_log.set_outcome(
            secure_ok=secure_ok,
            db_verified=db_verified,
            archival_ok=ok_archival,
            summary=outcome_summary,
        )
        rip_log.finish(error=error, cancelled=cancelled)
        dest = log_dir or album_dir
        if dest is None and outputs:
            dest = outputs[0].parent
        if dest is not None:
            try:
                dest.mkdir(parents=True, exist_ok=True)
                log_path = rip_log.write(dest)
                notes.append(f'Rip log written to {log_path}')
            except OSError as exc:
                log.warning('Could not write rip log: %s', exc)
                notes.append(f'Rip log not written: {exc}')
    return RipResult(
        success=success,
        output_files=outputs,
        album_dir=album_dir,
        error=error,
        cancelled=cancelled,
        accuraterip=ar_results,
        notes=notes,
        burst_tracks=burst_tracks,
        log_path=log_path,
        cover_path=cover_path,
        htoa_ripped=htoa_ripped,
        test_copy_mismatches=test_copy_mismatches or [],
        secure_ok=secure_ok,
        db_verified=db_verified,
        archival_ok=ok_archival,
        outcome_summary=outcome_summary,
        track_count=max(0, int(track_count or 0)),
        rip_mode=(rip_mode or 'archival').strip().lower() or 'archival',
        copy_image=bool(copy_image),
        requested_tracks=requested,
        failed_tracks=sorted(set(failed)),
        track_statuses=statuses,
        skipped_unverified=[int(n) for n in (skipped_unverified or []) if int(n) > 0],
        ar_lookup_error=(ar_lookup_error or None),
    )


def apply_burst_notes(
    job: RipJob,
    *,
    burst_tracks: list[int],
    notes: list[str],
) -> None:
    """Append human-readable burst notes (idempotent-ish via membership)."""
    if not burst_tracks:
        return
    # Copy Image uses track number 0 as a sentinel for the whole disc image.
    if job.copy_image and burst_tracks == [0]:
        subject = 'disc image'
    else:
        subject = f'track(s) {_tracks_csv(burst_tracks)}'
    if job.burst_mode:
        msg = f'Burst (no error recovery) on {subject} (paranoia disabled; not Secure-grade)'
    else:
        msg = f'Insecure burst extraction on {subject} (not Secure-grade; rip marked failed)'
    if msg not in notes:
        notes.append(msg)


def append_archival_notes(
    notes: list[str],
    *,
    fail_reasons: list[str],
    soft_warnings: list[str],
) -> None:
    """Merge fail reasons and soft DB warnings into *notes* (idempotent)."""
    for reason in fail_reasons:
        if reason not in notes:
            notes.append(reason)
    hard = set(fail_reasons)
    for warn in soft_warnings:
        if warn in hard:
            continue
        note = f'{warn} (Secure still OK)'
        if note not in notes and warn not in notes:
            notes.append(note)


def evaluate_archival(
    job: RipJob,
    *,
    ar_results: list[AccurateRipResult],
    burst_tracks: list[int],
    notes: list[str],
    skipped_unverified: list[int] | None = None,
    ar_lookup_error: str | None = None,
    early_stop_track: int | None = None,
    failed_tracks: list[int] | None = None,
) -> tuple[list[str], OutcomeTiers]:
    """Compute fail reasons + tiers and append notes (burst + archival)."""
    failed_set = {int(n) for n in (failed_tracks or []) if int(n) > 0}
    if early_stop_track:
        failed_set.add(int(early_stop_track))
    ar_results = drop_unwritten_matches(ar_results, failed_set)
    fail_reasons = archival_fail_reasons(
        job,
        ar_results=ar_results,
        burst_tracks=burst_tracks,
        skipped_unverified=skipped_unverified,
        ar_lookup_error=ar_lookup_error,
        early_stop_track=early_stop_track,
        failed_tracks=failed_tracks,
    )
    soft = archival_db_warnings(job, ar_results=ar_results)
    apply_burst_notes(job, burst_tracks=burst_tracks, notes=notes)
    append_archival_notes(notes, fail_reasons=fail_reasons, soft_warnings=soft)
    tiers = compute_tiers(
        job,
        ar_results=ar_results,
        burst_tracks=burst_tracks,
        fail_reasons=fail_reasons,
    )
    if failed_set and tiers.db_verified:
        tiers = replace(tiers, db_verified=False)
    return fail_reasons, tiers
