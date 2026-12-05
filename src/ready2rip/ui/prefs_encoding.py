# SPDX-License-Identifier: GPL-3.0-or-later
"""Encoding preference rows for the main window."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gtk

from ready2rip.settings import (
    ALSO_ENCODERS,
    ALSO_FOLDER_LAYOUTS,
    ENCODERS,
    normalize_also_encode_folder,
    normalize_also_encode_format,
)

# Empty on purpose: the row title says enough. Copy Image still sets a
# temporary subtitle explaining why the row is unavailable.
ADDITIONAL_FORMAT_SUBTITLE = ''
ADDITIONAL_FORMAT_TOOLTIP = 'Encode a second, smaller copy from the same rip'

if TYPE_CHECKING:
    from ready2rip.window import Ready2RipWindow


def build_encoding_settings(window: Ready2RipWindow, settings: Any, ids: list[str]) -> None:
    """Populate the Format group (primary encode + optional Additional Format)."""
    window._encoder_row = Adw.ComboRow(title='Format')
    window._encoder_row.set_model(Gtk.StringList.new([label for _id, label in ENCODERS]))
    window._select_combo(window._encoder_row, ids, settings.encode_format)
    window._encoder_row.connect('notify::selected', window._on_encoder_changed)
    window._add_pref(window.format_group, window._encoder_row)

    window._quality_row = Adw.ComboRow(title='Quality')
    window._quality_row.connect('notify::selected', window._on_quality_changed)
    window._add_pref(window.format_group, window._quality_row)

    window._also_encode_row = window._make_feature_expander(
        title='Additional Format',
        subtitle=ADDITIONAL_FORMAT_SUBTITLE,
        tooltip=ADDITIONAL_FORMAT_TOOLTIP,
        enabled=bool(settings.also_encode),
        handler=window._on_also_encode_toggled,
    )

    window._also_format_row = Adw.ComboRow(title='Format')
    window._also_format_row.set_tooltip_text('MP3, AAC, Opus, or Ogg Vorbis')
    window._also_format_row.set_model(Gtk.StringList.new([label for _id, label in ALSO_ENCODERS]))
    window._select_combo(
        window._also_format_row,
        window._also_formats,
        normalize_also_encode_format(settings.also_encode_format),
    )
    window._also_format_row.connect('notify::selected', window._on_also_format_changed)
    window._also_encode_row.add_row(window._also_format_row)

    window._also_quality_row = Adw.ComboRow(title='Quality')
    window._also_quality_row.connect('notify::selected', window._on_also_quality_changed)
    window._also_encode_row.add_row(window._also_quality_row)

    window._also_folder_row = Adw.ComboRow(title='Location')
    window._also_folder_row.set_model(
        Gtk.StringList.new([label for _id, label in ALSO_FOLDER_LAYOUTS])
    )
    window._also_folder_row.set_tooltip_text('Where the additional copy is written')
    window._select_combo(
        window._also_folder_row,
        window._also_folders,
        normalize_also_encode_folder(settings.also_encode_folder),
    )
    window._also_folder_row.connect('notify::selected', window._on_also_folder_changed)
    window._also_encode_row.add_row(window._also_folder_row)

    also_dir_default = (settings.also_encode_directory or '').strip()
    window._custom_also_directory = also_dir_default
    # Same pattern as Output Folder: the path is the row subtitle and is picked
    # with Gtk.FileDialog (portal-aware); no free-text path entry. Empty = the
    # primary output folder; reset appears only for a pinned folder.
    row = Adw.ActionRow(title='Folder')
    row.set_use_markup(False)  # paths may contain & or <
    row.add_css_class('property')
    reset = Gtk.Button(icon_name='edit-undo-symbolic')
    reset.set_tooltip_text('Use Output Folder')
    reset.update_property([Gtk.AccessibleProperty.LABEL], ['Use Output Folder'])
    reset.add_css_class('flat')
    reset.set_valign(Gtk.Align.CENTER)
    reset.connect('clicked', window._on_reset_also_directory)
    window._also_directory_reset_button = reset
    row.add_suffix(reset)
    browse = window._folder_browse_button(window._on_choose_also_directory)
    browse.update_property([Gtk.AccessibleProperty.LABEL], ['Choose Additional Format Folder'])
    row.add_suffix(browse)
    row.set_activatable_widget(browse)
    window._also_directory_row = row
    window._refresh_also_directory_row()
    window._also_encode_row.add_row(row)

    window._add_pref(window.format_group, window._also_encode_row)
    window._sync_encoding_ui()
