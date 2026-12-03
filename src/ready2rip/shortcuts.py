# SPDX-License-Identifier: GPL-3.0-or-later
"""Keyboard shortcuts overlay (GNOME HIG)."""

from __future__ import annotations

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk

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
    """Show the keyboard shortcuts dialog.

    libadwaita 1.8+: the standard Adw.ShortcutsDialog. Older libadwaita: a small
    Adw.Dialog with the same rows (Gtk.ShortcutsWindow is deprecated in GTK 4.18).
    """
    if hasattr(Adw, 'ShortcutsDialog') and hasattr(Adw, 'ShortcutsSection'):
        try:
            _adw_shortcuts_dialog().present(parent)
            return
        except Exception:
            pass
    _fallback_shortcuts_dialog().present(parent)


def _adw_shortcuts_dialog() -> Adw.Dialog:
    dialog = Adw.ShortcutsDialog()
    for title, rows in _GROUPS:
        section = Adw.ShortcutsSection(title=title)
        for name, accel in rows:
            section.add(Adw.ShortcutsItem.new(name, accel))
        dialog.add(section)
    return dialog


def _fallback_shortcuts_dialog() -> Adw.Dialog:
    dialog = Adw.Dialog(title='Keyboard Shortcuts')
    dialog.set_content_width(420)
    dialog.set_content_height(560)

    toolbar = Adw.ToolbarView()
    toolbar.add_top_bar(Adw.HeaderBar())

    page = Adw.PreferencesPage()
    for title, rows in _GROUPS:
        group = Adw.PreferencesGroup(title=title)
        for name, accel in rows:
            row = Adw.ActionRow(title=name, activatable=False)
            row.add_suffix(_keycaps(accel))
            group.add(row)
        page.add(group)

    toolbar.set_content(page)
    dialog.set_child(toolbar)
    return dialog


def _keycaps(accel: str) -> Gtk.Widget:
    """Accelerator as keycaps styled like Adwaita's (Gtk.ShortcutLabel is deprecated in GTK 4.18)."""
    ok, key, mods = Gtk.accelerator_parse(accel)
    text = Gtk.accelerator_get_label(key, mods) if ok else accel
    box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
    keys = [k for k in text.split('+') if k] if text != '+' else ['+']
    for i, key_name in enumerate(keys):
        if i:
            box.append(Gtk.Label(label='+', css_classes=['dim-label']))
        box.append(Gtk.Label(label=key_name, css_classes=['card', 'ready2rip-keycap']))
    box.update_property([Gtk.AccessibleProperty.LABEL], [text])
    return box
