# SPDX-License-Identifier: GPL-3.0-or-later
"""Progress fill setting and banner CSS helpers."""

from __future__ import annotations

from ready2rip.settings_defs import normalize_progress_fill
from ready2rip.window_styles import banner_fill_css


def test_normalize_progress_fill() -> None:
    assert normalize_progress_fill('theme') == 'theme'
    assert normalize_progress_fill('album-art') == 'album-art'
    assert normalize_progress_fill('album_art') == 'album-art'
    assert normalize_progress_fill('nope') == 'theme'
    assert normalize_progress_fill(None) == 'theme'


def test_banner_fill_css_theme_and_rgb() -> None:
    empty = banner_fill_css(0.0)
    assert 'background-image: none' in empty

    theme = banner_fill_css(0.5)
    assert '@success_bg_color' in theme
    assert '50.00%' in theme or '50.0%' in theme

    art = banner_fill_css(0.25, rgb=(40, 120, 200))
    assert 'rgba(40, 120, 200, 0.72)' in art
    assert '@success_bg_color' not in art
