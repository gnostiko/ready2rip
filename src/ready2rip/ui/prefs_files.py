# SPDX-License-Identifier: GPL-3.0-or-later
"""Destination / naming / maintenance preference rows for the Preferences dialog."""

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
    from ready2rip.ui.prefs_controller import PreferencesController


def build_files_naming_settings(prefs: PreferencesController, settings: Any) -> None:
    """Populate Destination, Naming, and Maintenance groups."""
    # HIG: show the chosen folder as a row subtitle and pick it with the file
    # chooser (portal-aware) instead of a free-text path entry. Empty setting =
    # the Music folder; a reset button appears only for a custom folder.
    prefs._output_row = Adw.ActionRow(title='Output Folder')
    prefs._output_row.set_use_markup(False)  # paths may contain & or <
    prefs._output_row.add_css_class('property')
    reset = Gtk.Button(icon_name='edit-undo-symbolic')
    reset.set_tooltip_text('Use Music Folder')
    reset.update_property([Gtk.AccessibleProperty.LABEL], ['Use Music Folder'])
    reset.add_css_class('flat')
    reset.set_valign(Gtk.Align.CENTER)
    reset.connect('clicked', prefs._on_reset_output_folder)
    prefs._output_reset_button = reset
    prefs._output_row.add_suffix(reset)
    browse = prefs.folder_browse_button(prefs._on_choose_output_folder)
    browse.update_property([Gtk.AccessibleProperty.LABEL], ['Choose Output Folder'])
    prefs._output_row.add_suffix(browse)
    prefs._output_row.set_activatable_widget(browse)
    prefs._refresh_output_row()
    prefs.add_pref(prefs.window.destination_group, prefs._output_row)

    prefs._existing_files = [sid for sid, _label in EXISTING_FILE_POLICIES]
    prefs._existing_files_row = Adw.ComboRow(title='Existing Files')
    prefs._existing_files_row.set_model(
        Gtk.StringList.new([label for _sid, label in EXISTING_FILE_POLICIES])
    )
    prefs._existing_files_row.set_tooltip_text('What to do when an output file already exists')
    prefs.select_combo(
        prefs._existing_files_row,
        prefs._existing_files,
        normalize_existing_files_policy(settings.existing_files),
    )
    prefs._existing_files_row.connect('notify::selected', prefs._on_existing_files_changed)
    prefs.add_pref(prefs.window.destination_group, prefs._existing_files_row)

    from ready2rip.ui.prefs_naming import NamingSection

    prefs.window.naming_section = NamingSection(prefs.window, settings)
