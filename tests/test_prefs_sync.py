# SPDX-License-Identifier: GPL-3.0-or-later
"""Preference widgets refresh from a settings snapshot."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

gi = pytest.importorskip('gi')
gi.require_version('Gtk', '4.0')

from ready2rip.settings import ENCODERS
from ready2rip.ui.prefs_sync import sync_options_from_store


class _Row:
    def __init__(self) -> None:
        self.value = None
        self.active = None
        self.blocked = 0

    def handler_block_by_func(self, _handler) -> None:
        self.blocked += 1

    def handler_unblock_by_func(self, _handler) -> None:
        self.blocked -= 1

    def set_value(self, value) -> None:
        self.value = value

    def set_active(self, active) -> None:
        self.active = bool(active)


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        existing_files='overwrite',
        encode_format='flac',
        also_encode=False,
        also_encode_format='mp3',
        also_encode_folder='format_subdir',
        also_encode_directory='',
        drive_sample_offset=6,
        rip_mode='archival',
        rip_htoa=False,
        rip_data_tracks=False,
        copy_image=False,
        verify_accuraterip=True,
        always_test_and_copy=False,
        stop_on_failed_track=False,
        recovery_track_timeout_minutes=20,
        write_rip_log=True,
        write_cue_file=True,
        auto_rip=False,
        auto_eject=True,
        show_post_rip_summary=True,
        use_musicbrainz=True,
        auto_lookup_metadata=True,
        tag_detail='standard',
        artist_style='album',
        apply_replaygain=True,
        add_ripper_tag=True,
        write_sort_names=False,
        fetch_lyrics=True,
        lyrics_save_mode='tags',
        embed_artwork=True,
        embed_artwork_lossless=False,
        fetch_artwork=True,
        artwork_source_caa=True,
        artwork_source_itunes=False,
        artwork_max_size=500,
        artwork_max_size_lossless=0,
        device='/dev/sr0',
    )


def test_sync_options_from_store_applies_snapshot() -> None:
    settings = _settings()
    selected: list[tuple[str, object]] = []
    prefs = SimpleNamespace(
        _existing_files=['ask', 'overwrite'],
        _also_formats=['mp3', 'opus'],
        _also_folders=['format_subdir', 'same_folder'],
        _rip_modes=['archival', 'recovery', 'burst'],
        _recovery_timeout_values=[10, 20, 30, 0],
        _tag_details=['standard', 'complete'],
        _artist_styles=['album', 'track'],
        _lyrics_save_modes=['tags', 'sidecar'],
        _art_size_values_lossy=[0, 500],
        _art_size_values_lossless=[0, 500],
        _quality_kind='flac',
        _also_quality_kind='mp3',
        _custom_also_directory='',
        _refresh_output_row=lambda: None,
        _refresh_also_directory_row=lambda: None,
        _sync_encoding_ui=lambda: None,
        _sync_rip_mode_sensitivity=lambda _mode: None,
        update_calibration_row=lambda: None,
        refresh_drive_picker=lambda: None,
        set_feature_expander=lambda _row, _on: None,
        select_combo=lambda _row, _ids, value: selected.append((str(value), value)),
        _select_art_size_row=lambda *_a, **_k: None,
    )
    for name in (
        '_existing_files_row',
        '_encoder_row',
        '_quality_row',
        '_also_encode_row',
        '_also_format_row',
        '_also_quality_row',
        '_also_folder_row',
        '_offset_row',
        '_rip_mode_row',
        '_htoa_row',
        '_data_tracks_row',
        '_copy_image_row',
        '_ar_row',
        '_always_test_and_copy_row',
        '_stop_on_failed_track_row',
        '_recovery_timeout_row',
        '_log_row',
        '_cue_row',
        '_auto_rip_row',
        '_auto_eject_row',
        '_post_rip_summary_row',
        '_mb_row',
        '_auto_lookup_row',
        '_tag_detail_row',
        '_artist_style_row',
        '_rg_row',
        '_ripper_tag_row',
        '_write_sort_names_row',
        '_fetch_lyrics_row',
        '_lyrics_mode_row',
        '_embed_lossy_row',
        '_embed_lossless_row',
        '_fetch_art_row',
        '_art_itunes_row',
        '_art_caa_row',
        '_art_size_lossy_row',
        '_art_size_lossless_row',
    ):
        setattr(prefs, name, _Row())
    for handler in (
        '_on_existing_files_changed',
        '_on_encoder_changed',
        '_on_quality_changed',
        '_on_also_encode_toggled',
        '_on_also_format_changed',
        '_on_also_quality_changed',
        '_on_also_folder_changed',
        '_on_offset_changed',
        '_on_rip_mode_changed',
        '_on_bound_switch_toggled',
        '_on_copy_image_toggled',
        '_on_ar_toggled',
        '_on_recovery_timeout_changed',
        '_on_auto_rip_toggled',
        '_on_mb_toggled',
        '_on_tag_detail_changed',
        '_on_artist_style_changed',
        '_on_fetch_lyrics_toggled',
        '_on_lyrics_mode_changed',
        '_on_embed_lossy_toggled',
        '_on_embed_lossless_toggled',
        '_on_fetch_art_toggled',
        '_on_art_itunes_toggled',
        '_on_art_caa_toggled',
        '_on_art_size_lossy_changed',
        '_on_art_size_lossless_changed',
    ):
        setattr(prefs, handler, lambda *_a: None)

    devices: list[str] = []
    window = SimpleNamespace(
        prefs=prefs,
        store=SimpleNamespace(get=lambda: settings),
        naming_section=SimpleNamespace(load=lambda _settings: None),
        update_overread_row=lambda: None,
        set_device=devices.append,
        artwork=None,
        prepare_embed_artwork=lambda: None,
    )
    sync_options_from_store(window, settings)
    assert prefs._offset_row.value == 6
    assert prefs._auto_eject_row.active is True
    assert prefs._quality_kind is None
    assert devices == ['/dev/sr0']
    assert any(value == 'flac' for _label, value in selected)
    assert ENCODERS
    assert prefs._encoder_row.blocked == 0
