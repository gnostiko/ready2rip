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


def test_fit_meets_3_to_1_on_the_trough_in_both_styles() -> None:
    """WCAG 1.4.11 non-text contrast for the progress fill, light and dark."""
    from ready2rip.artwork.color import dominant_color
    from ready2rip.window_styles import (
        MIN_PROGRESS_CONTRAST,
        PROGRESS_TROUGH_RGB,
        contrast_ratio,
        progress_fill_rgb,
    )

    window_bg = {False: (250, 250, 251), True: (34, 34, 38)}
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
            assert contrast_ratio(fill, window_bg[dark]) >= MIN_PROGRESS_CONTRAST, (name, dark)


def test_fit_only_moves_lightness() -> None:
    from ready2rip.artwork.color import (
        PROGRESS_TROUGH_RGB,
        contrast_ratio,
        dominant_color,
        fit_progress_color,
        hue_distance,
        rgb_to_oklch,
    )

    # Already dark enough for the light style: left untouched.
    navy = dominant_color(_cover(_swatches()['navy']))
    assert navy is not None
    navy_light = fit_progress_color(navy, dark=False)
    assert all(abs(a - b) <= 2 for a, b in zip(navy_light, _swatches()['navy'], strict=True))
    # A pale yellow darkens in the light style and keeps its lightness in the dark style.
    yellow = dominant_color(_cover(_swatches()['yellow']))
    assert yellow is not None
    light = fit_progress_color(yellow, dark=False)
    dark = fit_progress_color(yellow, dark=True)
    assert rgb_to_oklch(light)[0] < yellow[0] - 0.15
    assert abs(rgb_to_oklch(dark)[0] - yellow[0]) < 0.02
    for fill, mode in ((light, False), (dark, True)):
        assert hue_distance(rgb_to_oklch(fill)[2], yellow[2]) < 6
        assert contrast_ratio(fill, PROGRESS_TROUGH_RGB[mode]) >= 3.0
    # A dark navy brightens in the dark style (it fails 3:1 as is).
    assert rgb_to_oklch(fit_progress_color(navy, dark=True))[0] > navy[0] + 0.1


def test_no_art_greyscale_or_high_contrast_use_the_system_accent() -> None:
    from ready2rip.window_styles import progress_fill_rgb

    assert progress_fill_rgb(None, dark=False) is None
    assert progress_fill_rgb((0.5, 0.15, 260.0), dark=False, high_contrast=True) is None
    assert progress_fill_rgb((0.5, 0.15, 260.0), dark=True) is not None


def test_progress_colour_is_not_snapped_to_the_libadwaita_palette() -> None:
    from ready2rip.artwork.color import dominant_color
    from ready2rip.window_styles import progress_fill_rgb

    assert not (_SRC / 'artwork' / 'accent.py').exists()
    seed = dominant_color(_cover((30, 90, 200)))
    assert seed is not None
    # The libadwaita blue standalone colours are (4, 97, 190) / (129, 208, 255).
    assert progress_fill_rgb(seed, dark=False) not in {(4, 97, 190), (129, 208, 255)}
    assert progress_fill_rgb(seed, dark=False) == (30, 90, 200)  # untouched: already 3:1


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
