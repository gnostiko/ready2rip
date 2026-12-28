# SPDX-License-Identifier: GPL-3.0-or-later
"""Adw.Toast titles escape Pango markup from album metadata."""

from __future__ import annotations

import pytest

gi = pytest.importorskip('gi')
gi.require_version('Adw', '1')
gi.require_version('GLib', '2.0')
from gi.repository import GLib

from ready2rip.ui.toasts import make_toast


def test_toast_titles_escape_markup_without_double_escaping() -> None:
    plain = 'Applied “Rock & Roll <Live>”'
    escaped = GLib.markup_escape_text(plain)
    toast = make_toast(plain)
    assert toast.get_title() == escaped
    assert toast.get_title() != plain
    assert '&amp;amp;' not in toast.get_title()
    assert '&amp;lt;' not in toast.get_title()
