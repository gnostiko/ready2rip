# SPDX-License-Identifier: GPL-3.0-or-later
"""Application CSS for the main window (cover, tracks, progress).

``progress_fill_css`` / ``progress_fill_rgb`` / ``window_css`` stay gi-free so unit CI can import them.
``install_window_styles`` loads Gtk only when applying CSS to a display.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ready2rip.artwork.color import (  # noqa: F401  (re-exported for callers and tests)
    MIN_PROGRESS_CONTRAST,
    PROGRESS_TROUGH_RGB,
    accent_standalone_rgb,
    contrast_ratio,
    nearest_accent,
)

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
    /* Keep Adwaita's .card radius (12px, same as the boxed list beside it);
       the frame clips the picture with overflow: hidden (set in code). */
    border-radius: 12px;
}}
.ready2rip-cover-frame.ready2rip-cover-empty {{
    background-color: alpha(@window_fg_color, 0.06);
}}
.ready2rip-cover-picture {{
    border-radius: 12px;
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

/* Find Release: cover thumbnails (Adwaita 6px radius for small images). */
.ready2rip-release-thumb {{
    border-radius: 6px;
    background-color: alpha(currentColor, 0.08);
}}

/* Keyboard Shortcuts fallback: same metrics as Adwaita's shortcut > .keycap. */
label.ready2rip-keycap {{
    min-width: 20px;
    min-height: 25px;
    padding: 2px 6px;
    border-radius: 6px;
    font-size: smaller;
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
/* Title and Artist are the flexible columns: they ellipsize and give way
   first, so Time and Verify never clip. */
.ready2rip-track-title,
.ready2rip-track-artist {{
    min-width: 40px;
}}
.ready2rip-track-composer {{
    min-width: 72px;
}}
/* Compact width: artist sits under the title as secondary text (HIG: vary
   colour / size between text elements in one row). */
.ready2rip-track-artist-below > label {{
    opacity: 0.55;
}}
.ready2rip-track-extras-slot {{
    min-width: 1.5em;
}}
button.ready2rip-track-extras-toggle {{
    padding: 0;
    min-height: 24px;
    min-width: 24px;
}}
button.ready2rip-track-extras-toggle:checked,
button.ready2rip-track-extras-toggle:checked:hover {{
    background: alpha(currentColor, 0.08);
    box-shadow: none;
}}
button.ready2rip-track-extras-toggle image.ready2rip-track-extras-arrow {{
    opacity: 0.55;
}}
/* Lyrics indicator: a small dim glyph before Time; empty when a track has none. */
.ready2rip-track-lyrics {{
    min-width: 24px;
    min-height: 24px;
}}
.ready2rip-track-lyrics-button,
.ready2rip-track-lyrics-button > button {{
    padding: 0;
    min-height: 24px;
    min-width: 24px;
}}
.ready2rip-track-lyrics-button image.ready2rip-track-lyrics-icon {{
    opacity: 0.55;
}}
.ready2rip-track-lyrics-button:hover image.ready2rip-track-lyrics-icon,
.ready2rip-track-lyrics-button:checked image.ready2rip-track-lyrics-icon,
.ready2rip-track-lyrics-button > button:checked image.ready2rip-track-lyrics-icon {{
    opacity: 1;
}}
/* Trailing column after Time: center caption/icon toward the row edge. */
.ready2rip-track-status {{
    min-width: 4em;
    min-height: 24px;
}}
.ready2rip-track-status-icon {{
    min-width: 16px;
    min-height: 16px;
}}
.ready2rip-track-status-ok {{
    color: @success_color;
}}
.ready2rip-track-status-warning {{
    color: @warning_color;
}}
.ready2rip-track-status-error {{
    color: @error_color;
}}
.ready2rip-track-credits-panel {{
    padding: 6px 12px 12px 12px;
}}
.ready2rip-track-dur {{
    min-width: 3em;
    font-feature-settings: "tnum";
    opacity: 0.65;
}}
entry.ready2rip-track-entry {{
    min-height: 34px;
}}
"""


PROGRESS_ART_CLASS = 'ready2rip-progress-art'


def progress_fill_css(rgb: tuple[int, int, int] | None) -> str:
    """CSS for the rip Gtk.ProgressBar fill taken from the album art.

    ``None`` returns '' so the bar keeps libadwaita's own accent fill
    (``@accent_bg_color``): the user's system accent, dark style and high
    contrast all follow automatically.
    """
    if rgb is None:
        return ''
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    return (
        f'progressbar.{PROGRESS_ART_CLASS} > trough > progress '
        f'{{ background-color: rgb({r}, {g}, {b}); }}\n'
    )


def _accent_rgb_from_adw(accent_id: str, *, dark: bool) -> tuple[int, int, int] | None:
    """Standalone RGB via ``Adw.AccentColor`` when libadwaita 1.6+ is available."""
    try:
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw

        if not hasattr(Adw, 'AccentColor'):
            return None
        enum = getattr(Adw.AccentColor, accent_id.upper(), None)
        if enum is None:
            return None
        rgba = enum.to_standalone_rgba(bool(dark))
        return (
            max(0, min(255, round(rgba.red * 255))),
            max(0, min(255, round(rgba.green * 255))),
            max(0, min(255, round(rgba.blue * 255))),
        )
    except Exception:
        return None


def progress_fill_rgb(
    seed: tuple[float, float, float] | None,
    *,
    dark: bool,
    high_contrast: bool = False,
) -> tuple[int, int, int] | None:
    """Fill colour for the rip progress bar, or None for the system accent.

    *seed* is the cover's characteristic colour as OKLCH
    (``ready2rip.artwork.color.cover_color``). It is snapped to the nearest
    libadwaita accent; the fill is that accent's standalone RGB for the
    current light or dark style (``Adw.AccentColor.to_standalone_rgba`` when
    available, else the gi-free table). No art, a greyscale cover, or
    high-contrast mode all return None so libadwaita's own accent fill is
    used unchanged.
    """
    if high_contrast or seed is None:
        return None
    accent = nearest_accent(seed)
    from_adw = _accent_rgb_from_adw(accent, dark=dark)
    if from_adw is not None:
        return from_adw
    return accent_standalone_rgb(accent, dark=dark)


def progress_value_text(fraction: float, status: str = '') -> str:
    """Screen-reader text for the rip progress bar (VALUE_TEXT)."""
    percent = round(max(0.0, min(1.0, fraction)) * 100)
    status = (status or '').strip()
    return f'{percent}% · {status}' if status else f'{percent}%'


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
