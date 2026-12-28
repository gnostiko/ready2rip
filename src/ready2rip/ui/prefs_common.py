# SPDX-License-Identifier: GPL-3.0-or-later
"""Small helpers shared by preference UI modules."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class HelpSection:
    """One titled block of a structured info popover. Strings are N_ marked."""

    title: str
    body: str = ''
    options: tuple[tuple[str, str], ...] = ()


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


def _help_sections_widget(sections: Sequence[HelpSection]) -> Any:
    from gi.repository import GLib, Gtk

    from ready2rip.i18n import _

    def text_label(text: str, css_class: str = '') -> Gtk.Label:
        widget = Gtk.Label(label=_(text), wrap=True, xalign=0.0, max_width_chars=44)
        if css_class:
            widget.add_css_class(css_class)
        return widget

    content = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=18,
        margin_top=12,
        margin_bottom=12,
        margin_start=12,
        margin_end=12,
    )
    for section in sections:
        block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        block.append(text_label(section.title, 'heading'))
        if section.body:
            block.append(text_label(section.body))
        for name, detail in section.options:
            option = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=4, margin_start=12
            )
            title = text_label(name)
            title.set_markup(f'<span weight="semibold">{GLib.markup_escape_text(_(name))}</span>')
            title.add_css_class('help-option-title')
            option.append(title)
            option.append(text_label(detail))
            block.append(option)
        content.append(block)
    scrolled = Gtk.ScrolledWindow(
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        propagate_natural_height=True,
        propagate_natural_width=True,
        max_content_height=520,
    )
    scrolled.set_child(content)
    return scrolled


def info_button(
    display: Any, text: str | Sequence[HelpSection], label: str, *, markup: bool = False
) -> Any:
    """Flat ⓘ MenuButton whose popover shows *text* (group header suffix).

    The hint pattern for preference groups: a group never carries a description
    line; where a hint genuinely helps, this button sits in the group header.
    With *markup*, *text* is Pango markup (option names in <b>).
    A sequence of HelpSection values is laid out with headings and options.
    """
    import gi

    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk

    from ready2rip.icons import apply_icon

    if isinstance(text, str):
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
    else:
        body = _help_sections_widget(text)
    button = Gtk.MenuButton(
        popover=Gtk.Popover(child=body), valign=Gtk.Align.CENTER, tooltip_text=label
    )
    button.add_css_class('flat')
    apply_icon(button, 'info-outline-symbolic', display=display)
    button.update_property([Gtk.AccessibleProperty.LABEL], [label])
    return button
