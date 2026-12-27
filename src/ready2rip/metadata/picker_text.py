# SPDX-License-Identifier: GPL-3.0-or-later
"""Plain-text helpers for the metadata release picker (no GTK)."""

from __future__ import annotations

from ready2rip.i18n import _, ngettext
from ready2rip.metadata.models import AlbumMetadata


def disc_label(album: AlbumMetadata) -> str | None:
    """Return ``Disc X of N`` when the release is multi-disc or not disc 1."""
    try:
        position = max(1, int(album.medium_position or 1))
    except (TypeError, ValueError):
        position = 1
    try:
        count = max(1, int(album.medium_count or 1))
    except (TypeError, ValueError):
        count = 1
    if count > 1 or position > 1:
        # Translators: {position} is this disc; {count} is how many discs are in the set.
        return _('Disc {position} of {count}').format(position=position, count=count)
    return None


def subtitle(album: AlbumMetadata, *, disc_track_count: int = 0) -> str:
    """One-line subtitle for a picker row (artist, year, disc, tracks, …)."""
    bits = [album.artist or _('Unknown Artist')]
    if album.date:
        bits.append(album.date[:4] if len(album.date) >= 4 else album.date)
    disc = disc_label(album)
    if disc:
        bits.append(disc)
    if album.tracks:
        n = len(album.tracks)
        if disc_track_count > 0 and n != disc_track_count:
            # Translators: {n} is the release track count; {disc} is the inserted disc.
            bits.append(
                ngettext(
                    '{n} track (disc has {disc})',
                    '{n} tracks (disc has {disc})',
                    n,
                ).format(n=n, disc=disc_track_count)
            )
        else:
            bits.append(ngettext('{n} track', '{n} tracks', n).format(n=n))
    if album.status and album.status.lower() not in {'', 'official'}:
        bits.append(album.status)
    if album.country:
        bits.append(album.country)
    if album.disambiguation:
        bits.append(album.disambiguation)
    if album.label:
        bits.append(album.label)
    if album.catalog_number:
        bits.append(album.catalog_number)
    if album.genre:
        bits.append(album.genre)
    return ' · '.join(bits)
