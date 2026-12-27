# SPDX-License-Identifier: GPL-3.0-or-later
"""Sync preference widgets from SettingsStore onto PreferencesController rows."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ready2rip.settings import (
    ENCODERS,
    normalize_also_encode_folder,
    normalize_also_encode_format,
    normalize_existing_files_policy,
    normalize_lyrics_save_mode,
    normalize_tag_detail,
)
from ready2rip.tags.artists import normalize_artist_style
from ready2rip.ui.prefs_common import block_handlers

if TYPE_CHECKING:
    from ready2rip.window import Ready2RipWindow


def sync_options_from_store(
    window: Ready2RipWindow,
    settings: Any | None = None,
) -> None:
    """Refresh settings widgets from store (e.g. after Drive setup)."""
    prefs = window.prefs
    if settings is None:
        settings = window.store.get()
    if settings is None:
        return
    ids = [e[0] for e in ENCODERS]

    handlers = [
        (prefs._existing_files_row, prefs._on_existing_files_changed),
        (prefs._encoder_row, prefs._on_encoder_changed),
        (prefs._quality_row, prefs._on_quality_changed),
        (prefs._also_encode_row, prefs._on_also_encode_toggled),
        (prefs._also_format_row, prefs._on_also_format_changed),
        (prefs._also_quality_row, prefs._on_also_quality_changed),
        (prefs._also_folder_row, prefs._on_also_folder_changed),
        (prefs._offset_row, prefs._on_offset_changed),
        (prefs._rip_mode_row, prefs._on_rip_mode_changed),
        (prefs._htoa_row, prefs._on_bound_switch_toggled),
        (prefs._data_tracks_row, prefs._on_bound_switch_toggled),
        (prefs._copy_image_row, prefs._on_copy_image_toggled),
        (prefs._ar_row, prefs._on_ar_toggled),
        (prefs._fast_first_pass_row, prefs._on_adaptive_secure_toggled),
        (prefs._burst_row, prefs._on_bound_switch_toggled),
        (prefs._log_row, prefs._on_bound_switch_toggled),
        (prefs._cue_row, prefs._on_bound_switch_toggled),
        (prefs._auto_rip_row, prefs._on_auto_rip_toggled),
        (prefs._auto_eject_row, prefs._on_bound_switch_toggled),
        (prefs._post_rip_summary_row, prefs._on_bound_switch_toggled),
        (prefs._mb_row, prefs._on_mb_toggled),
        (prefs._auto_lookup_row, prefs._on_bound_switch_toggled),
        (prefs._tag_detail_row, prefs._on_tag_detail_changed),
        (prefs._artist_style_row, prefs._on_artist_style_changed),
        (prefs._rg_row, prefs._on_bound_switch_toggled),
        (prefs._ripper_tag_row, prefs._on_bound_switch_toggled),
        (prefs._write_sort_names_row, prefs._on_bound_switch_toggled),
        (prefs._fetch_lyrics_row, prefs._on_fetch_lyrics_toggled),
        (prefs._lyrics_mode_row, prefs._on_lyrics_mode_changed),
        (prefs._embed_lossy_row, prefs._on_embed_lossy_toggled),
        (prefs._embed_lossless_row, prefs._on_embed_lossless_toggled),
        (prefs._fetch_art_row, prefs._on_fetch_art_toggled),
        (prefs._art_itunes_row, prefs._on_art_itunes_toggled),
        (prefs._art_caa_row, prefs._on_art_caa_toggled),
        (prefs._art_size_lossy_row, prefs._on_art_size_lossy_changed),
        (prefs._art_size_lossless_row, prefs._on_art_size_lossless_changed),
    ]
    with block_handlers(handlers):
        prefs._refresh_output_row()
        prefs.select_combo(
            prefs._existing_files_row,
            prefs._existing_files,
            normalize_existing_files_policy(settings.existing_files),
        )
        refresh = getattr(prefs, 'refresh_drive_picker', None)
        if callable(refresh):
            refresh()
        window.naming_section.load(settings)
        prefs.select_combo(prefs._encoder_row, ids, settings.encode_format)
        # Force quality combo to reload from store values.
        prefs._quality_kind = None
        prefs._also_quality_kind = None
        prefs.set_feature_expander(prefs._also_encode_row, bool(settings.also_encode))
        prefs.select_combo(
            prefs._also_format_row,
            prefs._also_formats,
            normalize_also_encode_format(settings.also_encode_format),
        )
        prefs.select_combo(
            prefs._also_folder_row,
            prefs._also_folders,
            normalize_also_encode_folder(settings.also_encode_folder),
        )
        also_dir = (settings.also_encode_directory or '').strip()
        prefs._custom_also_directory = also_dir
        # Keep remembered custom path even when Folder ≠ Custom (row is dimmed).
        prefs._refresh_also_directory_row()
        prefs._sync_encoding_ui()
        prefs._offset_row.set_value(settings.drive_sample_offset)
        prefs.update_calibration_row()
        window.update_overread_row()
        from ready2rip.settings_defs import normalize_rip_mode

        rip_mode = normalize_rip_mode(settings.rip_mode)
        prefs.select_combo(
            prefs._rip_mode_row,
            prefs._rip_modes,
            rip_mode,
        )
        prefs._htoa_row.set_active(settings.rip_htoa)
        prefs._data_tracks_row.set_active(settings.rip_data_tracks)
        prefs._copy_image_row.set_active(settings.copy_image)
        prefs._ar_row.set_active(settings.verify_accuraterip)
        prefs._fast_first_pass_row.set_active(bool(getattr(settings, 'adaptive_secure', True)))
        prefs._burst_row.set_active(settings.burst_fallback)
        prefs._sync_rip_mode_sensitivity(rip_mode)
        prefs._log_row.set_active(settings.write_rip_log)
        prefs._cue_row.set_active(settings.write_cue_file)
        prefs._auto_rip_row.set_active(settings.auto_rip)
        prefs._auto_eject_row.set_active(settings.auto_eject)
        prefs._post_rip_summary_row.set_active(settings.show_post_rip_summary)
        prefs.set_feature_expander(prefs._mb_row, settings.use_musicbrainz)
        prefs._auto_lookup_row.set_active(settings.auto_lookup_metadata)
        prefs.select_combo(
            prefs._tag_detail_row,
            prefs._tag_details,
            normalize_tag_detail(settings.tag_detail),
        )
        prefs.select_combo(
            prefs._artist_style_row,
            prefs._artist_styles,
            normalize_artist_style(settings.artist_style),
        )
        prefs._rg_row.set_active(settings.apply_replaygain)
        prefs._ripper_tag_row.set_active(settings.add_ripper_tag)
        prefs._write_sort_names_row.set_active(settings.write_sort_names)
        prefs.set_feature_expander(prefs._fetch_lyrics_row, settings.fetch_lyrics)
        prefs.select_combo(
            prefs._lyrics_mode_row,
            prefs._lyrics_save_modes,
            normalize_lyrics_save_mode(settings.lyrics_save_mode),
        )
        prefs.set_feature_expander(prefs._embed_lossy_row, settings.embed_artwork)
        prefs.set_feature_expander(prefs._embed_lossless_row, settings.embed_artwork_lossless)
        prefs.set_feature_expander(prefs._fetch_art_row, settings.fetch_artwork)
        prefs._art_caa_row.set_active(settings.artwork_source_caa)
        prefs._art_itunes_row.set_active(settings.artwork_source_itunes)
        prefs._select_art_size_row(
            prefs._art_size_lossy_row,
            settings.artwork_max_size,
            values=prefs._art_size_values_lossy,
        )
        prefs._select_art_size_row(
            prefs._art_size_lossless_row,
            settings.artwork_max_size_lossless,
            values=prefs._art_size_values_lossless,
        )

    window.set_device(settings.device)
    if window.artwork is not None:
        window.prepare_embed_artwork()
