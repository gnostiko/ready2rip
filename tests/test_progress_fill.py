# SPDX-License-Identifier: GPL-3.0-or-later
"""Rip progress-bar helpers: accessibility text and stock Adwaita fill."""

from __future__ import annotations

from pathlib import Path

from ready2rip.window_styles import progress_value_text

_SRC = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip'


def test_progress_value_text() -> None:
    assert progress_value_text(0.456) == '46%'
    assert progress_value_text(1.2, 'Track 3 of 11') == '100% · Track 3 of 11'


def test_rip_progress_is_a_real_progress_bar() -> None:
    ui = (_SRC / 'window.ui').read_text(encoding='utf-8')
    assert '<object class="GtkProgressBar" id="rip_progress_bar">' in ui
    code = '\n'.join(
        (_SRC / f).read_text(encoding='utf-8') for f in ('window.py', 'ui/window_rip.py')
    )
    assert 'get_style_context()' not in code
    assert 'Gtk.AccessibleProperty.VALUE_TEXT' in code
    # Reduced motion skips the flash and the animated fill.
    assert "get_property('gtk-enable-animations')" in code


def test_progress_fill_follows_system_accent() -> None:
    """The bar is not recoloured from album art or a hardcoded CSS fill."""
    styles = (_SRC / 'window_styles.py').read_text(encoding='utf-8')
    window = (_SRC / 'window.py').read_text(encoding='utf-8')
    rip = (_SRC / 'ui' / 'window_rip.py').read_text(encoding='utf-8')
    combined = styles + window + rip
    assert 'def progress_fill_css' not in styles
    assert 'def progress_fill_rgb' not in styles
    assert 'PROGRESS_ART_CLASS' not in combined
    assert 'progress_fill_css' not in combined
    assert 'progress_fill_rgb' not in combined
    assert '_banner_fill_rgb' not in combined
    assert '_refresh_banner_art_color' not in combined
    assert 'ready2rip-progress-art' not in combined
    assert not (_SRC / 'artwork' / 'color.py').exists()
