# SPDX-License-Identifier: GPL-3.0-or-later
"""Application CSS for the main window (cover, tracks, progress).

``window_css`` / ``progress_value_text`` stay gi-free so unit CI can import them.
``install_window_styles`` loads Gtk only when applying CSS to a display.
The rip progress bar uses stock libadwaita accent fill (``var(--accent-bg-color)``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from gi.repository import Gtk


def window_css() -> str:
    """App CSS aligned with Adwaita / GNOME HIG spacing.

    Prefer stock AdwEntryRow and PreferencesGroup metrics for Album.
    Cover size is set via widget size_request, not CSS, so resize does not
    force a stylesheet reload.

    GTK 4.16 and newer use CSS variables and ``color-mix()``.
    """
    sidebar_bg = 'var(--sidebar-bg-color)'
    sidebar_backdrop = 'var(--sidebar-backdrop-color)'
    empty_cover = 'color-mix(in srgb, var(--window-fg-color) 6%, transparent)'
    placeholder = 'color-mix(in srgb, var(--window-fg-color) 35%, transparent)'
    accent = 'var(--accent-bg-color)'
    window_bg = 'var(--window-bg-color)'
    wash = 'color-mix(in srgb, currentColor 8%, transparent)'
    css = """
.ready2rip-sidebar-toolbar,
.ready2rip-sidebar-toolbar headerbar,
.ready2rip-sidebar-pane,
.ready2rip-sidebar-pane > viewport {
    background-color: __SIDEBAR_BG__;
}
window:backdrop .ready2rip-sidebar-toolbar,
window:backdrop .ready2rip-sidebar-toolbar headerbar,
window:backdrop .ready2rip-sidebar-pane,
window:backdrop .ready2rip-sidebar-pane > viewport {
    background-color: __SIDEBAR_BACKDROP__;
}

.ready2rip-art-group {
    margin: 0;
}
.ready2rip-art-group list.boxed-list {
    background-color: transparent;
    box-shadow: none;
    border-radius: 0;
}
.ready2rip-art-group row {
    padding: 0;
    min-height: 0;
    background-color: transparent;
    box-shadow: none;
    border: none;
}
.ready2rip-art-group row:hover,
.ready2rip-art-group row:active,
.ready2rip-art-group row:selected {
    background-color: transparent;
    box-shadow: none;
}

.ready2rip-cover-frame {
    /* Match the boxed list radius; the frame clips the picture with
       overflow: hidden (set in code). No drop shadow. */
    border-radius: 12px;
    box-shadow: none;
}
.ready2rip-cover-frame.ready2rip-cover-empty {
    background-color: __EMPTY_COVER__;
}
.ready2rip-cover-frame.ready2rip-cover-drop {
    /* No resting border, so the drop highlight has to set the full border. */
    border: 2px solid __ACCENT__;
}
.ready2rip-cover-picture {
    border-radius: 12px;
}
image.ready2rip-cover-placeholder {
    color: __PLACEHOLDER__;
}
/* Background/foreground from libadwaita .osd (incl. High Contrast). */
label.ready2rip-cover-bubble {
    border-radius: 999px;
    padding: 3px 10px;
    min-height: 22px;
}
.ready2rip-album-locked {
    /* Keep text readable while ripping; do not grey EntryRows. */
    opacity: 1;
}
/* Album uses stock AdwEntryRow metrics (header min-height 50px, 12px
   side margins). Avoid compact overrides that fight Adwaita. */
.ready2rip-album-entry image.edit-icon {
    opacity: 0;
}

.ready2rip-rip-bar {
    background-color: __WINDOW_BG__;
    min-height: 48px;
}

button.ready2rip-setup-icon {
    opacity: 0.55;
}
button.ready2rip-setup-icon:hover {
    opacity: 1;
}

/* Find Release: cover thumbnails (Adwaita 6px radius for small images). */
.ready2rip-release-thumb {
    border-radius: 6px;
    background-color: __WASH__;
}

/* Match AdwActionRow / AdwEntryRow: 12px side inset, 50px header band. */
.ready2rip-track-row {
    padding: 0 12px;
    min-height: 50px;
}
.ready2rip-track-header {
    /* Match Adwaita dim-label readability without competing with track rows. */
    opacity: 0.65;
}
.ready2rip-track-header .ready2rip-track-row {
    padding: 0 12px;
    min-height: 36px;
}
.ready2rip-track-lead {
    min-width: 3.6em;
}
/* Drop Adwaita check padding so the indicator shares the row text baseline. */
.ready2rip-track-lead checkbutton {
    margin: 0;
    padding: 0;
    min-height: 0;
    min-width: 0;
}
.ready2rip-track-text {
    padding: 0;
}
.ready2rip-track-num {
    min-width: 2em;
}
/* Title and Artist are the flexible columns: they ellipsize and give way
   first, so Time and Verify never clip. */
.ready2rip-track-title,
.ready2rip-track-artist {
    min-width: 40px;
}
.ready2rip-track-composer {
    min-width: 72px;
}
.ready2rip-track-extras-slot {
    min-width: 1.5em;
}
button.ready2rip-track-extras-toggle {
    padding: 0;
    min-height: 24px;
    min-width: 24px;
}
button.ready2rip-track-extras-toggle:checked,
button.ready2rip-track-extras-toggle:checked:hover {
    background: __WASH__;
    box-shadow: none;
}
button.ready2rip-track-extras-toggle image.ready2rip-track-extras-arrow {
    opacity: 0.55;
}
/* Lyrics indicator: a small dim glyph before Time; empty when a track has none. */
.ready2rip-track-lyrics {
    min-width: 24px;
    min-height: 24px;
}
.ready2rip-track-lyrics-button,
.ready2rip-track-lyrics-button > button {
    padding: 0;
    min-height: 24px;
    min-width: 24px;
}
.ready2rip-track-lyrics-button image.ready2rip-track-lyrics-icon {
    opacity: 0.55;
}
.ready2rip-track-lyrics-button:hover image.ready2rip-track-lyrics-icon,
.ready2rip-track-lyrics-button:checked image.ready2rip-track-lyrics-icon,
.ready2rip-track-lyrics-button > button:checked image.ready2rip-track-lyrics-icon {
    opacity: 1;
}
/* Trailing column after Time: center caption/icon toward the row edge. */
.ready2rip-track-status {
    min-width: 4em;
    min-height: 24px;
}
.ready2rip-track-status-icon {
    min-width: 16px;
    min-height: 16px;
}
.ready2rip-track-credits-panel {
    padding: 6px 12px 12px 12px;
}
.ready2rip-track-dur {
    min-width: 3em;
}
entry.ready2rip-track-entry {
    min-height: 34px;
}
"""
    return (
        css.replace('__SIDEBAR_BG__', sidebar_bg)
        .replace('__SIDEBAR_BACKDROP__', sidebar_backdrop)
        .replace('__EMPTY_COVER__', empty_cover)
        .replace('__PLACEHOLDER__', placeholder)
        .replace('__ACCENT__', accent)
        .replace('__WINDOW_BG__', window_bg)
        .replace('__WASH__', wash)
    )


def progress_value_text(fraction: float, status: str = '') -> str:
    """Screen-reader text for the rip progress bar (VALUE_TEXT)."""
    percent = round(max(0.0, min(1.0, fraction)) * 100)
    status = (status or '').strip()
    return f'{percent}% · {status}' if status else f'{percent}%'


def rip_progress_caption(
    fraction: float,
    *,
    track_number: int = 0,
    track_count: int = 0,
    disc_wide: bool = False,
) -> str:
    """Right-aligned rip caption: ``Track 4 of 11 · 36%``, or ``36%`` disc-wide."""
    from ready2rip.i18n import _

    percent = round(max(0.0, min(1.0, fraction)) * 100)
    if disc_wide or int(track_number) <= 0 or int(track_count) <= 0:
        return f'{percent}%'
    return _('Track {n} of {total} · {percent}%').format(
        n=int(track_number),
        total=int(track_count),
        percent=percent,
    )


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
