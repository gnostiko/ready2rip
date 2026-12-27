# SPDX-License-Identifier: GPL-3.0-or-later
"""Outcome copy for a finished rip (notifications and the summary dialog)."""

from __future__ import annotations

import re
from pathlib import Path

from ready2rip.accuraterip import AccurateRipConfidence
from ready2rip.i18n import _, ngettext
from ready2rip.rip.engine_types import RipResult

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
    """Summary dialog is for a finished rip, including one with warnings."""
    return bool(enabled) and bool(result.success) and not result.cancelled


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
