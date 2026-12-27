# SPDX-License-Identifier: GPL-3.0-or-later
"""Q-subchannel INDEX 00 detection, including boundary lag and data tracks."""

from __future__ import annotations

from ready2rip.disc.gaps import _first_index00_length, enrich_pregaps
from ready2rip.disc.probe import DataTrackInfo, DiscInfo, TrackInfo


class _FakeMmc:
    def __init__(self, indexes: dict[int, int | None]) -> None:
        self.indexes = indexes

    def read_q_index(self, lba: int) -> int | None:
        return self.indexes.get(lba, 1)

    def close(self) -> None:
        return None


def test_index00_length_binary_search() -> None:
    # INDEX 00 occupies LBAs 8 and 9; INDEX 01 starts at 10.
    indexes = {lba: (0 if lba >= 8 else 1) for lba in range(0, 10)}
    assert _first_index00_length(_FakeMmc(indexes), 0, 10) == 2


def test_index00_length_zero_when_tail_is_not_pregap() -> None:
    assert _first_index00_length(_FakeMmc({9: 1}), 0, 10) == 0
    assert _first_index00_length(_FakeMmc({}), 4, 5) == 0


def test_index00_search_skips_failed_q_reads() -> None:
    indexes: dict[int, int | None] = {lba: 1 for lba in range(0, 10)}
    indexes[9] = 0
    indexes[8] = 0
    indexes[7] = None
    indexes[6] = 1
    assert _first_index00_length(_FakeMmc(indexes), 0, 10) == 2


def test_index00_boundary_lag_still_finds_pregap() -> None:
    # The sector just before INDEX 01 still reports the previous index.
    indexes = {lba: 1 for lba in range(0, 10)}
    indexes[8] = 0
    indexes[7] = 0
    assert _first_index00_length(_FakeMmc(indexes), 0, 10) == 3


def test_enrich_pregaps_keeps_toc_track1_when_detection_fails(monkeypatch) -> None:
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=150, length_sectors=1000)],
    )
    monkeypatch.setattr('ready2rip.disc.gaps._pregaps_from_q', lambda _device, _disc: False)
    assert enrich_pregaps('/dev/sr0', disc) == 'toc-track1'
    assert disc.tracks[0].pregap_sectors == 150
    assert disc.pregap_source == 'toc-track1'


def test_enrich_pregaps_empty_disc() -> None:
    disc = DiscInfo(device='/dev/sr0', tracks=[])
    assert enrich_pregaps('/dev/sr0', disc) == 'none'


def test_multisession_data_track_pregap_from_q(monkeypatch) -> None:
    indexes = {lba: 1 for lba in range(900, 1200)}
    for lba in range(1150, 1200):
        indexes[lba] = 0
    monkeypatch.setattr('ready2rip.disc.gaps.MmcDevice', lambda _device: _FakeMmc(indexes))
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=150, length_sectors=750)],
        data_tracks=[
            DataTrackInfo(
                number=2,
                start_sector=1200,
                length_sectors=100,
                mode=1,
                session=2,
            )
        ],
    )
    assert enrich_pregaps('/dev/sr0', disc) == 'q-subchannel'
    assert disc.data_tracks[0].pregap_sectors == 50


def test_multisession_data_track_pregap_from_toc_gap(monkeypatch) -> None:
    monkeypatch.setattr('ready2rip.disc.gaps._pregaps_from_q', lambda _device, _disc: False)
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=150, length_sectors=800)],
        data_tracks=[
            DataTrackInfo(
                number=2,
                start_sector=1100,
                length_sectors=100,
                mode=1,
                session=2,
            )
        ],
    )
    # Audio ends at 950; the data track starts at 1100.
    assert enrich_pregaps('/dev/sr0', disc) == 'toc-session'
    assert disc.data_tracks[0].pregap_sectors == 150
