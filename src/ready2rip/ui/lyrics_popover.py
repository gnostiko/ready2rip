# SPDX-License-Identifier: GPL-3.0-or-later
"""Popover that shows one track's lyrics (opened from the track row)."""

from __future__ import annotations

import gi

gi.require_version('Gtk', '4.0')

from gi.repository import Gtk, Pango

from ready2rip.i18n import _
from ready2rip.metadata.lyrics import LyricsView

# Keep the popover readable on small windows and tall on big ones.
MAX_HEIGHT = 340
MIN_CHARS = 28
TEXT_CHARS = 44


def build_lyrics_popover(view: LyricsView | None, number: int) -> Gtk.Popover:
    """Header (track title + dim Synced/Plain caption) over scrollable text.

    The text is selectable and timestamp-free. The popover closes with Esc or a
    click outside (default autohide) and the scroller takes keyboard focus, so
    the arrow and Page keys scroll without selecting everything.
    """
    popover = Gtk.Popover()
    popover.add_css_class('ready2rip-lyrics-popover')
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    # Vertical inset only on the box. Horizontal inset lives on the header
    # and the text, equally, so an overlay scrollbar can sit in the right
    # padding without making that side look wider than the left.
    box.set_margin_top(12)
    box.set_margin_bottom(12)
    box.set_margin_start(0)
    box.set_margin_end(0)

    if view is None:
        empty = Gtk.Label(label=_('No lyrics'), xalign=0.0)
        empty.add_css_class('dimmed')
        empty.set_margin_start(12)
        empty.set_margin_end(12)
        box.append(empty)
        popover.set_child(box)
        return popover

    header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    header.set_margin_start(12)
    header.set_margin_end(12)
    title = Gtk.Label(label=view.title or _('Track {n}').format(n=f'{number:02d}'), xalign=0.0)
    title.add_css_class('heading')
    title.set_ellipsize(Pango.EllipsizeMode.END)
    title.set_max_width_chars(TEXT_CHARS)
    title.set_selectable(False)
    caption = Gtk.Label(label=view.caption, xalign=0.0)
    caption.add_css_class('caption')
    caption.add_css_class('dimmed')
    header.append(title)
    header.append(caption)
    box.append(header)

    text = Gtk.Label(label=view.text, xalign=0.0, yalign=0.0)
    text.set_wrap(True)
    text.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    text.set_width_chars(MIN_CHARS)
    text.set_max_width_chars(TEXT_CHARS)
    text.set_selectable(True)
    text.set_margin_start(12)
    text.set_margin_end(12)
    text.add_css_class('ready2rip-lyrics-text')

    scroller = Gtk.ScrolledWindow()
    scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroller.set_overlay_scrolling(True)
    scroller.set_propagate_natural_width(True)
    scroller.set_max_content_height(MAX_HEIGHT)
    scroller.set_propagate_natural_height(True)
    scroller.set_child(text)
    box.append(scroller)

    popover.set_child(box)
    popover.update_property(
        [Gtk.AccessibleProperty.LABEL],
        [
            # Translators: {caption} is Synced or Plain; {title} is the track title.
            _('{caption} lyrics: {title}').format(
                caption=view.caption,
                title=view.title or _('Track {n}').format(n=f'{number:02d}'),
            )
        ],
    )

    def _focus_scroller(_popover) -> None:
        text.select_region(0, 0)
        scroller.grab_focus()

    popover.connect('map', _focus_scroller)
    return popover
