# SPDX-License-Identifier: GPL-3.0-or-later
"""Sync preference widgets from SettingsStore onto PreferencesController rows."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ready2rip.settings import (
    ENCODERS,
    normalize_also_encode_folder,
    normalize_also_encode_format,
    normalize_existing_files_policy,
    normalize_lyrics_save_mode,
    normalize_tag_detail,
)
from ready2rip.settings_defs import normalize_recovery_timeout_minutes, normalize_rip_mode
from ready2rip.tags.artists import normalize_artist_style
from ready2rip.ui.prefs_common import block_handlers

if TYPE_CHECKING:
    from ready2rip.window import Ready2RipWindow

_ENCODER_IDS = tuple(encoder_id for encoder_id, _label in ENCODERS)


@dataclass(frozen=True)
class PrefSyncRow:
    """One preference row: widget kind, store field, and change handler."""

    row_attr: str
    kind: str
    handler_attr: str
    field: str = ''
    options_attr: str = ''
    options: tuple[Any, ...] = ()
    normalizer: Callable[[Any], Any] | None = None
    default: Any = None
    missing_ok: bool = False


# Declarative map of preference rows synced from the settings snapshot.
PREF_SYNC_ROWS: tuple[PrefSyncRow, ...] = (
    PrefSyncRow(
        '_existing_files_row',
        'combo',
        '_on_existing_files_changed',
        field='existing_files',
        options_attr='_existing_files',
        normalizer=normalize_existing_files_policy,
    ),
    PrefSyncRow(
        '_encoder_row',
        'combo',
        '_on_encoder_changed',
        field='encode_format',
        options=_ENCODER_IDS,
    ),
    PrefSyncRow('_quality_row', 'block', '_on_quality_changed'),
    PrefSyncRow(
        '_also_encode_row',
        'expander',
        '_on_also_encode_toggled',
        field='also_encode',
    ),
    PrefSyncRow(
        '_also_format_row',
        'combo',
        '_on_also_format_changed',
        field='also_encode_format',
        options_attr='_also_formats',
        normalizer=normalize_also_encode_format,
    ),
    PrefSyncRow('_also_quality_row', 'block', '_on_also_quality_changed'),
    PrefSyncRow(
        '_also_folder_row',
        'combo',
        '_on_also_folder_changed',
        field='also_encode_folder',
        options_attr='_also_folders',
        normalizer=normalize_also_encode_folder,
    ),
    PrefSyncRow(
        '_offset_row',
        'spin',
        '_on_offset_changed',
        field='drive_sample_offset',
    ),
    PrefSyncRow(
        '_rip_mode_row',
        'combo',
        '_on_rip_mode_changed',
        field='rip_mode',
        options_attr='_rip_modes',
        normalizer=normalize_rip_mode,
    ),
    PrefSyncRow('_htoa_row', 'switch', '_on_bound_switch_toggled', field='rip_htoa'),
    PrefSyncRow(
        '_data_tracks_row',
        'switch',
        '_on_bound_switch_toggled',
        field='rip_data_tracks',
    ),
    PrefSyncRow(
        '_copy_image_row',
        'switch',
        '_on_copy_image_toggled',
        field='copy_image',
    ),
    PrefSyncRow('_ar_row', 'switch', '_on_ar_toggled', field='verify_accuraterip'),
    PrefSyncRow(
        '_always_test_and_copy_row',
        'switch',
        '_on_bound_switch_toggled',
        field='always_test_and_copy',
        default=False,
        missing_ok=True,
    ),
    PrefSyncRow(
        '_stop_on_failed_track_row',
        'switch',
        '_on_bound_switch_toggled',
        field='stop_on_failed_track',
        default=False,
        missing_ok=True,
    ),
    PrefSyncRow(
        '_recovery_timeout_row',
        'combo',
        '_on_recovery_timeout_changed',
        field='recovery_track_timeout_minutes',
        options_attr='_recovery_timeout_values',
        normalizer=normalize_recovery_timeout_minutes,
        default=20,
        missing_ok=True,
    ),
    PrefSyncRow('_log_row', 'switch', '_on_bound_switch_toggled', field='write_rip_log'),
    PrefSyncRow('_cue_row', 'switch', '_on_bound_switch_toggled', field='write_cue_file'),
    PrefSyncRow('_auto_rip_row', 'switch', '_on_auto_rip_toggled', field='auto_rip'),
    PrefSyncRow('_auto_eject_row', 'switch', '_on_bound_switch_toggled', field='auto_eject'),
    PrefSyncRow(
        '_post_rip_summary_row',
        'switch',
        '_on_bound_switch_toggled',
        field='show_post_rip_summary',
    ),
    PrefSyncRow('_mb_row', 'expander', '_on_mb_toggled', field='use_musicbrainz'),
    PrefSyncRow(
        '_auto_lookup_row',
        'switch',
        '_on_bound_switch_toggled',
        field='auto_lookup_metadata',
    ),
    PrefSyncRow(
        '_tag_detail_row',
        'combo',
        '_on_tag_detail_changed',
        field='tag_detail',
        options_attr='_tag_details',
        normalizer=normalize_tag_detail,
    ),
    PrefSyncRow(
        '_artist_style_row',
        'combo',
        '_on_artist_style_changed',
        field='artist_style',
        options_attr='_artist_styles',
        normalizer=normalize_artist_style,
    ),
    PrefSyncRow('_rg_row', 'switch', '_on_bound_switch_toggled', field='apply_replaygain'),
    PrefSyncRow(
        '_ripper_tag_row',
        'switch',
        '_on_bound_switch_toggled',
        field='add_ripper_tag',
    ),
    PrefSyncRow(
        '_write_sort_names_row',
        'switch',
        '_on_bound_switch_toggled',
        field='write_sort_names',
    ),
    PrefSyncRow(
        '_fetch_lyrics_row',
        'expander',
        '_on_fetch_lyrics_toggled',
        field='fetch_lyrics',
    ),
    PrefSyncRow(
        '_lyrics_mode_row',
        'combo',
        '_on_lyrics_mode_changed',
        field='lyrics_save_mode',
        options_attr='_lyrics_save_modes',
        normalizer=normalize_lyrics_save_mode,
    ),
    PrefSyncRow(
        '_embed_lossy_row',
        'expander',
        '_on_embed_lossy_toggled',
        field='embed_artwork',
    ),
    PrefSyncRow(
        '_embed_lossless_row',
        'expander',
        '_on_embed_lossless_toggled',
        field='embed_artwork_lossless',
    ),
    PrefSyncRow(
        '_fetch_art_row',
        'expander',
        '_on_fetch_art_toggled',
        field='fetch_artwork',
    ),
    PrefSyncRow(
        '_art_itunes_row',
        'switch',
        '_on_art_itunes_toggled',
        field='artwork_source_itunes',
    ),
    PrefSyncRow(
        '_art_caa_row',
        'switch',
        '_on_art_caa_toggled',
        field='artwork_source_caa',
    ),
    PrefSyncRow(
        '_art_size_lossy_row',
        'art_size',
        '_on_art_size_lossy_changed',
        field='artwork_max_size',
        options_attr='_art_size_values_lossy',
    ),
    PrefSyncRow(
        '_art_size_lossless_row',
        'art_size',
        '_on_art_size_lossless_changed',
        field='artwork_max_size_lossless',
        options_attr='_art_size_values_lossless',
    ),
)


def _handler_pairs(prefs: Any) -> list[tuple[Any, Callable[..., Any]]]:
    return [
        (getattr(prefs, spec.row_attr), getattr(prefs, spec.handler_attr))
        for spec in PREF_SYNC_ROWS
    ]


def _row_value(settings: Any, spec: PrefSyncRow) -> Any:
    if spec.missing_ok:
        value = getattr(settings, spec.field, spec.default)
    else:
        value = getattr(settings, spec.field)
    if spec.normalizer is not None:
        value = spec.normalizer(value)
    return value


def _apply_pref_row(prefs: Any, settings: Any, spec: PrefSyncRow) -> None:
    if spec.kind == 'block':
        return
    row = getattr(prefs, spec.row_attr)
    value = _row_value(settings, spec)
    if spec.kind == 'switch':
        row.set_active(bool(value))
        return
    if spec.kind == 'expander':
        prefs.set_feature_expander(row, bool(value))
        return
    if spec.kind == 'spin':
        row.set_value(value)
        return
    if spec.kind == 'entry':
        row.set_text('' if value is None else str(value))
        return
    if spec.kind == 'combo':
        options = list(spec.options) if spec.options else getattr(prefs, spec.options_attr)
        prefs.select_combo(row, options, value)
        return
    if spec.kind == 'art_size':
        prefs._select_art_size_row(row, value, values=getattr(prefs, spec.options_attr))
        return
    raise ValueError(f'Unknown preference row kind {spec.kind!r}')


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

    with block_handlers(_handler_pairs(prefs)):
        prefs._refresh_output_row()
        refresh = getattr(prefs, 'refresh_drive_picker', None)
        if callable(refresh):
            refresh()
        window.naming_section.load(settings)
        # Force quality combo to reload from store values.
        prefs._quality_kind = None
        prefs._also_quality_kind = None
        for spec in PREF_SYNC_ROWS:
            _apply_pref_row(prefs, settings, spec)
        also_dir = (settings.also_encode_directory or '').strip()
        prefs._custom_also_directory = also_dir
        # Keep remembered custom path even when Folder ≠ Custom (row is dimmed).
        prefs._refresh_also_directory_row()
        prefs._sync_encoding_ui()
        prefs.update_calibration_row()
        window.update_overread_row()
        prefs._sync_rip_mode_sensitivity(normalize_rip_mode(settings.rip_mode))

    window.set_device(settings.device)
    if window.artwork is not None:
        window.prepare_embed_artwork()
