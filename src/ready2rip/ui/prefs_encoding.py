# SPDX-License-Identifier: GPL-3.0-or-later
"""Encoding preference rows for the Preferences dialog."""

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
PORTABLE_COPY_SUBTITLE = ''
PORTABLE_COPY_TOOLTIP = 'Encode a second, smaller copy from the same rip'

if TYPE_CHECKING:
    from ready2rip.ui.prefs_controller import PreferencesController


def build_encoding_settings(prefs: PreferencesController, settings: Any, ids: list[str]) -> None:
    """Populate the Format group (Archive Format + optional Portable Copy)."""
    prefs._encoder_row = Adw.ComboRow(title='Archive Format')
    prefs._encoder_row.set_model(Gtk.StringList.new([label for _id, label in ENCODERS]))
    prefs.select_combo(prefs._encoder_row, ids, settings.encode_format)
    prefs._encoder_row.connect('notify::selected', prefs._on_encoder_changed)
    prefs.add_pref(prefs.window.format_group, prefs._encoder_row)

    prefs._quality_row = Adw.ComboRow(title='Quality')
    prefs._quality_row.connect('notify::selected', prefs._on_quality_changed)
    prefs.add_pref(prefs.window.format_group, prefs._quality_row)

    prefs._also_encode_row = prefs.make_feature_expander(
        title='Portable Copy',
        subtitle=PORTABLE_COPY_SUBTITLE,
        tooltip=PORTABLE_COPY_TOOLTIP,
        enabled=bool(settings.also_encode),
        handler=prefs._on_also_encode_toggled,
    )

    prefs._also_format_row = Adw.ComboRow(title='Format')
    prefs._also_format_row.set_tooltip_text('MP3, AAC, Opus, or Ogg Vorbis')
    prefs._also_format_row.set_model(Gtk.StringList.new([label for _id, label in ALSO_ENCODERS]))
    prefs.select_combo(
        prefs._also_format_row,
        prefs._also_formats,
        normalize_also_encode_format(settings.also_encode_format),
    )
    prefs._also_format_row.connect('notify::selected', prefs._on_also_format_changed)
    prefs._also_encode_row.add_row(prefs._also_format_row)

    prefs._also_quality_row = Adw.ComboRow(title='Quality')
    prefs._also_quality_row.connect('notify::selected', prefs._on_also_quality_changed)
    prefs._also_encode_row.add_row(prefs._also_quality_row)

    prefs._also_folder_row = Adw.ComboRow(title='Location')
    prefs._also_folder_row.set_model(
        Gtk.StringList.new([label for _id, label in ALSO_FOLDER_LAYOUTS])
    )
    prefs._also_folder_row.set_tooltip_text('Where the Portable Copy is written')
    prefs.select_combo(
        prefs._also_folder_row,
        prefs._also_folders,
        normalize_also_encode_folder(settings.also_encode_folder),
    )
    prefs._also_folder_row.connect('notify::selected', prefs._on_also_folder_changed)
    prefs._also_encode_row.add_row(prefs._also_folder_row)

    also_dir_default = (settings.also_encode_directory or '').strip()
    prefs._custom_also_directory = also_dir_default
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
    reset.connect('clicked', prefs._on_reset_also_directory)
    prefs._also_directory_reset_button = reset
    row.add_suffix(reset)
    browse = prefs.folder_browse_button(prefs._on_choose_also_directory)
    browse.update_property([Gtk.AccessibleProperty.LABEL], ['Choose Portable Copy Folder'])
    row.add_suffix(browse)
    row.set_activatable_widget(browse)
    prefs._also_directory_row = row
    prefs._refresh_also_directory_row()
    prefs._also_encode_row.add_row(row)

    prefs.add_pref(prefs.window.format_group, prefs._also_encode_row)
    prefs._sync_encoding_ui()
