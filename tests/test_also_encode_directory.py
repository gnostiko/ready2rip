# SPDX-License-Identifier: GPL-3.0-or-later
"""Lossy (Also encode) custom folder: display, follow-output default, repair."""

from __future__ import annotations

from pathlib import Path

import pytest

gi = pytest.importorskip('gi')
gi.require_version('Gio', '2.0')
gi.require_version('GLib', '2.0')
from gi.repository import Gio

from ready2rip import settings as settings_mod
from ready2rip.settings import (
    SCHEMA_ID,
    SettingsStore,
    also_encode_directory_subtitle,
)

HOME = '/home/u'
_SRC = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip'


def test_subtitle_for_pinned_folder_uses_tilde() -> None:
    assert also_encode_directory_subtitle('/home/u/Lossy', '/home/u/Music', home=HOME) == (
        '~/Lossy',
        True,
    )


def test_subtitle_follows_output_folder_when_empty() -> None:
    subtitle, pinned = also_encode_directory_subtitle('  ', '/home/u/Music/Rips', home=HOME)
    assert pinned is False
    assert subtitle == 'Same as the output folder · ~/Music/Rips'


def test_subtitle_resolves_document_portal_path() -> None:
    doc = '/run/user/1000/doc/ab12cd34/Lossy'
    subtitle, pinned = also_encode_directory_subtitle(
        doc, '/home/u/Music', home=HOME, host_path=lambda _p: '/home/u/NAS/Lossy'
    )
    assert (subtitle, pinned) == ('~/NAS/Lossy', True)


def _memory_store(monkeypatch, **values: str) -> tuple[SettingsStore, Gio.Settings]:
    source = settings_mod._schema_source()
    if source is None or source.lookup(SCHEMA_ID, True) is None:
        pytest.skip('ready2rip GSettings schema not available')
    backend = Gio.memory_settings_backend_new()
    gsettings = Gio.Settings.new_full(source.lookup(SCHEMA_ID, True), backend, None)
    for key, value in values.items():
        gsettings.set_string(key, value)
    monkeypatch.setattr(SettingsStore, '_open_settings', staticmethod(lambda: gsettings))
    return SettingsStore(), gsettings


def test_load_repairs_doubled_also_encode_directory(monkeypatch) -> None:
    home = str(Path.home()).rstrip('/')
    doubled = f'{home}/ready2rip-test-missing/Lossy{home}/Music'
    store, gsettings = _memory_store(monkeypatch, **{'also-encode-directory': doubled})
    fixed = f'{home}/ready2rip-test-missing/Lossy'
    assert store.get().also_encode_directory == fixed
    assert gsettings.get_string('also-encode-directory') == fixed


def test_load_keeps_normal_also_encode_directory(monkeypatch) -> None:
    store, _gs = _memory_store(monkeypatch, **{'also-encode-directory': '/media/disk/Lossy'})
    assert store.get().also_encode_directory == '/media/disk/Lossy'


def test_empty_also_directory_resolves_to_output(monkeypatch) -> None:
    store, _gs = _memory_store(
        monkeypatch, **{'also-encode-directory': '', 'output-directory': '/media/disk/Rips'}
    )
    assert str(store.get().resolved_also_encode_directory()) == '/media/disk/Rips'


def test_also_row_is_a_folder_picker_not_a_text_entry() -> None:
    src = (_SRC / 'ui' / 'prefs_encoding.py').read_text(encoding='utf-8')
    assert "Adw.EntryRow(title='Custom folder')" not in src
    assert "Adw.ActionRow(title=_('Folder'))" in src
    assert "row.add_css_class('property')" in src
    assert 'row.set_activatable_widget(browse)' in src
    win = (_SRC / 'window.py').read_text(encoding='utf-8')
    assert '_on_also_directory_changed' not in win
    prefs = (_SRC / 'ui' / 'prefs_controller.py').read_text(encoding='utf-8')
    assert 'select_folder(' in prefs
    assert '_on_also_directory_changed' not in prefs


def test_quality_row_title_is_codec_aware() -> None:
    from ready2rip.settings_defs import quality_row_title

    assert quality_row_title('flac') == 'Compression'
    assert quality_row_title('wavpack') == 'Compression'
    assert quality_row_title('mp3') == 'Quality'
    assert quality_row_title('aac') == 'Quality'
    assert quality_row_title('opus') == 'Bitrate'
    assert quality_row_title('wav') == 'Quality'  # unused: the row is hidden
    assert quality_row_title('AIFF') == 'Quality'
