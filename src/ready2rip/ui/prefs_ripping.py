# SPDX-License-Identifier: GPL-3.0-or-later
"""Ripping / verify preference rows for the Preferences dialog."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gtk

from ready2rip.i18n import N_, _
from ready2rip.settings_defs import (
    RECOVERY_TIMEOUT_MINUTES,
    RIP_MODES,
    normalize_recovery_timeout_minutes,
    normalize_rip_mode,
)
from ready2rip.ui.prefs_common import HelpSection, info_button

if TYPE_CHECKING:
    from ready2rip.ui.prefs_controller import PreferencesController

# Each option is described once, in its group's header info popover: no row
# tooltips, no row subtitles, and never a group description.
VERIFY_HELP = (
    HelpSection(
        N_('Ripping Mode'),
        options=(
            (
                N_('Secure'),
                N_(
                    'Keeps one fast read when AccurateRip confirms it. Otherwise reads '
                    'the track twice, compares the results, and repairs damaged sections.'
                ),
            ),
            (
                N_('Recovery'),
                N_(
                    'For damaged discs. Reads each track once with error correction and '
                    'skips unreadable spots. The rip log marks heavily corrected areas.'
                ),
            ),
            (
                N_('Burst'),
                N_('The fastest mode. Reads each track once without error correction.'),
            ),
        ),
    ),
    HelpSection(N_('AccurateRip'), N_('Checks each track against the AccurateRip database.')),
    HelpSection(
        N_('Always Test & Copy'),
        N_('Reads every track twice, even when AccurateRip matches. Secure mode only.'),
    ),
    HelpSection(
        N_('Stop Disc on Failed Track'),
        N_('Cancels the remaining tracks after any track fails. Secure mode only.'),
    ),
    HelpSection(
        N_('Per-Track Time Limit'),
        N_('How long Recovery may spend on one track. Recovery mode only.'),
    ),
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
    prefs._rip_mode_row = Adw.ComboRow(title=_('Ripping Mode'))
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

    prefs._always_test_and_copy_row = Adw.SwitchRow(
        active=bool(getattr(settings, 'always_test_and_copy', False)),
    )
    # ActionRow titles are Pango markup; disable it before setting a bare &.
    prefs._always_test_and_copy_row.set_use_markup(False)
    prefs._always_test_and_copy_row.set_title(_('Always Test & Copy'))
    prefs._switch_keys[id(prefs._always_test_and_copy_row)] = 'always_test_and_copy'
    prefs._always_test_and_copy_row.connect('notify::active', prefs._on_bound_switch_toggled)
    prefs.add_pref(window.verify_group, prefs._always_test_and_copy_row)

    prefs._stop_on_failed_track_row = prefs.make_switch_row(
        title=_('Stop Disc on Failed Track'),
        active=bool(getattr(settings, 'stop_on_failed_track', False)),
        store_key='stop_on_failed_track',
    )
    prefs.add_pref(window.verify_group, prefs._stop_on_failed_track_row)

    prefs._recovery_timeout_values = [minutes for minutes, _label in RECOVERY_TIMEOUT_MINUTES]
    prefs._recovery_timeout_row = Adw.ComboRow(title=_('Per-Track Time Limit'))
    prefs._recovery_timeout_row.set_model(
        Gtk.StringList.new([_(label) for _minutes, label in RECOVERY_TIMEOUT_MINUTES])
    )
    prefs.select_combo(
        prefs._recovery_timeout_row,
        prefs._recovery_timeout_values,
        normalize_recovery_timeout_minutes(getattr(settings, 'recovery_track_timeout_minutes', 20)),
    )
    prefs._recovery_timeout_row.connect('notify::selected', prefs._on_recovery_timeout_changed)
    prefs.add_pref(window.verify_group, prefs._recovery_timeout_row)

    display = window.get_display()
    window.verify_group.set_header_suffix(info_button(display, VERIFY_HELP, _('About Extraction')))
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
