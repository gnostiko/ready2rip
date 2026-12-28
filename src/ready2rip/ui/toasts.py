# SPDX-License-Identifier: GPL-3.0-or-later
"""Adw.Toast helpers for libadwaita 1.8 and newer."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version('Adw', '1')
gi.require_version('GLib', '2.0')
from gi.repository import Adw, GLib


def make_toast(
    title: str,
    *,
    timeout: int = 3,
    button: str | None = None,
    on_button: Callable[..., object] | None = None,
    high_priority: bool = False,
) -> Adw.Toast:
    """Build a toast from a plain-text title.

    Adw.Toast titles are Pango markup, so ``&``, ``<``, and similar characters
    from album metadata are escaped here. Callers must pass unescaped text.
    Button labels are plain text: Adw.Toast has no mnemonic API, so callers
    must not pass a ``_`` mnemonic in *button*. Timeout ``0`` keeps the toast
    until it is dismissed.
    """
    toast = Adw.Toast(title=GLib.markup_escape_text(title or ''))
    seconds = int(timeout)
    # 0 would mean "never dismiss" in libadwaita.
    toast.set_timeout(0 if seconds <= 0 else max(1, seconds))
    if button:
        toast.set_button_label(button)
        if on_button is not None:
            toast.connect('button-clicked', lambda *_: on_button())
    if high_priority:
        toast.set_priority(Adw.ToastPriority.HIGH)
    return toast
