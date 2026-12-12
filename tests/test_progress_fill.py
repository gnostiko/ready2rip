# SPDX-License-Identifier: GPL-3.0-or-later
"""Progress fill setting and rip progress-bar helpers."""

from __future__ import annotations

from pathlib import Path

from ready2rip.window_styles import PROGRESS_ART_CLASS, progress_fill_css, progress_value_text

_SRC = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip'


def test_theme_mode_keeps_adwaita_accent() -> None:
    assert progress_fill_css(None) == ''


def test_album_art_colour_targets_the_progress_node() -> None:
    css = progress_fill_css((40, 120, 200))
    assert f'progressbar.{PROGRESS_ART_CLASS} > trough > progress' in css
    assert 'rgb(40, 120, 200)' in css
    assert 'linear-gradient' not in css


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


def test_contrast_ratio_reference_values() -> None:
    from ready2rip.window_styles import contrast_ratio

    assert round(contrast_ratio((0, 0, 0), (255, 255, 255)), 1) == 21.0
    assert contrast_ratio((10, 10, 10), (10, 10, 10)) == 1.0


def _swatches() -> dict[str, tuple[int, int, int]]:
    return {
        'blue': (30, 90, 200),
        'red': (200, 40, 50),
        'green': (40, 160, 70),
        'yellow': (250, 220, 40),
        'orange': (255, 140, 0),
        'purple': (120, 60, 160),
        'pink': (240, 120, 180),
        'teal': (20, 150, 160),
        'navy': (15, 25, 70),
        'beige': (210, 190, 140),
    }


def _cover(rgb, *, border=(255, 255, 255), n=1000):
    """Synthetic cover: *rgb* over a white border and a black strip."""
    return [rgb] * n + [border] * (n // 2) + [(0, 0, 0)] * (n // 4)


def test_oklch_round_trip_and_gamut() -> None:
    from ready2rip.artwork.color import oklch_to_rgb, rgb_to_oklch

    for rgb in _swatches().values():
        back = oklch_to_rgb(rgb_to_oklch(rgb))
        assert all(abs(a - b) <= 1 for a, b in zip(rgb, back, strict=True)), (rgb, back)
    # An impossible chroma is reduced to fit sRGB instead of clipping the hue.
    out = oklch_to_rgb((0.5, 0.5, 145.0))
    assert all(0 <= c <= 255 for c in out)


def test_extraction_keeps_the_covers_hue() -> None:
    from ready2rip.artwork.color import dominant_color, hue_distance

    expected = {'blue': 262, 'red': 24, 'green': 147, 'yellow': 99, 'purple': 309}
    for name, hue in expected.items():
        seed = dominant_color(_cover(_swatches()[name]))
        assert seed is not None, name
        assert hue_distance(seed[2], hue) < 8, (name, seed)
        assert seed[1] >= 0.1  # vivid, not washed out


def test_extraction_prefers_the_characteristic_colour() -> None:
    from ready2rip.artwork.color import dominant_color, hue_distance

    red, blue = _swatches()['red'], _swatches()['blue']
    # Mostly blue with a smaller red area: blue characterises the cover.
    seed = dominant_color([blue] * 900 + [red] * 250 + [(255, 255, 255)] * 400)
    assert seed is not None and hue_distance(seed[2], 262) < 10
    # A tiny vivid logo (< 2 % of the cover) on a grey/black/white cover is ignored.
    pixels = [(255, 255, 255)] * 900 + [(20, 20, 20)] * 900 + [red] * 20
    assert dominant_color(pixels) is None


def test_extraction_skips_grey_black_and_white() -> None:
    from ready2rip.artwork.color import dominant_color

    assert dominant_color([]) is None
    assert dominant_color([(128, 128, 128)] * 500) is None
    assert dominant_color([(255, 255, 255)] * 300 + [(0, 0, 0)] * 300) is None
    assert dominant_color([(130, 125, 128)] * 500) is None  # near-neutral


def test_nearest_accent_maps_representative_hues() -> None:
    from ready2rip.artwork.color import ACCENT_REF_HUE, nearest_accent

    # Pure seeds on each coloured accent's reference hue.
    for name, hue in ACCENT_REF_HUE.items():
        assert nearest_accent((0.55, 0.15, hue)) == name, name
    # Low-chroma brown / grey → slate.
    assert nearest_accent((0.54, 0.03, 57.0)) == 'slate'
    assert nearest_accent((0.60, 0.005, 90.0)) == 'slate'


def test_progress_fill_uses_standalone_palette() -> None:
    from ready2rip.artwork.color import ACCENT_REF_HUE, ACCENT_STANDALONE_RGB
    from ready2rip.window_styles import progress_fill_rgb

    for name, hue in ACCENT_REF_HUE.items():
        seed = (0.55, 0.15, hue)
        light = progress_fill_rgb(seed, dark=False)
        dark = progress_fill_rgb(seed, dark=True)
        assert light == ACCENT_STANDALONE_RGB[name][False], (name, light)
        assert dark == ACCENT_STANDALONE_RGB[name][True], (name, dark)
    slate_seed = (0.55, 0.02, 200.0)
    assert progress_fill_rgb(slate_seed, dark=False) == ACCENT_STANDALONE_RGB['slate'][False]
    assert progress_fill_rgb(slate_seed, dark=True) == ACCENT_STANDALONE_RGB['slate'][True]


def test_fallback_palette_meets_3_to_1_on_the_trough() -> None:
    """Every standalone accent meets WCAG 1.4.11 on its style's trough."""
    from ready2rip.artwork.color import (
        _FIT_CONTRAST,
        ACCENT_STANDALONE_RGB,
        MIN_PROGRESS_CONTRAST,
        PROGRESS_TROUGH_RGB,
        contrast_ratio,
    )

    for name, variants in ACCENT_STANDALONE_RGB.items():
        for dark, rgb in variants.items():
            cr = contrast_ratio(rgb, PROGRESS_TROUGH_RGB[dark])
            assert cr >= _FIT_CONTRAST, (name, dark, rgb, cr)
            assert cr >= MIN_PROGRESS_CONTRAST


def test_snapped_fill_meets_3_to_1_for_extracted_covers() -> None:
    from ready2rip.artwork.color import dominant_color
    from ready2rip.window_styles import (
        MIN_PROGRESS_CONTRAST,
        PROGRESS_TROUGH_RGB,
        contrast_ratio,
        progress_fill_rgb,
    )

    for name, rgb in _swatches().items():
        seed = dominant_color(_cover(rgb))
        assert seed is not None, name
        for dark in (False, True):
            fill = progress_fill_rgb(seed, dark=dark)
            assert fill is not None
            assert contrast_ratio(fill, PROGRESS_TROUGH_RGB[dark]) >= MIN_PROGRESS_CONTRAST, (
                name,
                dark,
                fill,
            )


def test_no_art_greyscale_or_high_contrast_use_the_system_accent() -> None:
    from ready2rip.window_styles import progress_fill_rgb

    assert progress_fill_rgb(None, dark=False) is None
    assert progress_fill_rgb((0.5, 0.15, 260.0), dark=False, high_contrast=True) is None
    assert progress_fill_rgb((0.5, 0.15, 260.0), dark=True) is not None


def test_progress_colour_snaps_to_the_libadwaita_palette() -> None:
    from ready2rip.artwork.color import ACCENT_STANDALONE_RGB, dominant_color
    from ready2rip.window_styles import progress_fill_rgb

    seed = dominant_color(_cover((30, 90, 200)))
    assert seed is not None
    fill = progress_fill_rgb(seed, dark=False)
    assert fill == ACCENT_STANDALONE_RGB['blue'][False]
    assert fill in {(4, 97, 190), (129, 208, 255)}


def _png(rgb: tuple[int, int, int], size: int = 64) -> bytes:
    import io

    import pytest

    Image = pytest.importorskip('PIL.Image')
    out = io.BytesIO()
    Image.new('RGB', (size, size), rgb).save(out, 'PNG')
    return out.getvalue()


def test_cover_colour_from_image_bytes_is_cached() -> None:
    import pytest

    pytest.importorskip('PIL.Image')
    from ready2rip.artwork import color

    data = _png((30, 90, 200))
    seed = color.cover_color(data)
    assert seed is not None and 250 < seed[2] < 275
    calls = []
    real = color._sample_pixels
    color._sample_pixels = lambda d: calls.append(1) or real(d)
    try:
        assert color.cover_color(data) == seed  # cache hit: image not decoded again
        assert not calls
    finally:
        color._sample_pixels = real
    # Pure grey has no colourful pixel: caller keeps the system accent.
    assert color.cover_color(_png((128, 128, 128))) is None
    assert color.cover_color(b'') is None


def test_window_refits_on_style_change() -> None:
    code = (_SRC / 'window.py').read_text(encoding='utf-8')
    assert "style_manager.connect('notify::dark', self._on_color_scheme_changed)" in code
    assert 'progress_fill_rgb(\n            self._banner_seed' in code
    assert 'dark=self._style_is_dark()' in code


def test_fit_progress_color_removed() -> None:
    from ready2rip import artwork

    color_src = (Path(artwork.__file__).parent / 'color.py').read_text(encoding='utf-8')
    assert 'def fit_progress_color' not in color_src
    assert 'def nearest_accent' in color_src
