# SPDX-License-Identifier: GPL-3.0-or-later
"""Small helpers shared by preference UI modules."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any


@contextmanager
def block_handlers(pairs: list[tuple[Any, Callable[..., Any]]]) -> Iterator[None]:
    """Temporarily block GTK signal handlers on *(widget, handler)* pairs."""
    for widget, handler in pairs:
        widget.handler_block_by_func(handler)
    try:
        yield
    finally:
        for widget, handler in pairs:
            widget.handler_unblock_by_func(handler)


def info_button(display: Any, text: str, label: str, *, markup: bool = False) -> Any:
    """Flat ⓘ MenuButton whose popover shows *text* (group header suffix).

    The hint pattern for preference groups: a group never carries a description
    line; where a hint genuinely helps, this button sits in the group header.
    With *markup*, *text* is Pango markup (option names in <b>).
    """
    import gi

    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk

    from ready2rip.icons import apply_icon

    body = Gtk.Label(
        label=text,
        use_markup=markup,
        wrap=True,
        xalign=0.0,
        max_width_chars=42,
        margin_top=12,
        margin_bottom=12,
        margin_start=12,
        margin_end=12,
    )
    button = Gtk.MenuButton(
        popover=Gtk.Popover(child=body), valign=Gtk.Align.CENTER, tooltip_text=label
    )
    button.add_css_class('flat')
    apply_icon(button, 'info-outline-symbolic', display=display)
    button.update_property([Gtk.AccessibleProperty.LABEL], [label])
    return button
