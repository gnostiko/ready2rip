# SPDX-License-Identifier: GPL-3.0-or-later
"""Naming templates: insertable items, validation and live preview (gi-free).

The stored settings are plain ``str.format`` templates such as
``{album_artist}/{dated_album}/{disc_folder}`` (see ``ready2rip.paths``). This
module adds what the Preferences UI needs on top of that without changing the
format: human names for each ``{token}``, a validator that explains what is
wrong in plain words, and a preview path built with the real path builder.
"""

from __future__ import annotations

import string
from dataclasses import dataclass
from pathlib import Path

from ready2rip.i18n import N_, _
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.paths import (
    DEFAULT_ARTIST_STYLE,
    build_output_paths,
    template_values,
)

KIND_FOLDER = 'folder'
KIND_FILENAME = 'filename'


@dataclass(frozen=True)
class NamingToken:
    """One entry of the Insert menu: a human name and the text it inserts."""

    label: str
    token: str


# Folder names belong to the whole release, so only release-level items.
FOLDER_TOKENS: tuple[NamingToken, ...] = (
    NamingToken(N_('Album Artist'), '{album_artist}'),
    NamingToken(N_('Album'), '{album}'),
    NamingToken(N_('Date and Album'), '{dated_album}'),
    NamingToken(N_('Year'), '{year}'),
    NamingToken(N_('Date'), '{date}'),
    NamingToken(N_('Genre'), '{genre}'),
    NamingToken(N_('Label'), '{label}'),
    NamingToken(N_('Disc Number'), '{disc}'),
    NamingToken(N_('Total Discs'), '{totaldiscs}'),
    NamingToken(N_('Disc Folder'), '{disc_folder}'),
)
FOLDER_SEPARATOR = NamingToken(N_('New Subfolder'), '/')

FILENAME_TOKENS: tuple[NamingToken, ...] = (
    NamingToken(N_('Track Number'), '{track:02d}'),
    NamingToken(N_('Title'), '{title}'),
    NamingToken(N_('Artist'), '{artist}'),
    NamingToken(N_('Album Artist'), '{album_artist}'),
    NamingToken(N_('Album'), '{album}'),
    NamingToken(N_('Year'), '{year}'),
    NamingToken(N_('Date'), '{date}'),
    NamingToken(N_('Genre'), '{genre}'),
    NamingToken(N_('Disc Number'), '{disc}'),
    NamingToken(N_('Total Discs'), '{totaldiscs}'),
    NamingToken(N_('Track Count'), '{track_total}'),
)

# Names that change from track to track: not allowed in a folder name.
_TRACK_LEVEL = frozenset({'track', 'title', 'artist', 'track_total', 'disc_track', 'disc_prefix'})
# A filename needs at least one of these or tracks would overwrite each other.
_UNIQUE_PER_TRACK = frozenset({'track', 'title', 'disc_track'})

# Release shown in the preview when no disc is loaded.
SAMPLE_ALBUM_TITLE = 'Fortitude'
SAMPLE_ALBUM_ARTIST = 'Gojira'


def sample_album() -> AlbumMetadata:
    return AlbumMetadata(
        title=SAMPLE_ALBUM_TITLE,
        artist=SAMPLE_ALBUM_ARTIST,
        date='2021-04-30',
        genre='Metal',
        label='Roadrunner Records',
        tracks=[
            TrackMetadata(1, 'Amazonia', SAMPLE_ALBUM_ARTIST),
            TrackMetadata(2, 'Another World', SAMPLE_ALBUM_ARTIST),
        ],
    )


def preview_album(album: AlbumMetadata | None) -> AlbumMetadata:
    """The loaded release when it has a title or artist, else a sample."""
    if album is not None and (album.title or album.artist):
        return album
    return sample_album()


def _allowed_names(kind: str) -> frozenset[str]:
    names = set(template_values(album=None, track_number=1))
    if kind == KIND_FOLDER:
        names -= _TRACK_LEVEL
    return frozenset(names)


def validate_template(template: str, kind: str) -> str | None:
    """Plain-words problem with *template*, or None when it is fine.

    The checks mirror what the path builder does, so a template that passes
    here produces the folders and files shown in the preview.
    """
    text = (template or '').strip()
    if not text:
        return _('Enter a template, or insert an item with the + button')
    try:
        parsed = list(string.Formatter().parse(text))
    except ValueError:
        return _('Every { needs a matching }')

    allowed = _allowed_names(kind)
    sample = template_values(album=sample_album(), track_number=1)
    fields: set[str] = set()
    literal = ''
    for lit, field, spec, conversion in parsed:
        literal += lit
        if field is None:
            continue
        if not field or field.isdigit() or '.' in field or '[' in field:
            # Translators: {item} is the unknown template field name.
            return _('“{{{item}}}” isn’t a naming item').format(item=field)
        if field not in sample:
            # Translators: {item} is the unknown template field name.
            return _('Unknown item “{{{item}}}”. Use the + button to insert one').format(item=field)
        if field not in allowed:
            # Translators: {item} is a per-track template field used in a folder name.
            return _(
                '“{{{item}}}” changes for every track, so it can’t be used in a folder name'
            ).format(item=field)
        if conversion not in (None, 's', 'r', 'a'):
            # Translators: {item} is the template field with an unsupported conversion.
            return _('Unsupported conversion in “{{{item}}}”').format(item=field)
        try:
            format(sample[field], spec or '')
        except (ValueError, TypeError):
            # Translators: {spec} is the format specifier; {item} is the template field.
            return _('“{spec}” isn’t a valid format for “{{{item}}}”').format(spec=spec, item=field)
        fields.add(field)

    if kind == KIND_FILENAME:
        if '/' in literal or '\\' in literal:
            return _('A filename can’t contain /. Use the album folder template for subfolders')
        if not fields & _UNIQUE_PER_TRACK:
            return _('Include Track Number or Title so files don’t overwrite each other')
    return None


def preview_paths(
    *,
    folder_template: str,
    filename_template: str,
    album: AlbumMetadata | None,
    extension: str,
    artist_style: str | None = DEFAULT_ARTIST_STYLE,
) -> tuple[str, str]:
    """``(folder, folder/filename)`` for track 1, relative to the output folder."""
    base = Path('/preview')
    album_dir, file_path = build_output_paths(
        base_dir=base,
        album_folder_template=folder_template,
        filename_template=filename_template,
        album=preview_album(album),
        track_number=1,
        extension=extension,
        artist_style=artist_style,
    )
    folder = album_dir.relative_to(base).as_posix()
    return ('' if folder == '.' else folder), file_path.relative_to(base).as_posix()
