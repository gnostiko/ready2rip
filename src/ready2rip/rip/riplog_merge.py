# SPDX-License-Identifier: GPL-3.0-or-later
"""Targeted retry rip-log merging."""

from __future__ import annotations

from pathlib import Path

from ready2rip.rip.riplog_model import RipLog
from ready2rip.rip.riplog_render import _format_log_time, _outcome_summary_extra


def _retry_mode_label(rip_mode: str) -> str:
    mode = (rip_mode or '').strip().lower()
    if mode == 'recovery':
        return 'Recovery'
    if mode == 'burst':
        return 'Burst'
    return 'Secure'


def find_prior_rip_log(directory: Path) -> Path | None:
    """Newest ``.log`` in *directory*, or ``None`` when the album has none."""
    try:
        logs = [path for path in directory.glob('*.log') if path.is_file()]
    except OSError:
        return None
    if not logs:
        return None
    return max(logs, key=lambda path: path.stat().st_mtime)


_FOOTER_PREFIXES = (
    'Outcome:',
    'Initial pass outcome:',
    'Errors occurred:',
    'Retry outcome:',
    'Retry errors:',
    'No errors occurred',
    'Extraction completed with corrections',
    'Extraction cancelled by user',
    'Secure checks failed',
    'Burst (no error recovery) extract completed',
)


def _strip_status_footer(body: str) -> tuple[str, str]:
    """Split a log body into kept text and its trailing status footer."""
    lines = body.splitlines()
    cut = len(lines)
    for index in range(len(lines) - 1, -1, -1):
        stripped = lines[index].strip()
        if not stripped:
            continue
        if stripped == 'End of status report' or stripped.startswith(_FOOTER_PREFIXES):
            cut = index
            continue
        break
    if cut > 0 and not any(line.startswith('Outcome:') for line in lines[cut:]):
        # A multiline error message can sit between footer lines.
        for index in range(cut - 1, -1, -1):
            line = lines[index]
            if line.startswith('Outcome:'):
                tail = lines[index + 1 : cut]
                if tail and tail[0].startswith('Errors occurred:'):
                    cut = index
                break
            if line.startswith(('Retry Pass (', 'Initial pass outcome:', 'Notes:')):
                break
    kept = '\n'.join(lines[:cut]).rstrip()
    footer = '\n'.join(lines[cut:]).strip()
    return kept, footer


def _outcome_footer_lines(retry_log: RipLog) -> list[str]:
    """Final status lines for the merged album log."""
    from ready2rip.rip.logcrc import strip_existing_checksum

    rendered = strip_existing_checksum(retry_log.render()).splitlines()
    if rendered and rendered[-1] == 'End of status report':
        rendered = rendered[:-1]
    _kept, footer = _strip_status_footer('\n'.join(rendered).rstrip())
    lines = [
        line for line in footer.splitlines() if line.strip() and line != 'End of status report'
    ]
    if lines:
        return lines
    if retry_log.outcome_summary:
        return [f'Outcome: {retry_log.outcome_summary}']
    if retry_log.error:
        return [f'Errors occurred: {retry_log.error}']
    return ['No errors occurred']


def merge_retry_rip_log(prior_text: str, retry_log: RipLog) -> str:
    """Keep the prior header, TOC, and untouched tracks; append this retry pass.

    The prior pass outcome is relabeled so a recovered retry does not leave an
    unqualified ``Outcome: Pass FAIL``. The checksum is recomputed over the
    merged body so the log stays valid.
    """
    from ready2rip.rip.logcrc import append_log_checksum, strip_existing_checksum

    body = strip_existing_checksum(prior_text or '').rstrip()
    end_marker = 'End of status report'
    if body.endswith(end_marker):
        body = body[: -len(end_marker)].rstrip()
    body, prior_footer = _strip_status_footer(body)
    stamp = _format_log_time(retry_log.started_at)
    mode = _retry_mode_label(retry_log.rip_mode)
    lines = [body, '']
    for line in prior_footer.splitlines():
        if line.startswith('Outcome:'):
            lines.append('Initial pass outcome:' + line[len('Outcome:') :])
    if any(line.startswith('Initial pass outcome:') for line in lines):
        lines.append('')
    lines.extend([f'Retry Pass ({mode}) — {stamp}', ''])
    for entry in retry_log.tracks:
        if int(entry.number) >= 0:
            lines.extend(retry_log._render_track(entry))
    lines.extend(_outcome_footer_lines(retry_log))
    lines.append('')
    lines.append('End of status report')
    lines.append('')
    return append_log_checksum('\n'.join(lines))


def rewrite_merged_log_outcome(path: Path, result) -> None:
    """Replace the merged log footer with the album-wide retry outcome."""
    from ready2rip.rip.logcrc import append_log_checksum, strip_existing_checksum

    text = path.read_text(encoding='utf-8')
    body = strip_existing_checksum(text).rstrip()
    if body.endswith('End of status report'):
        body = body[: -len('End of status report')].rstrip()
    body, prior_footer = _strip_status_footer(body)
    kept_initial = [
        line for line in prior_footer.splitlines() if line.startswith('Initial pass outcome:')
    ]
    if kept_initial:
        body = '\n'.join([body, '', *kept_initial]).rstrip()
    from ready2rip.paths import atomic_write_text

    ok = bool(getattr(result, 'archival_ok', False))
    arch = 'OK' if ok else 'FAIL'
    rip_mode = (getattr(result, 'rip_mode', '') or '').strip().lower()
    statuses = list(getattr(result, 'track_statuses', None) or [])
    burst_tracks = [int(n) for n in (getattr(result, 'burst_tracks', None) or []) if int(n) > 0]
    intentional_burst = rip_mode == 'burst'
    if bool(getattr(result, 'secure_ok', False)):
        secure = 'Secure OK'
    elif intentional_burst:
        secure = 'Burst (no error recovery)'
    elif rip_mode == 'recovery':
        secure = 'Recovery'
    else:
        secure = 'not Secure OK'
    db_rows = [
        row
        for row in (getattr(result, 'accuraterip', None) or [])
        if not getattr(row, 'local', False)
    ]
    if bool(getattr(result, 'db_verified', False)):
        db = 'DB verified'
    elif db_rows or getattr(result, 'ar_lookup_error', None) or 'not DB-verified' in prior_footer:
        db = 'not DB-verified'
    else:
        db = 'DB checks off'
    outcome = f'Outcome: Pass {arch} · {secure} · {db}'
    extra = _outcome_summary_extra(
        (getattr(result, 'outcome_summary', None) or '').strip(), outcome
    )
    if extra:
        outcome = f'{outcome} ({extra})'
    lines = [body, '', outcome]
    corrected = any(bool(getattr(status, 'had_errors', False)) for status in statuses)
    recovery_burst = bool(burst_tracks) and not intentional_burst
    if getattr(result, 'cancelled', False):
        lines.append('Extraction cancelled by user')
    elif getattr(result, 'error', None):
        lines.append(f'Errors occurred: {result.error}')
    elif corrected or recovery_burst or bool(getattr(result, 'test_copy_mismatches', None)):
        lines.append(
            'Extraction completed with corrections and/or CRC issues (see per-track details)'
        )
    elif intentional_burst and burst_tracks:
        lines.append('Burst (no error recovery) extract completed (paranoia disabled)')
    elif not ok:
        lines.append('Secure checks failed (see Outcome and notes above)')
    else:
        lines.append('No errors occurred')
    lines.extend(['', 'End of status report', ''])
    atomic_write_text(path, append_log_checksum('\n'.join(lines)))
