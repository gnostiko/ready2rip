# SPDX-License-Identifier: GPL-3.0-or-later
"""Tracks header title and disc runtime formatting."""

from __future__ import annotations

from ready2rip.disc.probe import DiscInfo, TrackInfo, sectors_to_clock
from ready2rip.paths import (
    DEFAULT_ALBUM_FOLDER_TEMPLATE,
    DEFAULT_FILENAME_TEMPLATE,
    naming_preset_summary,
)
from ready2rip.ui.adaptive import tracks_header_title


def test_disc_runtime_uses_hours_when_needed() -> None:
    # 1:06:14 is 3974 seconds; CDDA is 75 sectors per second.
    assert sectors_to_clock(3974 * 75) == '1:06:14'
    assert sectors_to_clock(200 * 75) == '3:20'


def test_tracks_header_runtime_is_optional() -> None:
    disc = DiscInfo(
        '/dev/sr0',
        [TrackInfo(1, 75 * 100, 150), TrackInfo(2, 75 * 120, 150 + 75 * 100)],
    )
    assert disc.runtime_label == '3:40'
    assert tracks_header_title(18, '1:06:14', show_runtime=True) == 'Tracks · 18 · 1:06:14'
    assert tracks_header_title(18, '1:06:14', show_runtime=False) == 'Tracks · 18'
    assert tracks_header_title(0) == 'Tracks'


def test_naming_preset_summary_joins_the_active_schemes() -> None:
    summary = naming_preset_summary(DEFAULT_ALBUM_FOLDER_TEMPLATE, DEFAULT_FILENAME_TEMPLATE)
    assert ' · ' in summary
    assert summary == naming_preset_summary(
        DEFAULT_ALBUM_FOLDER_TEMPLATE, DEFAULT_FILENAME_TEMPLATE
    )
