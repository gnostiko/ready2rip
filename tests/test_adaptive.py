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
    TWO_PANE_COLUMN_WIDTH,
    TWO_PANE_CONDITION,
)

_SRC = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip'


def test_breakpoints_use_scalable_units() -> None:
    # sp follows the text scale factor (libadwaita Adw.BreakpointCondition).
    assert TWO_PANE_CONDITION.startswith('min-width: ') and TWO_PANE_CONDITION.endswith('sp')
    for cond in (NARROW_CONDITION, COMPACT_CONDITION, TIGHT_CONDITION):
        assert cond.startswith('max-width: ') and cond.endswith('sp')
    two_pane = int(TWO_PANE_CONDITION.split()[1][:-2])
    narrow = int(NARROW_CONDITION.split()[1][:-2])
    compact = int(COMPACT_CONDITION.split()[1][:-2])
    tight = int(TIGHT_CONDITION.split()[1][:-2])
    assert 360 <= tight < compact < narrow < two_pane
    assert two_pane == 930
    # Sidebar, divider, and Tracks pane need about 894 px; 930sp clears that.
    assert two_pane > 894
    ui = (_SRC / 'window.ui').read_text(encoding='utf-8')
    assert '<property name="default-width">1100</property>' in ui
    # Default width still clears the two-pane breakpoint at 1x text scale.
    assert two_pane < 1100
    assert TWO_PANE_COLUMN_WIDTH == 360


def test_tight_class_starts_above_the_widest_row_that_clips() -> None:
    # With extras and lyrics still on the row, the track row plus page margins
    # measures about 403 px. The class starts above that, with headroom for
    # wider fonts, and stays below the compact breakpoint.
    tight = int(TIGHT_CONDITION.split()[1][:-2])
    assert tight == 430
    assert 403 < tight < int(COMPACT_CONDITION.split()[1][:-2])


def test_tight_hides_extras_and_lyrics_only() -> None:
    src = (_SRC / 'ui' / 'album_edit.py').read_text(encoding='utf-8')
    assert "getattr(window, '_track_tight', False)" in src
    assert 'slot.set_visible(not tight)' in src
    # Title and Artist have no fixed character floor; they ellipsize instead.
    assert 'ARTIST_COLUMN_MIN_CHARS' not in src
    styles = (_SRC / 'window_styles.py').read_text(encoding='utf-8')
    assert '.ready2rip-track-title,\n.ready2rip-track-artist {\n    min-width: 40px;' in styles


def test_title_artist_split_is_balanced() -> None:
    # Title keeps a little more room than Artist; 5:4 leaves multi-artist
    # credits readable without cramping titles.
    assert TITLE_SPAN == 5
    assert ARTIST_SPAN == 4
    assert TITLE_SPAN > ARTIST_SPAN > 0
    assert TITLE_SPAN / (TITLE_SPAN + ARTIST_SPAN) <= 0.6
    assert TRACK_COLUMN_SPACING == 12


def test_track_header_is_shorter_than_track_rows() -> None:
    styles = (_SRC / 'window_styles.py').read_text(encoding='utf-8')
    assert '.ready2rip-track-row {\n    padding: 0 12px;\n    min-height: 50px;' in styles
    assert (
        '.ready2rip-track-header .ready2rip-track-row {\n'
        '    padding: 0 12px;\n'
        '    min-height: 36px;'
    ) in styles


def test_track_numbers_and_durations_use_numeric_alignment() -> None:
    src = (_SRC / 'ui' / 'album_edit.py').read_text(encoding='utf-8')
    assert "num.add_css_class('numeric')" in src
    assert "dur.add_css_class('numeric')" in src
    assert 'dur.set_xalign(1.0)' in src
    assert "track_caption(_('Time'), 'ready2rip-track-dur', 'numeric', xalign=1.0)" in src
    assert 'dur_h.set_halign(Gtk.Align.END)' in src
    assert "show_status = bool(getattr(window, '_ripping', False)) or any_status" in src


def test_two_pane_layout_is_wired_in_the_window() -> None:
    window = (_SRC / 'window.py').read_text(encoding='utf-8')
    ui = (_SRC / 'window.ui').read_text(encoding='utf-8')
    assert 'TWO_PANE_CONDITION' in window
    assert 'id="disc_layout_stack"' in ui
    assert 'id="chrome_stack"' in ui
    assert 'id="sidebar_toolbar"' in ui
    assert 'id="sidebar_header"' in ui
    assert 'id="content_header"' in ui
    assert 'id="left_pane_scroll"' in ui
    assert 'id="right_pane_scroll"' in ui
    assert 'id="two_pane_separator"' in ui
    assert 'id="two_pane_clamp"' not in ui
    assert 'id="left_pane_clamp"' in ui
    assert '<property name="maximum-size">360</property>' in ui
    assert '<property name="tightening-threshold">360</property>' in ui
    assert '<property name="show-end-title-buttons">false</property>' in ui
    assert '<property name="show-start-title-buttons">false</property>' in ui
    assert 'id="toast_overlay"' in ui
    assert ui.index('id="toast_overlay"') < ui.index('id="toolbar_view"')
    assert '<property name="hhomogeneous">false</property>' in ui
    assert '<property name="column-homogeneous">false</property>' in ui
    assert '<property name="propagate-natural-width">false</property>' in ui
    assert ui.count('<property name="overlay-scrolling">true</property>') >= 2
    assert ui.count('<property name="margin-bottom">24</property>') >= 2
    assert 'ready2rip-sidebar-pane' in ui
    assert 'id="right_pane_clamp"' not in ui
    assert '<property name="maximum-size">1360</property>' not in ui
    assert '<property name="width-request">360</property>' in ui
    sidebar = ui[ui.index('id="sidebar_toolbar"') : ui.index('id="sidebar_header"')]
    assert '<property name="hexpand">false</property>' in sidebar
    left_scroll = ui[ui.index('id="left_pane_scroll"') : ui.index('id="left_pane_box"')]
    assert '<property name="hscrollbar-policy">never</property>' in left_scroll
    assert '<property name="propagate-natural-width">false</property>' in left_scroll
    assert '<property name="overlay-scrolling">true</property>' in left_scroll
    assert ui.index('id="left_pane_scroll"') < ui.index('id="left_pane_clamp"')
    left = ui.index('id="left_pane_scroll"')
    sep = ui.index('id="two_pane_separator"')
    right = ui.index('id="right_pane_scroll"')
    assert left < sep < right
    two_pane = ui[ui.index('id="two_pane_box"') :]
    assert '<property name="spacing">0</property>' in two_pane
    assert '<property name="margin-start">24</property>' in two_pane
    assert '<property name="margin-end">24</property>' in two_pane
    assert '<property name="name">split</property>' in ui
    assert '_sync_window_chrome' in window
    styles = (_SRC / 'window_styles.py').read_text(encoding='utf-8')
    from ready2rip.window_styles import window_css

    assert 'var(--sidebar-bg-color)' in styles
    assert 'background-color: var(--sidebar-bg-color);' in window_css()
    assert (
        '.ready2rip-track-header {\n    /* Match Adwaita dim-label readability without competing with track rows. */\n    opacity: 0.65;'
        in styles
    )
    assert 'release_details_group' in window
    assert 'left_pane_box.append(self.release_details_group)' in window
    assert 'id="art_group"' in ui
    art = ui[ui.index('id="art_group"') : ui.index('id="art_cover_row"')]
    assert 'Artwork' not in art
    assert '_align_two_pane_cover' not in window
    assert 'win.find-release' in (_SRC / 'application.py').read_text(encoding='utf-8')
    assert 'win.eject' in (_SRC / 'application.py').read_text(encoding='utf-8')


def test_artist_column_is_never_auto_hidden() -> None:
    src = (_SRC / 'ui' / 'album_edit.py').read_text(encoding='utf-8')
    assert 'artist.set_visible(True)' in src
    assert 'show_artist_column' not in src
    assert 'artist_column_redundant' not in src
