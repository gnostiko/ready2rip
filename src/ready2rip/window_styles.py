# SPDX-License-Identifier: GPL-3.0-or-later
"""Application CSS for the main window (cover, tracks, progress).

``banner_fill_css`` / ``window_css`` stay gi-free so unit CI can import them.
``install_window_styles`` loads Gtk only when applying CSS to a display.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from gi.repository import Gtk

# Adwaita ease-out cubic.
_EASE = 'cubic-bezier(0.33, 1, 0.68, 1)'


def window_css() -> str:
    """App CSS aligned with Adwaita / GNOME HIG spacing.

    Prefer stock AdwEntryRow and PreferencesGroup metrics for Album.
    Cover size is set via widget size_request, not CSS, so resize does not
    force a stylesheet reload.
    """
    return f"""
.ready2rip-art-group {{
    margin: 0;
}}
.ready2rip-art-group list.boxed-list {{
    background-color: transparent;
    box-shadow: none;
    border-radius: 0;
}}
.ready2rip-art-group row {{
    padding: 0;
    min-height: 0;
    background-color: transparent;
    box-shadow: none;
    border: none;
}}
.ready2rip-art-group row:hover,
.ready2rip-art-group row:active,
.ready2rip-art-group row:selected {{
    background-color: transparent;
    box-shadow: none;
}}

.ready2rip-cover-frame {{
    /* Square art preview (overrides Adwaita .card radius). */
    border-radius: 0;
}}
.ready2rip-cover-frame.ready2rip-cover-empty {{
    background-color: alpha(@window_fg_color, 0.06);
}}
.ready2rip-cover-picture {{
    border-radius: 0;
}}
image.ready2rip-cover-placeholder {{
    color: alpha(@window_fg_color, 0.35);
}}
label.ready2rip-cover-bubble {{
    background-color: alpha(black, 0.55);
    color: white;
    border-radius: 999px;
    padding: 3px 10px;
    min-height: 22px;
}}
.ready2rip-album-locked {{
    /* Keep text readable while ripping; do not grey EntryRows. */
    opacity: 1;
}}
/* Album uses stock AdwEntryRow metrics (header min-height 50px, 12px
   side margins). Avoid compact overrides that fight Adwaita. */

.ready2rip-rip-bar {{
    background-color: @window_bg_color;
    min-height: 48px;
}}

.ready2rip-flash-veil {{
    background-color: @success_bg_color;
    opacity: 0;
    transition: opacity 200ms {_EASE};
}}
.ready2rip-flash-veil.error {{
    background-color: @error_bg_color;
}}
.ready2rip-flash-veil.visible {{
    opacity: 0.34;
}}

button.ready2rip-setup-icon {{
    opacity: 0.55;
}}
button.ready2rip-setup-icon:hover {{
    opacity: 1;
}}

button.ready2rip-cover-button {{
    min-width: 32px;
    min-height: 32px;
    padding: 0;
}}
button.ready2rip-cover-trash,
button.ready2rip-cover-trash:hover,
button.ready2rip-cover-trash:active {{
    background-color: @destructive_bg_color;
    color: @destructive_fg_color;
    border: none;
    box-shadow: none;
}}

/* Match AdwActionRow / AdwEntryRow: 12px side inset, 50px header band. */
.ready2rip-track-row {{
    padding: 0 12px;
    min-height: 50px;
}}
.ready2rip-track-header {{
    opacity: 0.85;
}}
.ready2rip-track-header .ready2rip-track-row {{
    padding: 0 12px;
    min-height: 50px;
}}
.ready2rip-track-lead {{
    min-width: 3.6em;
}}
/* Drop Adwaita check padding so the indicator shares the row text baseline. */
.ready2rip-track-lead checkbutton {{
    margin: 0;
    padding: 0;
    min-height: 0;
    min-width: 0;
}}
.ready2rip-track-text {{
    padding: 0;
}}
.ready2rip-track-num {{
    min-width: 2em;
    font-feature-settings: "tnum";
    opacity: 0.7;
}}
.ready2rip-track-title,
.ready2rip-track-artist,
.ready2rip-track-composer {{
    min-width: 72px;
}}
.ready2rip-track-extras-slot {{
    min-width: 1.5em;
}}
/* Reserve room for the Verify caption and a 16px check/X icon. */
.ready2rip-track-status {{
    min-width: 3.2em;
    min-height: 24px;
}}
.ready2rip-track-status-icon {{
    min-width: 16px;
    min-height: 16px;
}}
.ready2rip-track-status-ok {{
    color: @success_color;
}}
.ready2rip-track-status-error {{
    color: @error_color;
}}
button.ready2rip-track-extras-toggle {{
    padding: 0;
    min-height: 24px;
    min-width: 24px;
}}
.ready2rip-track-credits-panel {{
    padding: 6px 12px 12px 12px;
}}
.ready2rip-track-dur {{
    min-width: 3em;
    font-feature-settings: "tnum";
    opacity: 0.65;
}}
/* Match stock Adwaita entry height used inside EntryRows. */
entry.ready2rip-track-entry {{
    min-height: 34px;
}}
"""


def banner_fill_css(
    fraction: float,
    *,
    rgb: tuple[int, int, int] | None = None,
) -> str:
    """Left-to-right rip banner fill (theme success green or album-art RGB)."""
    selector = '.ready2rip-rip-bar'
    percent = max(0.0, min(100.0, fraction * 100.0))
    if percent <= 0.001:
        return f'{selector} {{ background-image: none; }}'
    soft = min(2.5, max(0.15, percent * 0.35))
    edge = max(0.0, percent - soft)
    if rgb is None:
        solid = 'alpha(@success_bg_color, 0.72)'
        soft_stop = 'alpha(@success_bg_color, 0.28)'
    else:
        r, g, b = (max(0, min(255, int(c))) for c in rgb)
        solid = f'rgba({r}, {g}, {b}, 0.72)'
        soft_stop = f'rgba({r}, {g}, {b}, 0.28)'
    return f"""
{selector} {{
    background-image: linear-gradient(
        to right,
        {solid} 0%,
        {solid} {edge:.2f}%,
        {soft_stop} {percent:.2f}%,
        transparent {percent:.2f}%
    );
}}
"""


_window_provider: Any | None = None


def install_window_styles(display: Gtk.Display) -> Gtk.CssProvider:
    """Install application-priority CSS for *display* (once per process)."""
    global _window_provider
    if _window_provider is not None:
        return _window_provider

    import gi

    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk

    provider = Gtk.CssProvider()
    provider.load_from_string(window_css())
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    _window_provider = provider
    return provider
