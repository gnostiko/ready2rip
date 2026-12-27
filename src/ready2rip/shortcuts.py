# SPDX-License-Identifier: GPL-3.0-or-later
"""Keyboard shortcuts overlay (GNOME HIG)."""

from __future__ import annotations

import logging

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk

from ready2rip.i18n import C_, N_, _

log = logging.getLogger(__name__)

_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        N_('General'),
        (
            (N_('Quit'), '<primary>q'),
            (N_('Close Window'), '<primary>w'),
            (N_('Preferences'), '<primary>comma'),
            (N_('Keyboard Shortcuts'), '<primary>question'),
            (N_('Main Menu'), 'F10'),
        ),
    ),
    (
        N_('Disc'),
        (
            (N_('Rip'), '<primary>r'),
            (N_('Find Release'), '<primary>f'),
            (N_('Eject Disc'), '<primary>e'),
            (N_('Select All Tracks'), '<primary>a'),
            (N_('Deselect All Tracks'), '<shift><primary>a'),
        ),
    ),
)


def present_keyboard_shortcuts(parent: Gtk.Window | None) -> None:
    """Show keyboard shortcuts with Adw.ShortcutsDialog."""
    try:
        dialog = _adw_shortcuts_dialog()
        dialog.present(parent)
    except Exception:
        log.exception('Failed to present keyboard shortcuts dialog')


def _shortcuts_sections() -> list[Adw.ShortcutsSection]:
    sections: list[Adw.ShortcutsSection] = []
    for title, rows in _GROUPS:
        section = Adw.ShortcutsSection(title=_(title))
        for name, accel in rows:
            section.add(Adw.ShortcutsItem.new(_shortcut_label(name), accel))
        sections.append(section)
    return sections


def _adw_shortcuts_dialog() -> Adw.ShortcutsDialog:
    dialog = Adw.ShortcutsDialog()
    for section in _shortcuts_sections():
        dialog.add(section)
    return dialog


def _shortcut_label(name: str) -> str:
    if name == 'Rip':
        # Translators: shortcut label for starting a rip.
        return C_('shortcut', 'Rip')
    if name == 'Quit':
        # Translators: shortcut label for quitting the application.
        return C_('shortcut', 'Quit')
    return _(name)
