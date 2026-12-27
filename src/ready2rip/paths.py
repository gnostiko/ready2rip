# SPDX-License-Identifier: GPL-3.0-or-later
"""Output path helpers, filename sanitization, and naming schemes."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ready2rip.i18n import N_, _
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.tags.artists import (
    ARTIST_STYLE_FEAT_TITLE,
    DEFAULT_ARTIST_STYLE,
    format_artists,
    normalize_artist_style,
    title_with_feat,
)
from ready2rip.util import ensure_path_under

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_MULTI_SPACE = re.compile(r'\s+')
_WIN_RESERVED = {
    'CON',
    'PRN',
    'AUX',
    'NUL',
    *(f'COM{i}' for i in range(1, 10)),
    *(f'LPT{i}' for i in range(1, 10)),
}

# Track files stay 01/02/…; multi-disc albums use a CD1/ CD2/ subfolder.
DEFAULT_FILENAME_TEMPLATE = '{track:02d} - {title}'
DEFAULT_ALBUM_FOLDER_TEMPLATE = '{album_artist}/{dated_album}/{disc_folder}'


@dataclass(frozen=True)
class NamingScheme:
    """Preset folder or filename template (Custom is last, empty template)."""

    id: str
    label: str
    template: str
    description: str = ''


def scheme_tooltip(scheme: NamingScheme) -> str:
    """Hover text: template (or Custom) plus a short description."""
    head = scheme.template if scheme.template else _('Custom template')
    desc = _(scheme.description) if scheme.description else ''
    desc = desc.strip()
    return f'{head}\n{desc}' if desc else head


# Album folder layouts. Presets append {disc_folder} (empty on single-disc).
FOLDER_SCHEMES: tuple[NamingScheme, ...] = (
    NamingScheme(
        'artist_dated',
        N_('Artist / (Date) - Album'),
        DEFAULT_ALBUM_FOLDER_TEMPLATE,
        N_('Full release date when known; otherwise just the album name'),
    ),
    NamingScheme(
        'artist_album_year',
        N_('Artist / Album (Year)'),
        '{album_artist}/{album} ({year})/{disc_folder}',
        N_('Common library layout — album artist, then album with year'),
    ),
    NamingScheme(
        'artist_album',
        N_('Artist / Album'),
        '{album_artist}/{album}/{disc_folder}',
        N_('Album artist and album title only'),
    ),
    NamingScheme(
        'custom',
        N_('Custom…'),
        '',
        N_('Build your own with the + button'),
    ),
)

FILENAME_SCHEMES: tuple[NamingScheme, ...] = (
    NamingScheme(
        'smart_disc',
        N_('01 - Title'),
        DEFAULT_FILENAME_TEMPLATE,
        N_('Track number and title'),
    ),
    NamingScheme(
        'va_smart',
        N_('01 - Artist - Title'),
        '{track:02d} - {artist} - {title}',
        N_('Includes the track artist — useful for compilations'),
    ),
    NamingScheme(
        'custom',
        N_('Custom…'),
        '',
        N_('Build your own with the + button'),
    ),
)


def scheme_label(schemes: tuple[NamingScheme, ...], template: str) -> str:
    """Translated preset name for *template*, or Custom… when none match."""
    return _(schemes[scheme_index(schemes, template)].label)


def naming_preset_summary(folder_template: str, filename_template: str) -> str:
    """Output-page subtitle: the active album-folder and track-filename presets."""
    folder = scheme_label(FOLDER_SCHEMES, folder_template)
    filename = scheme_label(FILENAME_SCHEMES, filename_template)
    return f'{folder} · {filename}'


def scheme_index(schemes: tuple[NamingScheme, ...], template: str) -> int:
    """Index of the preset matching *template*, or Custom (last) if none."""
    text = (template or '').strip()
    custom = len(schemes) - 1
    for i, scheme in enumerate(schemes):
        if scheme.id == 'custom':
            continue
        if scheme.template == text:
            return i
    return custom


# Prior defaults → current dated-album + optional CD# folder.
_LEGACY_DEFAULT_FOLDER_TEMPLATES = {
    '{album_artist}/({date}) - {album}',
    '{album_artist}/({date}) - {album}/{disc_folder}',
    '{album_artist}/{dated_album}',
    '{album_artist}/{dated_album}/{disc_folder}',
}

# Presets that lost trailing {disc_folder} under the old filename-prefix scheme.
_FOLDER_PRESETS_ADD_DISC = {
    '{album_artist}/{album} ({year})': '{album_artist}/{album} ({year})/{disc_folder}',
    '{album_artist}/{album}': '{album_artist}/{album}/{disc_folder}',
}

_LEGACY_DEFAULT_FILENAME_TEMPLATES = {
    '{track:02d} - {title}',
    '{disc_track} - {title}',
}

_FILENAME_PRESETS_NORMALIZE = {
    '{disc_track} - {artist} - {title}': '{track:02d} - {artist} - {title}',
}


def migrate_album_folder_template(template: str | None) -> str:
    """Normalize stored album-folder templates to the current presets."""
    text = (template or '').strip()
    if not text or text in _LEGACY_DEFAULT_FOLDER_TEMPLATES:
        return DEFAULT_ALBUM_FOLDER_TEMPLATE
    if text in _FOLDER_PRESETS_ADD_DISC:
        return _FOLDER_PRESETS_ADD_DISC[text]
    return text


def migrate_filename_template(template: str | None) -> str:
    """Normalize stored filename templates to the current default when legacy."""
    text = (template or '').strip()
    if not text or text in _LEGACY_DEFAULT_FILENAME_TEMPLATES:
        return DEFAULT_FILENAME_TEMPLATE
    return _FILENAME_PRESETS_NORMALIZE.get(text, text)


def _truncate_utf8(text: str, limit: int = 180) -> str:
    """Trim *text* to at most *limit* UTF-8 bytes on a character boundary."""
    raw = text.encode('utf-8')
    if len(raw) <= limit:
        return text
    cut = raw[:limit]
    while cut:
        try:
            return cut.decode('utf-8')
        except UnicodeDecodeError:
            cut = cut[:-1]
    return ''


def sanitize_component(name: str, *, fallback: str = 'Unknown') -> str:
    """Make a single path component safe for common filesystems."""
    cleaned = _UNSAFE.sub('', name).strip().strip('.')
    cleaned = _MULTI_SPACE.sub(' ', cleaned)
    # Avoid empty or Windows-reserved names on shared disks.
    if not cleaned or cleaned in {'.', '..'}:
        return fallback
    if cleaned.upper() in _WIN_RESERVED:
        cleaned = f'_{cleaned}'
    cleaned = _truncate_utf8(cleaned).rstrip(' .')
    if not cleaned:
        return fallback
    return cleaned


def atomic_write_text(path: Path, text: str, *, encoding: str = 'utf-8') -> None:
    """Write *text* to *path* via a same-directory temp file and replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding=encoding) as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def claim_output_path(path: Path, claimed: set[Path]) -> Path:
    """Return *path*, or ``stem (N)`` when this rip already claimed it."""
    candidate = path
    n = 2
    while candidate in claimed:
        candidate = path.parent / f'{path.stem} ({n}){path.suffix}'
        n += 1
        if n > 10_000:
            break
    claimed.add(candidate)
    return candidate


def format_template(template: str, values: dict) -> str:
    """Format *template* with ``str.format_map``, falling back on KeyError."""

    class _Safe(dict):
        def __missing__(self, key: str) -> str:
            return '{' + key + '}'

    try:
        return template.format_map(_Safe(values))
    except (ValueError, IndexError):
        return template


def track_meta_for(album: AlbumMetadata | None, number: int) -> TrackMetadata | None:
    if album is None:
        return None
    for track in album.tracks:
        if track.number == number:
            return track
    idx = number - 1
    if 0 <= idx < len(album.tracks):
        return album.tracks[idx]
    return None


def track_isrc(album: AlbumMetadata | None, number: int) -> str:
    """The track's ISRC (12 alphanumerics, upper case), or '' when missing or malformed."""
    meta = track_meta_for(album, number)
    raw = (meta.isrc if meta is not None else '') or ''
    cleaned = ''.join(ch for ch in raw.upper() if ch.isalnum())
    return cleaned if len(cleaned) == 12 else ''


def template_values(
    *,
    album: AlbumMetadata | None,
    track_number: int,
    artist_style: str | None = DEFAULT_ARTIST_STYLE,
) -> dict[str, object]:
    """Placeholder map shared by folder and filename templates."""
    style = normalize_artist_style(artist_style)
    album_artist = 'Unknown Artist'
    album_title = 'Unknown Album'
    year = ''
    date = ''
    genre = ''
    label = ''
    track_title = f'Track {track_number:02d}'
    track_artist = album_artist

    disc = 1
    total_discs = 1
    track_total = 0
    if album is not None:
        album_artist = album.artist or album_artist
        album_title = album.title or album_title
        genre = album.genre or ''
        label = album.label or ''
        if album.date:
            date = album.date.strip()
            year = date[:4] if len(date) >= 4 else date
        disc = max(1, int(album.medium_position or 1))
        total_discs = max(1, int(album.medium_count or 1))
        track_total = len(album.tracks) if album.tracks else 0
        meta = track_meta_for(album, track_number)
        if meta is not None:
            if meta.title:
                track_title = meta.title
            if meta.artist:
                track_artist = meta.artist
        else:
            track_artist = album_artist

    # Multi-disc → CD1 / CD2 / … subfolder; single-disc → omitted path part.
    disc_folder = f'CD{disc}' if total_discs > 1 else ''
    # Filenames always use per-disc track numbers (01, 02, …).
    track_padded = f'{track_number:02d}'
    disc_prefix = ''
    disc_track = track_padded

    # Filenames follow the same artist / title layout the tags use.
    display_album_artist = format_artists(album_artist, style)
    display_track_artist = format_artists(track_artist, style)
    display_title = track_title
    if style == ARTIST_STYLE_FEAT_TITLE:
        display_title = title_with_feat(track_title, track_artist)

    safe_artist = sanitize_component(display_album_artist)
    safe_album = sanitize_component(album_title)
    return {
        'album_artist': safe_artist,
        'albumartist': safe_artist,  # Alias of album_artist
        'album': safe_album,
        'year': sanitize_component(year, fallback=''),
        'date': sanitize_component(date, fallback=''),
        # (YYYY-MM-DD) - Album when a date is known; otherwise just the album.
        'dated_album': sanitize_component(f'({date}) - {album_title}' if date else album_title),
        'genre': sanitize_component(genre or 'Unknown Genre'),
        'label': sanitize_component(label, fallback='') if label else '',
        'track': track_number,
        'track_total': track_total,
        'title': sanitize_component(display_title),
        'artist': sanitize_component(display_track_artist),
        'disc': disc,
        'totaldiscs': total_discs,
        'disc_prefix': disc_prefix,
        'disc_track': disc_track,
        'disc_folder': sanitize_component(disc_folder, fallback='') if disc_folder else '',
    }


def unique_output_path(path: Path) -> Path:
    """Return *path*, or ``stem (N).ext`` when that file already exists."""
    if not path.exists():
        return path
    parent = path.parent
    stem = path.stem
    suffix = path.suffix
    n = 2
    while True:
        candidate = parent / f'{stem} ({n}){suffix}'
        if not candidate.exists():
            return candidate
        n += 1
        if n > 10_000:
            return parent / f'{stem} ({n}){suffix}'


def build_output_paths(
    *,
    base_dir: Path,
    album_folder_template: str,
    filename_template: str,
    album: AlbumMetadata | None,
    track_number: int,
    extension: str,
    artist_style: str | None = DEFAULT_ARTIST_STYLE,
    claimed: set[Path] | None = None,
) -> tuple[Path, Path]:
    """Return ``(album_dir, file_path)`` for one track."""
    values = template_values(
        album=album,
        track_number=track_number,
        artist_style=artist_style,
    )

    folder_rel = format_template(album_folder_template, values)
    # Split folder template into path parts and sanitize each.
    # Never honor absolute templates — always stay under base_dir.
    parts = []
    for p in Path(folder_rel).parts:
        if p in ('', '.', '..', '/'):
            continue
        cleaned = sanitize_component(p, fallback='')
        if cleaned:
            parts.append(cleaned)
    base = base_dir.expanduser()
    album_dir = base.joinpath(*parts) if parts else base
    # Defense in depth: refuse path escape if templates ever misbehave.
    album_dir = ensure_path_under(base, album_dir)

    file_stem = format_template(filename_template, values)
    file_stem = sanitize_component(file_stem, fallback=f'{track_number:02d}')
    if not extension.startswith('.'):
        extension = f'.{extension}'
    file_path = album_dir / f'{file_stem}{extension}'
    ensure_path_under(base, file_path)
    if claimed is not None:
        file_path = claim_output_path(file_path, claimed)
    return album_dir, file_path
