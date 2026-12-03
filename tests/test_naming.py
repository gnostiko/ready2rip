# SPDX-License-Identifier: GPL-3.0-or-later
"""Naming templates: insert items, validation messages, live preview (gi-free)."""

from __future__ import annotations

import pytest

from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.naming import (
    FILENAME_TOKENS,
    FOLDER_SEPARATOR,
    FOLDER_TOKENS,
    KIND_FILENAME,
    KIND_FOLDER,
    preview_album,
    preview_paths,
    sample_album,
    validate_template,
)
from ready2rip.paths import FILENAME_SCHEMES, FOLDER_SCHEMES


def test_every_preset_is_valid() -> None:
    for scheme in FOLDER_SCHEMES:
        if scheme.id != 'custom':
            assert validate_template(scheme.template, KIND_FOLDER) is None, scheme.id
    for scheme in FILENAME_SCHEMES:
        if scheme.id != 'custom':
            assert validate_template(scheme.template, KIND_FILENAME) is None, scheme.id


def test_every_insert_item_is_valid_on_its_own() -> None:
    for item in FOLDER_TOKENS:
        assert validate_template(item.token, KIND_FOLDER) is None, item.label
    assert validate_template(f'{{album}}{FOLDER_SEPARATOR.token}{{year}}', KIND_FOLDER) is None
    for item in FILENAME_TOKENS:
        # Items other than Track Number / Title alone would overwrite files.
        template = f'{{track:02d}} {item.token}'
        assert validate_template(template, KIND_FILENAME) is None, item.label


def test_item_labels_are_unique_and_human() -> None:
    for tokens in (FOLDER_TOKENS, FILENAME_TOKENS):
        labels = [t.label for t in tokens]
        assert len(labels) == len(set(labels))
        assert all('{' not in label and '_' not in label for label in labels)


@pytest.mark.parametrize(
    ('template', 'kind', 'needle'),
    [
        ('', KIND_FOLDER, 'Enter a template'),
        ('   ', KIND_FILENAME, 'Enter a template'),
        ('{album', KIND_FOLDER, 'matching'),
        ('album}', KIND_FOLDER, 'matching'),
        ('{}', KIND_FOLDER, 'naming item'),
        ('{0}', KIND_FOLDER, 'naming item'),
        ('{album.upper}', KIND_FOLDER, 'naming item'),
        ('{titel}', KIND_FILENAME, 'Unknown item'),
        ('{title}', KIND_FOLDER, 'folder'),
        ('{track:abc}', KIND_FILENAME, 'format'),
        ('{track!x}', KIND_FILENAME, 'conversion'),
        ('{artist}', KIND_FILENAME, 'Track Number or Title'),
        ('{album}/{title}', KIND_FILENAME, 'can’t contain /'),
    ],
)
def test_validation_messages(template: str, kind: str, needle: str) -> None:
    message = validate_template(template, kind)
    assert message is not None and needle in message


def test_folder_template_may_nest_and_filename_may_use_format_spec() -> None:
    assert validate_template('{album_artist}/{year}/{album}', KIND_FOLDER) is None
    assert validate_template('{disc}-{track:02d} {title}', KIND_FILENAME) is None


def test_preview_uses_sample_when_no_disc() -> None:
    folder, full = preview_paths(
        folder_template='{album_artist}/{album}',
        filename_template='{track:02d} - {title}',
        album=None,
        extension='.flac',
    )
    assert folder == 'Gojira/Fortitude'
    assert full == 'Gojira/Fortitude/01 - Amazonia.flac'


def test_preview_prefers_loaded_album_and_ignores_empty_one() -> None:
    album = AlbumMetadata(
        title='Bleach',
        artist='Nirvana',
        tracks=[TrackMetadata(1, 'Blew', 'Nirvana')],
    )
    assert preview_album(album) is album
    assert (
        preview_album(AlbumMetadata(title='', artist='', tracks=[])).title == sample_album().title
    )
    _folder, full = preview_paths(
        folder_template='{album_artist}/{album}',
        filename_template='{track:02d} - {title}',
        album=album,
        extension='.opus',
    )
    assert full == 'Nirvana/Bleach/01 - Blew.opus'


def test_preview_sanitizes_like_a_real_rip() -> None:
    album = AlbumMetadata(
        title='AC/DC: Live?', artist='AC/DC', tracks=[TrackMetadata(1, 'A/B', 'AC/DC')]
    )
    folder, full = preview_paths(
        folder_template='{album_artist}/{album}',
        filename_template='{title}',
        album=album,
        extension='.flac',
    )
    assert folder.count('/') == 1 and '?' not in folder and ':' not in folder
    assert full.count('/') == 2


def test_preview_root_folder_is_empty_string() -> None:
    folder, full = preview_paths(
        folder_template='',
        filename_template='{track:02d} {title}',
        album=None,
        extension='.wv',
    )
    assert folder == ''
    assert full.endswith('.wv')
