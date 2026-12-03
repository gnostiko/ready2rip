# SPDX-License-Identifier: GPL-3.0-or-later
"""Adw.Toast helpers that only use APIs present on libadwaita 1.5+."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version('Adw', '1')
from gi.repository import Adw


def make_toast(
    title: str,
    *,
    timeout: int = 3,
    button: str | None = None,
    on_button: Callable[..., object] | None = None,
    high_priority: bool = False,
) -> Adw.Toast:
    """Build a toast. Button labels are plain text: Adw.Toast has no mnemonic API.

    ``set_use_underline`` does not exist on Adw.Toast (any 1.x), so callers
    must not pass a ``_`` mnemonic in *button*.
    """
    toast = Adw.Toast(title=title)
    # 0 would mean "never dismiss" in libadwaita; keep a positive timeout.
    toast.set_timeout(max(1, int(timeout)))
    if button:
        toast.set_button_label(button)
        if on_button is not None:
            toast.connect('button-clicked', lambda *_: on_button())
    if high_priority and hasattr(toast, 'set_priority') and hasattr(Adw, 'ToastPriority'):
        try:
            toast.set_priority(Adw.ToastPriority.HIGH)
        except (AttributeError, TypeError):
            pass
    return toast
