# SPDX-License-Identifier: GPL-3.0-or-later
"""Phase 5: table-driven settings, artwork splits, RipLog helpers, device helper."""

from __future__ import annotations

from pathlib import Path

import pytest

gi = pytest.importorskip('gi')
gi.require_version('Gio', '2.0')
gi.require_version('GLib', '2.0')

from gi.repository import Gio

import ready2rip.settings as settings_mod
from ready2rip.rip.riplog import RipLog, TrackLogEntry
from ready2rip.settings import SCHEMA_ID, SETTINGS_KEY_MAP, SETTINGS_NORMALIZERS, SettingsStore


def _memory_store(monkeypatch, **values) -> tuple[SettingsStore, Gio.Settings]:
    source = settings_mod._schema_source()
    if source is None or source.lookup(SCHEMA_ID, True) is None:
        pytest.skip('ready2rip GSettings schema not available')
    backend = Gio.memory_settings_backend_new()
    gsettings = Gio.Settings.new_full(source.lookup(SCHEMA_ID, True), backend, None)
    for key, value in values.items():
        if isinstance(value, bool):
            gsettings.set_boolean(key, value)
        elif isinstance(value, int):
            gsettings.set_int(key, value)
        else:
            gsettings.set_string(key, value)
    monkeypatch.setattr(SettingsStore, '_open_settings', staticmethod(lambda: gsettings))
    return SettingsStore(), gsettings


def test_settings_key_map_covers_appsettings_fields() -> None:
    from dataclasses import fields

    from ready2rip.settings import AppSettings

    mapped = set(SETTINGS_KEY_MAP)
    app_fields = {f.name for f in fields(AppSettings)}
    assert mapped == app_fields
    assert 'encode_format' in SETTINGS_NORMALIZERS
    assert 'mp3_quality' in settings_mod._SPECIAL_LOADERS


def test_migrate_repairs_doubled_output_and_logs(monkeypatch, caplog) -> None:
    import logging

    home = str(Path.home()).rstrip('/')
    doubled = f'{home}/ready2rip-phase5-missing{home}/Music'
    store, gsettings = _memory_store(monkeypatch, **{'output-directory': doubled})
    with caplog.at_level(logging.WARNING, logger='ready2rip.settings'):
        snap = store.get()
    fixed = f'{home}/ready2rip-phase5-missing'
    assert snap.output_directory == fixed
    assert gsettings.get_string('output-directory') == fixed
    assert any('Repaired doubled output-directory' in r.message for r in caplog.records)


def test_legacy_normal_rip_mode_upgrades_to_secure(monkeypatch) -> None:
    store, gsettings = _memory_store(
        monkeypatch,
        **{'rip-mode': 'normal', 'burst-mode': False, 'test-and-copy': False},
    )
    snap = store.get()
    assert snap.rip_mode == 'archival'
    assert snap.burst_mode is False
    assert snap.test_and_copy is True
    assert gsettings.get_string('rip-mode') == 'archival'


def test_migrate_aligns_derived_extract_flags(monkeypatch) -> None:
    store, gsettings = _memory_store(
        monkeypatch,
        **{'rip-mode': 'burst', 'burst-mode': False, 'test-and-copy': True},
    )
    snap = store.get()
    assert snap.rip_mode == 'burst'
    assert snap.burst_mode is True
    assert snap.test_and_copy is False
    assert gsettings.get_boolean('burst-mode') is True
    assert gsettings.get_boolean('test-and-copy') is False


def test_artwork_public_imports_from_fetch() -> None:
    from ready2rip.artwork import display, image_ops
    from ready2rip.artwork.fetch import (
        ArtworkFetcher,
        ArtworkImage,
        ArtworkSourceOptions,
        apply_artwork_to_picture,
        blank_cover_texture,
        encode_jpeg_baseline,
        image_size,
    )

    assert ArtworkImage is image_ops.ArtworkImage
    assert ArtworkSourceOptions is image_ops.ArtworkSourceOptions
    assert image_size is image_ops.image_size
    assert encode_jpeg_baseline is image_ops.encode_jpeg_baseline
    assert apply_artwork_to_picture is display.apply_artwork_to_picture
    assert blank_cover_texture is display.blank_cover_texture
    assert ArtworkFetcher is not None


def test_image_size_shared_with_writer() -> None:
    from ready2rip.artwork.image_ops import image_size
    from ready2rip.tags import writer as tags_writer

    assert image_size is tags_writer.image_size
    assert image_size(b'not-an-image') == (0, 0)


def test_riplog_render_pieces() -> None:
    log = RipLog()
    log.device = '/dev/sr0'
    log.drive_model = 'Test Drive'
    log.album = None
    entry = TrackLogEntry(number=1, title='One')
    entry.copy_crc = 'abcd1234'
    entry.status = 'OK'
    log.tracks.append(entry)

    header = '\n'.join(log._render_header())
    settings = '\n'.join(log._render_settings())
    track = '\n'.join(log._render_track(entry))
    full = log.render()

    assert 'Drive: /dev/sr0 (Test Drive)' in header
    assert 'Read:' in settings
    assert 'Track  1' in track
    assert 'Audio CRC ABCD1234' in track
    assert header in full
    assert 'Track  1' in full
    assert 'End of status report' in full


def test_current_device_helper_resolves_fallback_chain() -> None:
    """``_current_device`` resolves settings → instance → default."""
    from ready2rip.window import Ready2RipWindow

    class _Snap:
        def __init__(self, device: str) -> None:
            self.device = device

    class _Store:
        def __init__(self, device: str) -> None:
            self._device = device

        def get(self) -> _Snap:
            return _Snap(self._device)

    class _Stub:
        _current_device = Ready2RipWindow._current_device

        def __init__(self, store_device: str, cached: str) -> None:
            self.store = _Store(store_device)
            self._device = cached

    assert _Stub('/dev/cdrom', '/dev/old')._current_device() == '/dev/cdrom'
    assert _Stub('', '/dev/old')._current_device() == '/dev/old'
    assert _Stub('', '')._current_device() == '/dev/sr0'
