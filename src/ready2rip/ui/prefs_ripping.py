# SPDX-License-Identifier: GPL-3.0-or-later
"""Ripping / verify preference rows for the main window."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gtk

from ready2rip.settings_defs import RIP_MODES, normalize_rip_mode
from ready2rip.ui.prefs_common import info_button

if TYPE_CHECKING:
    from ready2rip.window import Ready2RipWindow

# Each option is described once, in its group's header ⓘ popover: no row
# tooltips or subtitles, and never a group description.
VERIFY_HELP = (
    '<b>Rip Mode</b>\n'
    'Secure reads each track twice to confirm it; Normal reads once and repairs '
    'errors; Burst is the fastest and never reaches Secure OK.\n\n'
    '<b>AccurateRip</b>\n'
    'Checks each track against the AccurateRip database.\n\n'
    '<b>Burst Fallback</b>\n'
    'Allows one burst re-read after Secure retries fail. Secure mode only.'
)
EXTRAS_HELP = (
    '<b>Copy Image</b>\n'
    'Writes one continuous disc image instead of per-track files.\n\n'
    '<b>Hidden Track (HTOA)</b>\n'
    'Saves audible audio before track 1 as track 00.\n\n'
    '<b>Data Tracks</b>\n'
    'Saves data tracks on mixed-mode discs as raw .bin files.\n\n'
    '<b>Write Log</b>\n'
    'Saves a rip log in the album folder.\n\n'
    '<b>Write CUE Sheet</b>\n'
    'Writes a .cue sheet next to the ripped files.'
)


def build_ripping_settings(window: Ready2RipWindow, settings: Any) -> None:
    """Populate verify / extras / automation groups on *window*."""
    mode = normalize_rip_mode(settings.rip_mode)
    window._rip_modes = [mid for mid, _label in RIP_MODES]
    window._rip_mode_row = Adw.ComboRow(title='Rip Mode')
    window._rip_mode_row.set_model(Gtk.StringList.new([label for _mid, label in RIP_MODES]))
    window._select_combo(window._rip_mode_row, window._rip_modes, mode)
    window._rip_mode_row.connect('notify::selected', window._on_rip_mode_changed)
    window._add_pref(window.verify_group, window._rip_mode_row)

    display = window.get_display()
    window.verify_group.set_header_suffix(
        info_button(display, VERIFY_HELP, 'About Verify', markup=True)
    )
    window.extras_group.set_header_suffix(
        info_button(display, EXTRAS_HELP, 'About Extras', markup=True)
    )

    switches: list[tuple[str, Adw.PreferencesGroup, str, bool, object]] = [
        (
            '_ar_row',
            window.verify_group,
            'AccurateRip',
            settings.verify_accuraterip,
            window._on_ar_toggled,
        ),
        (
            '_burst_row',
            window.verify_group,
            'Burst Fallback',
            settings.burst_fallback,
            window._on_burst_toggled,
        ),
        (
            '_copy_image_row',
            window.extras_group,
            'Copy Image',
            settings.copy_image,
            window._on_copy_image_toggled,
        ),
        (
            '_htoa_row',
            window.extras_group,
            'Hidden Track (HTOA)',
            settings.rip_htoa,
            window._on_htoa_toggled,
        ),
        (
            '_data_tracks_row',
            window.extras_group,
            'Data Tracks',
            settings.rip_data_tracks,
            window._on_data_tracks_toggled,
        ),
        (
            '_log_row',
            window.extras_group,
            'Write Log',
            settings.write_rip_log,
            window._on_log_toggled,
        ),
        (
            '_cue_row',
            window.extras_group,
            'Write CUE Sheet',
            settings.write_cue_file,
            window._on_cue_toggled,
        ),
        (
            '_auto_rip_row',
            window.automation_group,
            'Auto-Rip',
            settings.auto_rip,
            window._on_auto_rip_toggled,
        ),
        (
            '_auto_eject_row',
            window.automation_group,
            'Auto-Eject',
            settings.auto_eject,
            window._on_auto_eject_toggled,
        ),
    ]
    for attr, group, title, active, handler in switches:
        row = window._make_switch_row(title=title, active=active, handler=handler)
        setattr(window, attr, row)
        window._add_pref(group, row)
    window._sync_rip_mode_sensitivity(mode)
