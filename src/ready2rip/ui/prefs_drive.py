# SPDX-License-Identifier: GPL-3.0-or-later
"""Drive preference rows for the Preferences dialog."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Adw', '1')
from gi.repository import Adw

if TYPE_CHECKING:
    from ready2rip.ui.prefs_controller import PreferencesController


def build_drive_settings(prefs: PreferencesController, settings: Any) -> None:
    """Populate device group: path, calibration, overread status."""
    window = prefs.window
    prefs._device_row = Adw.EntryRow(title='Device')
    prefs._device_row.set_text(settings.device or '/dev/sr0')
    prefs._device_row.set_tooltip_text('Optical drive path (for example /dev/sr0)')
    prefs._device_row.connect('changed', prefs._on_device_path_changed)
    prefs.add_pref(window.device_group, prefs._device_row)
    prefs.build_calibration_row()
    prefs._overread_row = Adw.ActionRow(title='Overread')
    prefs.add_pref(window.device_group, prefs._overread_row)
    window.update_overread_row()
