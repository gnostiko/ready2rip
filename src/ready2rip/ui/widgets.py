# SPDX-License-Identifier: GPL-3.0-or-later
"""Small widget helpers with fallbacks for libadwaita 1.5."""

from __future__ import annotations

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gtk


def loading_spinner(**kwargs) -> Gtk.Widget:
    """Adw.Spinner (libadwaita 1.6+) or a spinning Gtk.Spinner on 1.5."""
    if hasattr(Adw, 'Spinner'):
        return Adw.Spinner(**kwargs)
    spinner = Gtk.Spinner(**kwargs)
    spinner.set_spinning(True)
    return spinner
