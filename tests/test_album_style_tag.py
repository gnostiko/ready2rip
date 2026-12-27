# SPDX-License-Identifier: GPL-3.0-or-later
"""Release Details Style row edits album.style, and the STYLE tag is written."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.tags.writer import TagWriter

_SRC = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip'


def _album() -> AlbumMetadata:
    return AlbumMetadata(
        title='Fortitude',
        artist='Gojira',
        style='Progressive Metal; Groove Metal',
        tracks=[TrackMetadata(number=1, title='Born for One Thing', artist='Gojira')],
    )


def _silence(path: Path, codec: list[str]) -> None:
    if shutil.which('ffmpeg') is None:
        pytest.skip('ffmpeg not available')
    cmd = [
        'ffmpeg', '-hide_banner', '-loglevel', 'error', '-y',
        '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo', '-t', '0.2',
        *codec, str(path),
    ]  # fmt: skip
    if subprocess.run(cmd, check=False).returncode != 0 or not path.exists():
        pytest.skip(f'ffmpeg cannot encode {path.suffix}')


def test_style_row_lives_in_release_details() -> None:
    album_ui = (_SRC / 'ui' / 'album_edit.py').read_text(encoding='utf-8')
    details = (_SRC / 'metadata' / 'release_details.py').read_text(encoding='utf-8')
    assert "Adw.EntryRow(title='Style')" not in album_ui
    assert "TextField('style', N_('Style')" in details
    from ready2rip.metadata.release_details import ALL_TEXT_FIELDS

    # Always shown (STYLE is written regardless of Detailed credits).
    assert 'style' in [f.attr for f in ALL_TEXT_FIELDS]


def test_flac_file_gets_style_tag(tmp_path: Path) -> None:
    mutagen = pytest.importorskip('mutagen.flac')
    path = tmp_path / '01.flac'
    _silence(path, ['-c:a', 'flac'])
    TagWriter().write_album_tags(path, _album(), 1, tag_detail='complete')
    assert mutagen.FLAC(path)['STYLE'] == ['Progressive Metal', 'Groove Metal']


def test_mp3_file_gets_style_txxx(tmp_path: Path) -> None:
    id3 = pytest.importorskip('mutagen.id3')
    path = tmp_path / '01.mp3'
    _silence(path, ['-c:a', 'libmp3lame'])
    TagWriter().write_album_tags(path, _album(), 1, tag_detail='complete')
    frame = id3.ID3(path).getall('TXXX:STYLE')[0]
    assert list(frame.text) == ['Progressive Metal', 'Groove Metal']


def test_m4a_file_gets_style_freeform(tmp_path: Path) -> None:
    mp4 = pytest.importorskip('mutagen.mp4')
    path = tmp_path / '01.m4a'
    _silence(path, ['-c:a', 'aac'])
    TagWriter().write_album_tags(path, _album(), 1, tag_detail='complete')
    values = mp4.MP4(path).tags['----:com.apple.iTunes:STYLE']
    decoded = [bytes(v).decode('utf-8') for v in values]
    assert 'Progressive Metal' in '; '.join(decoded)


def test_style_written_without_detailed_credits(tmp_path: Path) -> None:
    """Style is a genre field now shown in Release Details, so it is always written."""
    mutagen = pytest.importorskip('mutagen.flac')
    path = tmp_path / '01.flac'
    _silence(path, ['-c:a', 'flac'])
    TagWriter().write_album_tags(path, _album(), 1, tag_detail='standard')
    assert mutagen.FLAC(path)['STYLE'] == ['Progressive Metal', 'Groove Metal']


def test_tag_detail_default_standard_for_new_installs() -> None:
    """New installs use Tag Detail Standard: schema + code defaults agree.

    Gi-free: ``settings.py`` imports PyGObject at module level, so this test
    reads the defaults from the schema and source (GitHub's unit job has no gi).
    """
    import xml.etree.ElementTree as ET

    schema = (
        Path(__file__).resolve().parents[1] / 'data' / 'io.github.gnostiko.ready2rip.gschema.xml'
    )
    keys = {k.get('name'): k for k in ET.parse(schema).getroot().iter('key')}
    assert keys['tag-detail'].findtext('default').strip() == "'standard'"
    assert 'rich-credits' in keys  # legacy migration key kept
    settings_src = (_SRC / 'settings.py').read_text(encoding='utf-8')
    assert 'tag_detail: str = DEFAULT_TAG_DETAIL' in settings_src
    assert 'def _load_tag_detail' in settings_src


def test_write_sort_names_default_on_for_new_installs() -> None:
    """Sort Names is on by default: schema + code defaults agree (gi-free)."""
    import xml.etree.ElementTree as ET

    schema = (
        Path(__file__).resolve().parents[1] / 'data' / 'io.github.gnostiko.ready2rip.gschema.xml'
    )
    keys = {k.get('name'): k for k in ET.parse(schema).getroot().iter('key')}
    assert keys['write-sort-names'].findtext('default').strip() == 'true'
    settings_src = (_SRC / 'settings.py').read_text(encoding='utf-8')
    assert 'write_sort_names: bool = True' in settings_src
    assert "'write_sort_names': ('write-sort-names', 'bool')" in settings_src


def test_fresh_store_tag_detail_migration(monkeypatch) -> None:
    gi = pytest.importorskip('gi')
    gi.require_version('Gio', '2.0')
    from gi.repository import Gio

    from ready2rip import settings as settings_mod

    source = settings_mod._schema_source()
    if source is None or source.lookup(settings_mod.SCHEMA_ID, True) is None:
        pytest.skip('schema not available')

    def open_memory():
        backend = Gio.memory_settings_backend_new()
        return Gio.Settings.new_full(source.lookup(settings_mod.SCHEMA_ID, True), backend, None)

    # Fresh install → Standard.
    gs = open_memory()
    monkeypatch.setattr(settings_mod.SettingsStore, '_open_settings', staticmethod(lambda: gs))
    assert settings_mod.SettingsStore().get().tag_detail == 'standard'

    # Existing install (any non-window user value) → Complete.
    gs = open_memory()
    gs.set_boolean('add-ripper-tag', False)
    monkeypatch.setattr(settings_mod.SettingsStore, '_open_settings', staticmethod(lambda: gs))
    assert settings_mod.SettingsStore().get().tag_detail == 'complete'

    # rich-credits user false → Standard (even on an existing install).
    gs = open_memory()
    gs.set_boolean('add-ripper-tag', False)
    gs.set_boolean('rich-credits', False)
    monkeypatch.setattr(settings_mod.SettingsStore, '_open_settings', staticmethod(lambda: gs))
    assert settings_mod.SettingsStore().get().tag_detail == 'standard'

    # Explicit tag-detail wins over migration.
    gs = open_memory()
    gs.set_string('tag-detail', 'complete')
    gs.set_boolean('rich-credits', False)
    monkeypatch.setattr(settings_mod.SettingsStore, '_open_settings', staticmethod(lambda: gs))
    store = settings_mod.SettingsStore()
    assert store.get().tag_detail == 'complete'
    store.update(tag_detail='standard')
    assert store.get().tag_detail == 'standard'


def test_fresh_store_has_write_sort_names_on(monkeypatch) -> None:
    gi = pytest.importorskip('gi')
    gi.require_version('Gio', '2.0')
    from gi.repository import Gio

    from ready2rip import settings as settings_mod

    source = settings_mod._schema_source()
    if source is None or source.lookup(settings_mod.SCHEMA_ID, True) is None:
        pytest.skip('schema not available')
    backend = Gio.memory_settings_backend_new()
    gs = Gio.Settings.new_full(source.lookup(settings_mod.SCHEMA_ID, True), backend, None)
    monkeypatch.setattr(settings_mod.SettingsStore, '_open_settings', staticmethod(lambda: gs))
    store = settings_mod.SettingsStore()
    assert store.get().write_sort_names is True
    store.update(write_sort_names=False)
    assert store.get().write_sort_names is False
    store.update(write_sort_names=True)
    assert store.get().write_sort_names is True
