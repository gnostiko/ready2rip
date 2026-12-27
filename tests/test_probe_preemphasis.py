# SPDX-License-Identifier: GPL-3.0-or-later
"""TOC parsing of the Red Book pre-emphasis column."""

from __future__ import annotations

from ready2rip.disc.probe import _parse_tracks

_TOC = """\
Table of contents (audio tracks only):
track        length               begin        copy pre ch
===========================================================
  1.    10507 [02:20.07]        0 [00:00.00]    OK   no  2
  2.     9390 [02:05.15]    10507 [02:20.07]    no   yes  2
  3.    11794 [02:37.19]    19897 [04:25.22]    yes  no  2
"""


def test_parse_tracks_reads_pre_emphasis_yes_and_no() -> None:
    tracks = _parse_tracks(_TOC)
    assert [t.number for t in tracks] == [1, 2, 3]
    assert tracks[0].pre_emphasis is False
    assert tracks[1].pre_emphasis is True
    assert tracks[2].pre_emphasis is False
    assert tracks[0].length_sectors == 10507
    assert tracks[1].start_sector == 10507


def test_parse_tracks_defaults_pre_emphasis_when_column_missing() -> None:
    tracks = _parse_tracks('  1.     15032 [03:20.32]        0 [00:00.00]\n')
    assert len(tracks) == 1
    assert tracks[0].pre_emphasis is False
