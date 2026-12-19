# SPDX-License-Identifier: GPL-3.0-or-later
"""Keyboard shortcuts overlay (GNOME HIG)."""

from __future__ import annotations

import logging

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk

log = logging.getLogger(__name__)

_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        'General',
        (
            ('Quit', '<primary>q'),
            ('Close Window', '<primary>w'),
            ('Preferences', '<primary>comma'),
            ('Keyboard Shortcuts', '<primary>question'),
            ('Main Menu', 'F10'),
        ),
    ),
    (
        'Disc',
        (
            ('Rip', '<primary>r'),
            ('Find Release', '<primary>f'),
            ('Eject Disc', '<primary>e'),
        ),
    ),
)


def present_keyboard_shortcuts(parent: Gtk.Window | None) -> None:
    """Show the keyboard shortcuts dialog (Adw.ShortcutsDialog, libadwaita 1.8+)."""
    if not (
        hasattr(Adw, 'ShortcutsDialog')
        and hasattr(Adw, 'ShortcutsSection')
        and hasattr(Adw, 'ShortcutsItem')
    ):
        log.warning('Adw.ShortcutsDialog is unavailable; keyboard shortcuts not shown')
        return
    try:
        _adw_shortcuts_dialog().present(parent)
    except Exception:
        log.exception('Failed to present keyboard shortcuts dialog')


def _adw_shortcuts_dialog() -> Adw.Dialog:
    dialog = Adw.ShortcutsDialog()
    for title, rows in _GROUPS:
        section = Adw.ShortcutsSection(title=title)
        for name, accel in rows:
            section.add(Adw.ShortcutsItem.new(name, accel))
        dialog.add(section)
    return dialog
