# SPDX-License-Identifier: GPL-3.0-or-later
"""Destination / naming / maintenance preference rows for the main window."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gtk

from ready2rip.settings import (
    EXISTING_FILE_POLICIES,
    normalize_existing_files_policy,
)

if TYPE_CHECKING:
    from ready2rip.window import Ready2RipWindow


def build_files_naming_settings(window: Ready2RipWindow, settings: Any, default_out: str) -> None:
    """Populate Destination, Naming, and Maintenance groups."""
    # HIG: show the chosen folder as a row subtitle and pick it with the file
    # chooser (portal-aware) instead of a free-text path entry. Empty setting =
    # the Music folder; a reset button appears only for a custom folder.
    window._output_row = Adw.ActionRow(title='Output Folder')
    window._output_row.set_use_markup(False)  # paths may contain & or <
    window._output_row.add_css_class('property')
    reset = Gtk.Button(icon_name='edit-undo-symbolic')
    reset.set_tooltip_text('Use Music Folder')
    reset.update_property([Gtk.AccessibleProperty.LABEL], ['Use Music Folder'])
    reset.add_css_class('flat')
    reset.set_valign(Gtk.Align.CENTER)
    reset.connect('clicked', window._on_reset_output_folder)
    window._output_reset_button = reset
    window._output_row.add_suffix(reset)
    browse = window._folder_browse_button(window._on_choose_output_folder)
    browse.update_property([Gtk.AccessibleProperty.LABEL], ['Choose Output Folder'])
    window._output_row.add_suffix(browse)
    window._output_row.set_activatable_widget(browse)
    window._refresh_output_row()
    window._add_pref(window.destination_group, window._output_row)

    window._existing_files = [sid for sid, _label in EXISTING_FILE_POLICIES]
    window._existing_files_row = Adw.ComboRow(title='Existing Files')
    window._existing_files_row.set_model(
        Gtk.StringList.new([label for _sid, label in EXISTING_FILE_POLICIES])
    )
    window._existing_files_row.set_tooltip_text('What to do when an output file already exists')
    window._select_combo(
        window._existing_files_row,
        window._existing_files,
        normalize_existing_files_policy(settings.existing_files),
    )
    window._existing_files_row.connect('notify::selected', window._on_existing_files_changed)
    window._add_pref(window.destination_group, window._existing_files_row)

    from ready2rip.ui.prefs_naming import NamingSection

    window.naming_section = NamingSection(window, settings)
