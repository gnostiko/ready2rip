# SPDX-License-Identifier: GPL-3.0-or-later
"""Edit Cover menu model (shared by the corner button and the context menu)."""

from __future__ import annotations

from gi.repository import Gio

from ready2rip.i18n import N_, _

# Header capitalization for menu items (HIG Writing Style); "…" marks items
# that need more input before they act.
COVER_MENU_ITEMS: tuple[tuple[tuple[str, str], ...], ...] = (
    (
        (N_('_Search Online…'), 'win.cover-search'),
        (N_('_Choose File…'), 'win.cover-choose'),
    ),
    ((N_('_Remove Cover'), 'win.cover-remove'),),
)


def cover_menu_model() -> Gio.Menu:
    menu = Gio.Menu()
    for items in COVER_MENU_ITEMS:
        section = Gio.Menu()
        for label, action in items:
            section.append(_(label), action)
        menu.append_section(None, section)
    return menu
