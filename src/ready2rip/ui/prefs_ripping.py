# SPDX-License-Identifier: GPL-3.0-or-later
"""Ripping / verify preference rows for the Preferences dialog."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gtk

from ready2rip.i18n import N_, _
from ready2rip.settings_defs import RIP_MODES, fast_first_pass_shown, normalize_rip_mode
from ready2rip.ui.prefs_common import info_button

if TYPE_CHECKING:
    from ready2rip.ui.prefs_controller import PreferencesController

# Each option is described once, in its group's header ⓘ popover: no row
# tooltips or subtitles, and never a group description.
VERIFY_HELP = N_(
    '<b>Rip Mode</b>\n'
    'Secure reads each track twice to confirm it. '
    'Burst is the fastest and never reaches Secure OK.\n\n'
    '<b>AccurateRip</b>\n'
    'Checks each track against the AccurateRip database.\n\n'
    '<b>Fast First Pass</b>\n'
    'Accepts a single fast read when AccurateRip verifies the track. '
    'Secure mode with AccurateRip enabled.\n\n'
    '<b>Salvage Failed Tracks</b>\n'
    'Allows one fast read if Secure retries fail. Secure mode only.'
)
EXTRAS_HELP = N_(
    '<b>Copy Image</b>\n'
    'Writes one continuous disc image instead of per-track files.\n\n'
    '<b>Hidden Track</b>\n'
    'Saves audible audio before track 1 as track 00 (HTOA).\n\n'
    '<b>Data Tracks</b>\n'
    'Saves data tracks on mixed-mode discs as raw .bin files.\n\n'
    '<b>Write Log</b>\n'
    'Saves a rip log in the album folder.\n\n'
    '<b>Write CUE Sheet</b>\n'
    'Writes a .cue sheet next to the ripped files.'
)


def build_ripping_settings(prefs: PreferencesController, settings: Any) -> None:
    """Populate verify / extras / automation groups on *prefs*."""
    window = prefs.window
    mode = normalize_rip_mode(settings.rip_mode)
    prefs._rip_modes = [mid for mid, _label in RIP_MODES]
    prefs._rip_mode_row = Adw.ComboRow(title=_('Rip Mode'))
    prefs._rip_mode_row.set_model(Gtk.StringList.new([_(label) for _mid, label in RIP_MODES]))
    prefs.select_combo(prefs._rip_mode_row, prefs._rip_modes, mode)
    prefs._rip_mode_row.connect('notify::selected', prefs._on_rip_mode_changed)
    prefs.add_pref(window.verify_group, prefs._rip_mode_row)

    prefs._ar_row = prefs.make_switch_row(
        title=_('AccurateRip'),
        active=settings.verify_accuraterip,
        handler=prefs._on_ar_toggled,
    )
    prefs.add_pref(window.verify_group, prefs._ar_row)

    prefs._fast_first_pass_row = prefs.make_switch_row(
        title=_('Fast First Pass'),
        active=bool(getattr(settings, 'adaptive_secure', True)),
        handler=prefs._on_adaptive_secure_toggled,
    )
    prefs._fast_first_pass_row.set_visible(
        fast_first_pass_shown(mode, bool(settings.verify_accuraterip))
    )
    prefs.add_pref(window.verify_group, prefs._fast_first_pass_row)

    prefs._burst_row = prefs.make_switch_row(
        title=_('Salvage Failed Tracks'),
        active=settings.burst_fallback,
        store_key='burst_fallback',
    )
    prefs._burst_row.set_visible(mode == 'archival')
    prefs.add_pref(window.verify_group, prefs._burst_row)

    display = window.get_display()
    window.verify_group.set_header_suffix(
        info_button(display, _(VERIFY_HELP), _('About Extraction'), markup=True)
    )
    window.extras_group.set_header_suffix(
        info_button(display, _(EXTRAS_HELP), _('About Extras'), markup=True)
    )

    # (attr, group, title, active, store_key or None, custom_handler or None)
    switches: list[tuple[str, Adw.PreferencesGroup, str, bool, str | None, object | None]] = [
        (
            '_copy_image_row',
            window.extras_group,
            _('Copy Image'),
            settings.copy_image,
            None,
            prefs._on_copy_image_toggled,
        ),
        (
            '_htoa_row',
            window.extras_group,
            _('Hidden Track'),
            settings.rip_htoa,
            'rip_htoa',
            None,
        ),
        (
            '_data_tracks_row',
            window.extras_group,
            _('Data Tracks'),
            settings.rip_data_tracks,
            'rip_data_tracks',
            None,
        ),
        (
            '_log_row',
            window.extras_group,
            _('Write Log'),
            settings.write_rip_log,
            'write_rip_log',
            None,
        ),
        (
            '_cue_row',
            window.extras_group,
            _('Write CUE Sheet'),
            settings.write_cue_file,
            'write_cue_file',
            None,
        ),
        (
            '_auto_rip_row',
            window.automation_group,
            _('Auto-Rip'),
            settings.auto_rip,
            None,
            prefs._on_auto_rip_toggled,
        ),
        (
            '_auto_eject_row',
            window.automation_group,
            _('Auto-Eject'),
            settings.auto_eject,
            'auto_eject',
            None,
        ),
        (
            '_post_rip_summary_row',
            window.automation_group,
            _('Show Rip Summary'),
            settings.show_post_rip_summary,
            'show_post_rip_summary',
            None,
        ),
    ]
    for attr, group, title, active, store_key, handler in switches:
        row = prefs.make_switch_row(
            title=title,
            active=active,
            store_key=store_key,
            handler=handler,
        )
        setattr(prefs, attr, row)
        prefs.add_pref(group, row)
    prefs._sync_rip_mode_sensitivity(mode)
