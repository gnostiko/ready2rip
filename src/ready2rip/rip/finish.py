# SPDX-License-Identifier: GPL-3.0-or-later
"""Outcome copy for a finished rip (notifications and the summary dialog)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from ready2rip.accuraterip import AccurateRipConfidence
from ready2rip.i18n import _, ngettext
from ready2rip.rip.engine_types import RipJob, RipResult
from ready2rip.rip.outcome import (
    STATUS_BURST,
    STATUS_FAILED,
    STATUS_RECOVERED,
    TrackRipStatus,
    classify_track_statuses,
    drop_unwritten_matches,
    evaluate_archival,
    track_status_label,
)

_AUDIO_SUFFIXES = {
    '.flac',
    '.wav',
    '.aiff',
    '.aif',
    '.wv',
    '.m4a',
    '.mp3',
    '.ogg',
    '.opus',
    '.ape',
}

_OPEN = '\u201c'
_CLOSE = '\u201d'
# Hidden-track audio is written as ``00 - Title``, never as a numbered CD track.
_HTOA_STEM = re.compile(r'^00(?:$|[\s._-])')


def album_notify_title(album) -> str:
    """Album title for notifications, or a plain fallback."""
    title = (getattr(album, 'title', None) or '').strip()
    return title or _('Audio CD')


def quoted_album(album) -> str:
    return f'{_OPEN}{album_notify_title(album)}{_CLOSE}'


def _is_htoa_output(path: Path) -> bool:
    return bool(_HTOA_STEM.match(path.stem.strip()))


def _accuraterip_track_numbers(result: RipResult) -> set[int]:
    numbers: set[int] = set()
    for row in result.accuraterip or []:
        if getattr(row, 'local', False):
            continue
        try:
            number = int(row.track_number)
        except (TypeError, ValueError):
            continue
        if number > 0:
            numbers.add(number)
    return numbers


def ripped_track_count(result: RipResult) -> int:
    """Primary CD audio tracks written.

    Portable Copy files repeat the same track stems in another format or
    folder, and HTOA files are named ``00``. Neither is a primary CD track.
    ``track_count`` on the result is preferred when the rip recorded it.
    Otherwise a Copy Image rip writes one album file; AccurateRip rows can
    supply the disc track count.
    """
    try:
        counted = int(getattr(result, 'track_count', 0) or 0)
    except (TypeError, ValueError):
        counted = 0
    if counted > 0:
        return counted
    stems: set[str] = set()
    for item in result.output_files or []:
        path = Path(item)
        if path.suffix.lower() not in _AUDIO_SUFFIXES:
            continue
        if _is_htoa_output(path):
            continue
        stems.add(path.stem)
    ar_tracks = _accuraterip_track_numbers(result)
    if len(stems) == 1 and len(ar_tracks) > 1:
        return len(ar_tracks)
    if stems:
        return len(stems)
    return len(ar_tracks)


def issue_track_numbers(result: RipResult, *, intentional_burst: bool = False) -> list[int]:
    """Tracks with read fallback, CRC mismatch, or AccurateRip mismatch."""
    issues: set[int] = set()
    for number in result.test_copy_mismatches or []:
        if int(number) > 0:
            issues.add(int(number))
    if not intentional_burst:
        for number in result.burst_tracks or []:
            if int(number) > 0:
                issues.add(int(number))
    for number in getattr(result, 'image_truncated_tracks', None) or []:
        if int(number) > 0:
            issues.add(int(number))
    for status in getattr(result, 'track_statuses', None) or []:
        if bool(getattr(status, 'truncated', False)) and int(status.number) > 0:
            issues.add(int(status.number))
    for row in result.accuraterip or []:
        if getattr(row, 'local', False):
            continue
        if row.confidence == AccurateRipConfidence.MISMATCH or row.crc_verified is False:
            issues.add(int(row.track_number))
    return sorted(issues)


def tracks_fully_verified(result: RipResult, track_count: int) -> bool:
    """True when every ripped track matched the online database."""
    if result.db_verified:
        return True
    rows = [r for r in (result.accuraterip or []) if not getattr(r, 'local', False)]
    if not rows or track_count <= 0:
        return False
    matched = {int(r.track_number) for r in rows if r.confidence == AccurateRipConfidence.MATCH}
    return len(matched) >= track_count and all(
        r.confidence == AccurateRipConfidence.MATCH for r in rows
    )


def classify_rip_outcome(
    result: RipResult,
    *,
    verify_on: bool,
    intentional_burst: bool = False,
) -> str:
    """One of ``verified``, ``saved``, ``warnings``, ``failed``."""
    if result.cancelled or not result.success:
        return 'failed'
    if issue_track_numbers(result, intentional_burst=intentional_burst):
        return 'warnings'
    n = ripped_track_count(result)
    if verify_on and tracks_fully_verified(result, n):
        return 'verified'
    return 'saved'


def notification_copy(
    outcome: str,
    album,
    *,
    track_count: int,
    issue_count: int = 0,
) -> tuple[str, str]:
    """Desktop notification title and body for *outcome*."""
    name = quoted_album(album)
    if outcome == 'verified':
        n = max(0, int(track_count))
        # Translators: {name} is the quoted album title; {n} is the track count.
        body = ngettext(
            '{name} — all {n} track verified.',
            '{name} — all {n} tracks verified.',
            n,
        ).format(name=name, n=n)
        return _('Rip Complete'), body
    if outcome == 'saved':
        n = max(0, int(track_count))
        # Translators: {name} is the quoted album title; {n} is the track count.
        body = ngettext(
            '{name} — {n} track saved.',
            '{name} — {n} tracks saved.',
            n,
        ).format(name=name, n=n)
        return _('Rip Complete'), body
    if outcome == 'warnings':
        m = max(0, int(issue_count))
        # Translators: {name} is the quoted album title; {n} is how many tracks had issues.
        body = ngettext(
            '{name} — {n} track had read issues.',
            '{name} — {n} tracks had read issues.',
            m,
        ).format(name=name, n=m)
        return _('Rip Finished with Warnings'), body
    # Translators: {name} is the quoted album title.
    return _('Rip Failed'), _('Could not finish ripping {name}.').format(name=name)


def summary_result_text(outcome: str, *, track_count: int, issue_count: int = 0) -> str:
    """Plain result line for the post-rip summary."""
    n = max(0, int(track_count))
    m = max(0, int(issue_count))
    if outcome == 'verified':
        # Translators: {n} is the number of tracks.
        return ngettext(
            '{n} of {n} track verified',
            '{n} of {n} tracks verified',
            n,
        ).format(n=n)
    if outcome == 'warnings':
        return ngettext(
            '{n} track had read issues',
            '{n} tracks had read issues',
            m,
        ).format(n=m)
    return ngettext('{n} track saved', '{n} tracks saved', n).format(n=n)


def format_elapsed(seconds: float) -> str:
    """Plain elapsed time, e.g. ``4 minutes 12 seconds``."""
    total = max(0, round(float(seconds)))
    if total < 60:
        return ngettext('{n} second', '{n} seconds', total).format(n=total)
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        min_bit = ngettext('{n} minute', '{n} minutes', minutes).format(n=minutes)
        if secs == 0:
            return min_bit
        sec_bit = ngettext('{n} second', '{n} seconds', secs).format(n=secs)
        # Translators: {minutes} and {seconds} are already-translated duration phrases.
        return _('{minutes} {seconds}').format(minutes=min_bit, seconds=sec_bit)
    hours, minutes = divmod(minutes, 60)
    hour_bit = ngettext('{n} hour', '{n} hours', hours).format(n=hours)
    if minutes == 0:
        return hour_bit
    min_bit = ngettext('{n} minute', '{n} minutes', minutes).format(n=minutes)
    # Translators: {hours} and {minutes} are already-translated duration phrases.
    return _('{hours} {minutes}').format(hours=hour_bit, minutes=min_bit)


def should_show_post_rip_summary(enabled: bool, result: RipResult) -> bool:
    """Summary dialog is for a finished rip, including warnings and failed tracks."""
    return bool(enabled) and not result.cancelled


@dataclass(frozen=True)
class RetryEscalation:
    """One-click retry of failed tracks in the next rip mode."""

    label: str
    rip_mode: str
    track_numbers: list[int]
    disc_id: str = ''
    album_tracks: list[int] = field(default_factory=list)
    rewrite_tracks: list[int] = field(default_factory=list)
    encoded_outputs: list[Path] = field(default_factory=list)
    previous_outputs: list[Path] | None = None
    previous_tracks: dict[int, Path] = field(default_factory=dict)
    previous_companions: dict[int, list[Path]] = field(default_factory=dict)
    retry_htoa: bool = False
    retry_data: bool = False


def _status_rows(result: RipResult) -> list[TrackRipStatus]:
    rows = list(getattr(result, 'track_statuses', None) or [])
    if rows:
        return rows
    return classify_track_statuses(
        rip_mode=getattr(result, 'rip_mode', 'archival') or 'archival',
        ar_results=list(result.accuraterip or []),
        rip_log=None,
        failed_tracks=list(getattr(result, 'failed_tracks', None) or []),
        requested_tracks=list(getattr(result, 'requested_tracks', None) or []),
        burst_tracks=list(result.burst_tracks or []),
        cancelled=bool(result.cancelled),
        skipped_unverified=list(getattr(result, 'skipped_unverified', None) or []),
    )


def retry_issue_tracks(result: RipResult) -> list[int]:
    """Tracks that genuinely failed, mismatched, truncated, or were left unread."""
    issues: set[int] = set()
    for number in getattr(result, 'failed_tracks', None) or []:
        if int(number) > 0:
            issues.add(int(number))
    for number in result.test_copy_mismatches or []:
        if int(number) > 0:
            issues.add(int(number))
    for row in result.accuraterip or []:
        if row.crc_verified is False and int(row.track_number) > 0:
            issues.add(int(row.track_number))
    for status in _status_rows(result):
        if status.category == STATUS_FAILED or bool(getattr(status, 'truncated', False)):
            issues.add(int(status.number))
    requested = [int(n) for n in (getattr(result, 'requested_tracks', None) or []) if int(n) > 0]
    finished = {
        int(status.number) for status in _status_rows(result) if status.category != STATUS_FAILED
    }
    if requested:
        for number in requested:
            if number not in finished:
                issues.add(number)
    # A retry under Skip would keep the same undecodable primary and fail again.
    issues.difference_update(int(n) for n in (getattr(result, 'undecodable_tracks', None) or []))
    return sorted(n for n in issues if n > 0)


def retry_rewrite_tracks(result: RipResult) -> list[int]:
    """Tracks whose existing files a retry must replace, excluding merely unread tracks."""
    rewrite: set[int] = set()
    for number in getattr(result, 'failed_tracks', None) or []:
        if int(number) > 0:
            rewrite.add(int(number))
    for number in result.test_copy_mismatches or []:
        if int(number) > 0:
            rewrite.add(int(number))
    for row in result.accuraterip or []:
        if row.crc_verified is False and int(row.track_number) > 0:
            rewrite.add(int(row.track_number))
    for status in _status_rows(result):
        if bool(getattr(status, 'truncated', False)) and int(status.number) > 0:
            rewrite.add(int(status.number))
    return sorted(rewrite)


def retry_escalation(result: RipResult) -> RetryEscalation | None:
    """Next retry action after Secure or Recovery, or ``None`` after Burst."""
    if result.cancelled or bool(getattr(result, 'copy_image', False)):
        return None
    mode = (getattr(result, 'rip_mode', '') or 'archival').strip().lower()
    if mode in {'', 'normal'}:
        mode = 'archival'
    tracks = retry_issue_tracks(result)
    pending_extra = bool(getattr(result, 'pending_htoa', False)) or bool(
        getattr(result, 'pending_data', False)
    )
    if not tracks and not pending_extra:
        return None
    album_tracks = [
        int(number)
        for number in (getattr(result, 'requested_tracks', None) or [])
        if int(number) > 0
    ]
    if mode == 'archival':
        label, next_mode = _('Retry Failed Tracks in Recovery'), 'recovery'
    elif mode == 'recovery':
        label, next_mode = _('Retry Failed Tracks in Burst'), 'burst'
    else:
        return None
    return RetryEscalation(
        label=label,
        rip_mode=next_mode,
        track_numbers=tracks,
        album_tracks=album_tracks,
        rewrite_tracks=retry_rewrite_tracks(result),
        encoded_outputs=[Path(path) for path in (getattr(result, 'encoded_outputs', None) or [])],
        previous_outputs=[Path(path) for path in (result.output_files or [])],
        previous_tracks=dict(getattr(result, 'track_outputs', None) or {}),
        previous_companions={
            int(number): list(paths)
            for number, paths in (getattr(result, 'track_companions', None) or {}).items()
        },
        retry_htoa=bool(getattr(result, 'pending_htoa', False)),
        retry_data=bool(getattr(result, 'pending_data', False)),
    )


def apply_retry_pass(job, escalation: RetryEscalation) -> None:
    """Point *job* at the failed tracks and escalated mode for one run."""
    from ready2rip.rip.job_extract import sync_job_extract_flags

    job.track_numbers = list(escalation.track_numbers)
    job.rip_mode = escalation.rip_mode
    sync_job_extract_flags(job)
    from ready2rip.settings_defs import normalize_existing_files_policy

    # Keep Both stays versioned. Skip stays on for tracks the earlier pass never
    # reached, while tracks that actually failed are rewritten.
    if normalize_existing_files_policy(job.existing_files) not in {'version', 'skip'}:
        job.existing_files = 'overwrite'
    job.retry_album_tracks = [
        int(number) for number in (escalation.album_tracks or []) if int(number) > 0
    ]
    job.retry_rewrite_tracks = [
        int(number) for number in (escalation.rewrite_tracks or []) if int(number) > 0
    ]
    job.retry_encoded_outputs = [Path(path) for path in (escalation.encoded_outputs or [])]
    previous = escalation.previous_outputs
    job.retry_previous_outputs = list(previous) if previous is not None else None
    job.retry_previous_tracks = dict(escalation.previous_tracks or {})
    job.retry_previous_companions = {
        int(number): list(paths) for number, paths in (escalation.previous_companions or {}).items()
    }
    job.rip_htoa = bool(escalation.retry_htoa) and bool(job.rip_htoa)
    job.rip_data_tracks = bool(escalation.retry_data) and bool(job.rip_data_tracks)
    job.copy_image = False
    job.retry_pass = True


def merge_cancelled_retry_accuraterip(previous: RipResult, current: RipResult) -> list:
    """Keep the earlier pass's AccurateRip results when a retry is cancelled."""
    fresh = list(current.accuraterip or [])
    replaced = {int(row.track_number) for row in fresh}
    encoded = {Path(path) for path in (getattr(current, 'encoded_outputs', None) or [])}
    replaced |= {
        int(number)
        for number, path in (getattr(current, 'track_outputs', None) or {}).items()
        if Path(path) in encoded
    }
    kept = [row for row in (previous.accuraterip or []) if int(row.track_number) not in replaced]
    return sorted([*kept, *fresh], key=lambda row: int(row.track_number))


def merge_retry_rip_result(previous: RipResult, current: RipResult) -> RipResult:
    """Keep untouched tracks from *previous* and replace retried tracks from *current*."""
    retried = {int(n) for n in (getattr(current, 'requested_tracks', None) or []) if int(n) > 0}
    if not retried:
        retried = {int(status.number) for status in (current.track_statuses or [])}

    def _keep_ar(rows):
        kept = []
        for row in rows or []:
            try:
                number = int(row.track_number)
            except (TypeError, ValueError):
                continue
            if number not in retried:
                kept.append(row)
        return kept

    accuraterip = _keep_ar(previous.accuraterip) + list(current.accuraterip or [])
    prev_status = [
        status for status in (previous.track_statuses or []) if int(status.number) not in retried
    ]
    current_status = list(current.track_statuses or [])
    reported = {int(status.number) for status in current_status}
    if not current.success:
        current_status.extend(
            status
            for status in (previous.track_statuses or [])
            if int(status.number) in retried and int(status.number) not in reported
        )
    statuses = sorted(prev_status + current_status, key=lambda status: int(status.number))
    outputs = list(previous.output_files or [])
    seen = {Path(path) for path in outputs}
    for path in current.output_files or []:
        item = Path(path)
        if item not in seen:
            outputs.append(item)
            seen.add(item)
    requested = sorted(
        {
            int(n)
            for n in (
                list(getattr(previous, 'requested_tracks', None) or [])
                + list(getattr(current, 'requested_tracks', None) or [])
            )
            if int(n) > 0
        }
    )
    track_count = max(
        int(getattr(previous, 'track_count', 0) or 0),
        int(getattr(current, 'track_count', 0) or 0),
        len(requested) or len(statuses),
    )
    track_outputs = dict(getattr(previous, 'track_outputs', None) or {})
    track_outputs.update(getattr(current, 'track_outputs', None) or {})
    failed_set = {int(status.number) for status in statuses if status.category == STATUS_FAILED}
    failed_set |= {
        int(n) for n in (getattr(previous, 'failed_tracks', None) or []) if int(n) not in retried
    }
    failed_set |= {int(n) for n in (getattr(current, 'failed_tracks', None) or [])}
    by_number = {int(status.number): status for status in statuses}
    if statuses:
        failed_set |= {n for n in requested if n not in by_number}
    if getattr(previous, 'run_finished', False):
        failed_set |= {n for n in requested if n not in retried and n not in track_outputs}
    if getattr(current, 'run_finished', False):
        written_now = getattr(current, 'track_outputs', None) or {}
        failed_set |= {n for n in retried if n not in written_now}
    failed = sorted(n for n in failed_set if n > 0)
    for number in failed:
        status = by_number.get(number)
        if status is None or status.category != STATUS_FAILED:
            base = status or TrackRipStatus(number=number, category=STATUS_FAILED, label='')
            by_number[number] = replace(
                base, category=STATUS_FAILED, label=track_status_label(STATUS_FAILED)
            )
    statuses = [by_number[number] for number in sorted(by_number)]
    accuraterip = drop_unwritten_matches(accuraterip, set(failed))
    # A retry that failed before starting still owes the earlier pass's work.
    started = bool(getattr(current, 'requested_tracks', None)) or bool(
        getattr(current, 'run_finished', False)
    )
    pending_htoa = bool(getattr(current if started else previous, 'pending_htoa', False))
    pending_data = bool(getattr(current if started else previous, 'pending_data', False))
    burst_tracks = sorted(
        {
            int(n)
            for n in (
                [n for n in (previous.burst_tracks or []) if int(n) not in retried]
                + list(current.burst_tracks or [])
            )
            if int(n) > 0
        }
    )
    mismatches = sorted(
        {
            int(n)
            for n in (
                [n for n in (previous.test_copy_mismatches or []) if int(n) not in retried]
                + list(current.test_copy_mismatches or [])
            )
            if int(n) > 0
        }
    )
    skipped_unverified = sorted(
        {
            int(n)
            for n in (
                [
                    n
                    for n in (getattr(previous, 'skipped_unverified', None) or [])
                    if int(n) not in retried
                ]
                + list(getattr(current, 'skipped_unverified', None) or [])
            )
            if int(n) > 0
        }
    )
    ar_lookup_error = _merged_lookup_error(previous, current, accuraterip, requested)
    merged_reasons, tiers = _merged_retry_tiers(
        previous,
        current,
        accuraterip=accuraterip,
        statuses=statuses,
        failed_tracks=failed,
        requested_tracks=requested,
        burst_tracks=burst_tracks,
        skipped_unverified=skipped_unverified,
        ar_lookup_error=ar_lookup_error,
    )
    kept_ar_error = any(
        (not bool(getattr(row, 'local', False)))
        and getattr(row, 'confidence', None) == AccurateRipConfidence.ERROR
        and int(getattr(row, 'track_number', 0) or 0) not in retried
        for row in (previous.accuraterip or [])
    )
    archival_ok = bool(tiers.archival_ok) and not kept_ar_error
    db_verified = bool(tiers.db_verified)
    if skipped_unverified or ar_lookup_error:
        archival_ok = False
        db_verified = False
    if not current.success:
        archival_ok = False
    if failed:
        archival_ok = False
        db_verified = False
    if 0 in (getattr(previous, 'undecodable_tracks', None) or []):
        archival_ok = False
        merged_reasons = [*merged_reasons, 'HTOA companion encode failed']
    album_ok = not bool(current.cancelled) and archival_ok and not failed and not mismatches
    error = current.error
    if not album_ok and not error:
        error = '; '.join(merged_reasons) or previous.error
    summary = 'Pass fail' if not archival_ok else tiers.summary
    if any(bool(getattr(status, 'truncated', False)) for status in statuses):
        summary = f'{summary} · Recovery truncated'
    return replace(
        current,
        output_files=outputs,
        accuraterip=accuraterip,
        track_statuses=statuses,
        failed_tracks=failed,
        requested_tracks=requested,
        track_count=track_count,
        album_dir=current.album_dir or previous.album_dir,
        log_path=current.log_path or previous.log_path,
        error=error,
        success=album_ok,
        burst_tracks=burst_tracks,
        test_copy_mismatches=mismatches,
        secure_ok=tiers.secure_ok,
        db_verified=db_verified,
        archival_ok=archival_ok,
        outcome_summary=summary,
        skipped_unverified=skipped_unverified,
        ar_lookup_error=ar_lookup_error,
        track_outputs=track_outputs,
        track_companions={
            **(getattr(previous, 'track_companions', None) or {}),
            **(getattr(current, 'track_companions', None) or {}),
        },
        undecodable_tracks=sorted(
            {
                int(n)
                for n in (getattr(previous, 'undecodable_tracks', None) or [])
                if int(n) not in retried
            }
            | {int(n) for n in (getattr(current, 'undecodable_tracks', None) or [])}
        ),
        encoded_outputs=list(
            dict.fromkeys(
                [
                    *(getattr(previous, 'encoded_outputs', None) or []),
                    *(getattr(current, 'encoded_outputs', None) or []),
                ]
            )
        ),
        pending_htoa=pending_htoa,
        pending_data=pending_data,
    )


def _merged_lookup_error(
    previous: RipResult,
    current: RipResult,
    accuraterip,
    requested_tracks: list[int],
) -> str | None:
    """Keep a lookup failure unless every requested track now has a DB result."""
    current_error = (getattr(current, 'ar_lookup_error', None) or '').strip() or None
    previous_error = (getattr(previous, 'ar_lookup_error', None) or '').strip() or None
    lookup_error = current_error or previous_error
    if not lookup_error:
        return None
    if current_error:
        return current_error
    covered = {
        int(row.track_number)
        for row in (accuraterip or [])
        if not bool(getattr(row, 'local', False))
        and getattr(row, 'confidence', None) != AccurateRipConfidence.ERROR
        and int(getattr(row, 'track_number', 0) or 0) > 0
    }
    if requested_tracks and set(requested_tracks).issubset(covered):
        return None
    return lookup_error


def _merged_retry_tiers(
    previous: RipResult,
    current: RipResult,
    *,
    accuraterip,
    statuses,
    failed_tracks: list[int],
    requested_tracks: list[int],
    burst_tracks: list[int],
    skipped_unverified: list[int],
    ar_lookup_error: str | None,
):
    """Recompute album-wide tiers from the merged retry result."""
    categories = {getattr(status, 'category', '') for status in statuses or []}
    rip_mode = getattr(current, 'rip_mode', None) or getattr(previous, 'rip_mode', '') or 'archival'
    if STATUS_BURST in categories:
        rip_mode = 'burst'
    elif any(getattr(status, 'category', '') == STATUS_RECOVERED for status in statuses or []):
        rip_mode = 'recovery'
    elif (getattr(previous, 'rip_mode', '') or '') == 'archival' and (
        getattr(current, 'rip_mode', '') or ''
    ) == 'archival':
        rip_mode = 'archival'
    db_rows = [row for row in (accuraterip or []) if not getattr(row, 'local', False)]
    job = RipJob(
        device='',
        track_numbers=list(requested_tracks or [int(status.number) for status in statuses or []]),
        output_directory=Path('.'),
        rip_mode=rip_mode,
        burst_mode=rip_mode == 'burst',
        verify_accuraterip=bool(db_rows)
        or bool(previous.db_verified)
        or bool(current.db_verified)
        or bool(ar_lookup_error),
        copy_image=bool(
            getattr(previous, 'copy_image', False) or getattr(current, 'copy_image', False)
        ),
    )
    return evaluate_archival(
        job,
        ar_results=list(db_rows),
        burst_tracks=list(burst_tracks),
        notes=[],
        failed_tracks=list(failed_tracks),
        skipped_unverified=list(skipped_unverified),
        ar_lookup_error=ar_lookup_error,
    )


def issue_track_lines(track_numbers: list[int], album=None) -> list[str]:
    """``Track 3`` or ``Track 3 — Title`` for the summary breakdown."""
    titles: dict[int, str] = {}
    if album is not None:
        for track in getattr(album, 'tracks', None) or []:
            title = (getattr(track, 'title', None) or '').strip()
            if title:
                titles[int(track.number)] = title
    lines: list[str] = []
    for number in track_numbers:
        title = titles.get(int(number), '')
        if title:
            # Translators: {n} is the track number; {title} is the track title.
            lines.append(_('Track {n} — {title}').format(n=int(number), title=title))
        else:
            # Translators: {n} is the track number.
            lines.append(_('Track {n}').format(n=int(number)))
    return lines
