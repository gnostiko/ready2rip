# SPDX-License-Identifier: GPL-3.0-or-later
"""Drive preference rows for the Preferences dialog."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import gi

from ready2rip.i18n import _

gi.require_version('Adw', '1')
from gi.repository import Adw

if TYPE_CHECKING:
    from ready2rip.ui.prefs_controller import PreferencesController


def build_drive_settings(prefs: PreferencesController, settings: Any) -> None:
    """Populate device group: picker, calibration, overread status."""
    window = prefs.window
    prefs._drive_combo_handler = None
    prefs._device_row = None
    prefs.refresh_drive_picker()
    prefs.build_calibration_row()
    prefs._overread_row = Adw.ActionRow(title=_('Overread'))
    prefs.add_pref(window.device_group, prefs._overread_row)
    window.update_overread_row()


def drive_picker_kind(count: int) -> str:
    if count <= 0:
        return 'none'
    if count == 1:
        return 'one'
    return 'many'
