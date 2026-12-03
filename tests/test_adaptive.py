# SPDX-License-Identifier: GPL-3.0-or-later
"""Adaptive-layout rules (gi-free)."""

from __future__ import annotations

from pathlib import Path

from ready2rip.ui.adaptive import (
    ARTIST_SPAN,
    COMPACT_CONDITION,
    NARROW_CONDITION,
    TIGHT_CONDITION,
    TITLE_SPAN,
    TRACK_COLUMN_SPACING,
)

_SRC = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip'


def test_breakpoints_use_scalable_units() -> None:
    # sp follows the text scale factor (libadwaita Adw.BreakpointCondition).
    for cond in (NARROW_CONDITION, COMPACT_CONDITION, TIGHT_CONDITION):
        assert cond.startswith('max-width: ') and cond.endswith('sp')
    narrow = int(NARROW_CONDITION.split()[1][:-2])
    compact = int(COMPACT_CONDITION.split()[1][:-2])
    tight = int(TIGHT_CONDITION.split()[1][:-2])
    assert 360 <= tight < compact < narrow


def test_tight_class_starts_above_the_widest_row_that_clips() -> None:
    # A row with every column measures 351 px at 1x text (see NARROW-WIDTH
    # notes); a minimum-size window gives the page 350 px. The class must
    # cover that width with a margin, and stay narrow enough that ordinary
    # phone-width windows keep the chevron and the lyrics button.
    tight = int(TIGHT_CONDITION.split()[1][:-2])
    assert 351 < tight <= 400


def test_tight_hides_extras_and_lyrics_only() -> None:
    src = (_SRC / 'ui' / 'album_edit.py').read_text(encoding='utf-8')
    assert "getattr(window, '_track_tight', False)" in src
    assert 'slot.set_visible(not tight)' in src
    # Title and Artist have no fixed character floor; they ellipsize instead.
    assert 'ARTIST_COLUMN_MIN_CHARS' not in src
    styles = (_SRC / 'window_styles.py').read_text(encoding='utf-8')
    assert '.ready2rip-track-title,\n.ready2rip-track-artist {{\n    min-width: 40px;' in styles


def test_title_artist_split_is_balanced() -> None:
    # Title gets a bit more room than Artist, but neither dominates.
    assert TITLE_SPAN > ARTIST_SPAN > 0
    assert TITLE_SPAN / (TITLE_SPAN + ARTIST_SPAN) <= 0.6
    assert TRACK_COLUMN_SPACING == 12


def test_artist_column_is_never_auto_hidden() -> None:
    src = (_SRC / 'ui' / 'album_edit.py').read_text(encoding='utf-8')
    assert 'artist.set_visible(True)' in src
    assert 'show_artist_column' not in src
    assert 'artist_column_redundant' not in src
