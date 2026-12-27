# SPDX-License-Identifier: GPL-3.0-or-later
"""Multi-artist helpers (semicolon storage + tag / filename styles).

In the UI and canonical string form, multiple artists are stored as::

    Artist One; Artist Two; Artist Three

Filename / tag styles (settings):
  * ``separate`` — native multi-value ``ARTIST`` / ``ALBUMARTIST``; display ``A; B; C``
  * ``semicolon`` — single ``A; B; C`` in ``ARTIST`` / ``ALBUMARTIST``, plus ``ARTISTS``
  * ``feat`` — single ``A feat. B & C`` in ``ARTIST``; title stays clean; plus ``ARTISTS``
  * ``feat_title`` — primary artist only in ``ARTIST``; guests on ``TITLE``; plus ``ARTISTS``
"""

from __future__ import annotations

import re

from ready2rip.i18n import N_

# Multi-value display / entry separator (semicolon + space).
ARTIST_SEPARATOR = '; '

ARTIST_STYLE_SEPARATE = 'separate'
ARTIST_STYLE_SEMICOLON = 'semicolon'
ARTIST_STYLE_FEAT = 'feat'
ARTIST_STYLE_FEAT_TITLE = 'feat_title'
# Legacy id: slash filenames used the same multi-value tags as Separate Tags.
ARTIST_STYLE_SLASH = 'slash'
DEFAULT_ARTIST_STYLE = ARTIST_STYLE_SEPARATE

ARTIST_STYLES: tuple[tuple[str, str], ...] = (
    (ARTIST_STYLE_SEPARATE, N_('Separate Tags')),
    (ARTIST_STYLE_SEMICOLON, N_('Semicolon ;')),
    (ARTIST_STYLE_FEAT, N_('feat. in Artist')),
    (ARTIST_STYLE_FEAT_TITLE, N_('feat. in Title')),
)

# Styles that keep ARTIST / ALBUMARTIST as one string and also write ARTISTS.
_SINGLE_STRING_STYLES = frozenset(
    {ARTIST_STYLE_SEMICOLON, ARTIST_STYLE_FEAT, ARTIST_STYLE_FEAT_TITLE}
)

# ``feat.`` / ``ft.`` already in a title (not a letter-run like ``soft.``).
_FEAT_CREDIT = re.compile(r'(?i)(?<![A-Za-z])(?:feat|ft)\.')


def split_artists(value: str | None) -> list[str]:
    """Split a multi-artist string on ``;`` into non-empty names.

    Accepts ``A; B``, ``A;B``, and trims whitespace. Empty segments are dropped.
    """
    if not value:
        return []
    parts = [p.strip() for p in str(value).split(';')]
    return [p for p in parts if p]


def join_artists(artists: list[str] | tuple[str, ...] | str | None) -> str:
    """Join artist names with ``; `` for storage in metadata strings."""
    if artists is None:
        return ''
    if isinstance(artists, str):
        return join_artists(split_artists(artists))
    cleaned = [a.strip() for a in artists if a and str(a).strip()]
    return ARTIST_SEPARATOR.join(cleaned)


def normalize_artists(value: str | None) -> str:
    """Canonical multi-artist form: ``Name; Name`` (no empty segments)."""
    return join_artists(split_artists(value))


def join_names_natural(names: list[str] | tuple[str, ...]) -> str:
    """Join names with commas and a final ``&`` (``A``, ``A & B``, ``A, B & C``)."""
    cleaned = [n.strip() for n in names if n and str(n).strip()]
    if not cleaned:
        return ''
    if len(cleaned) == 1:
        return cleaned[0]
    if len(cleaned) == 2:
        return f'{cleaned[0]} & {cleaned[1]}'
    return f'{", ".join(cleaned[:-1])} & {cleaned[-1]}'


def normalize_artist_style(style: str | None) -> str:
    """Clamp *style* to a known artist display style id."""
    text = (style or '').strip().lower()
    if text == ARTIST_STYLE_SLASH:
        return ARTIST_STYLE_SEPARATE
    allowed = {sid for sid, _label in ARTIST_STYLES}
    if text in allowed:
        return text
    return DEFAULT_ARTIST_STYLE


def format_artists(
    value: str | None,
    style: str | None = DEFAULT_ARTIST_STYLE,
) -> str:
    """Format a semicolon-stored artist string for display / filenames / tags."""
    names = split_artists(value)
    if not names:
        return ''
    kind = normalize_artist_style(style)
    if kind == ARTIST_STYLE_FEAT:
        if len(names) == 1:
            return names[0]
        return f'{names[0]} feat. {join_names_natural(names[1:])}'
    if kind == ARTIST_STYLE_FEAT_TITLE:
        return names[0]
    return join_artists(names)


def title_has_feat_credit(title: str | None) -> bool:
    """True when *title* already has a ``feat.`` / ``ft.`` credit."""
    return bool(title and _FEAT_CREDIT.search(title))


def title_with_feat(title: str, artists: str | None) -> str:
    """Append ``(feat. B & C)`` when there are guests and the title has no credit."""
    names = split_artists(artists)
    text = title or ''
    if len(names) < 2 or title_has_feat_credit(text):
        return text
    return f'{text} (feat. {join_names_natural(names[1:])})'


def artist_tag_values(
    value: str | None,
    style: str | None = DEFAULT_ARTIST_STYLE,
) -> tuple[str, ...]:
    """``ARTIST`` / ``ALBUMARTIST`` values for *style* (never re-split later)."""
    names = split_artists(value) or ['Unknown Artist']
    kind = normalize_artist_style(style)
    if kind == ARTIST_STYLE_SEPARATE:
        return tuple(names)
    if kind == ARTIST_STYLE_FEAT_TITLE:
        return (names[0],)
    formatted = format_artists(join_artists(names), kind)
    return (formatted or names[0],)


def multi_artist_tag_values(
    value: str | None,
    style: str | None = DEFAULT_ARTIST_STYLE,
) -> tuple[str, ...]:
    """Native ``ARTISTS`` / ``ALBUMARTISTS`` values, or ``()`` to clear the tag."""
    kind = normalize_artist_style(style)
    if kind not in _SINGLE_STRING_STYLES:
        return ()
    names = split_artists(value)
    if len(names) < 2:
        return ()
    return tuple(names)


def artist_style_for_container(
    style: str | None,
    *,
    suffix: str | None = None,
    encode_format: str | None = None,
    m4a_feat_artists: bool = False,
) -> str:
    """Resolve artist style for a file.

    *suffix*, *encode_format*, and *m4a_feat_artists* are kept for call-site
    compatibility; Multiple artists applies to every container.
    """
    del suffix, encode_format, m4a_feat_artists
    return normalize_artist_style(style)
