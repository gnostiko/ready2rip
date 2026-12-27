# SPDX-License-Identifier: GPL-3.0-or-later
"""Frame-450 offset scan collects every matching sample offset."""

from __future__ import annotations

import time
from pathlib import Path

from ready2rip.accuraterip import (
    FRAME_450,
    SAMPLES_PER_SECTOR,
    AccurateRipDatabase,
    AccurateRipFetchResult,
    compute_checksum_450,
    scan_checksum_450_offsets,
)
from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.drive_setup import (
    _calibrate_drive_offset,
    _calibrate_sector_450,
    _CalibrationRun,
    _offsets_matching_enough_tracks,
)


def _pack(words: list[int]) -> memoryview:
    raw = bytearray()
    for word in words:
        raw.extend(int(word).to_bytes(4, 'little'))
    return memoryview(raw).cast('I')


def _window_with_offset(true_offset: int) -> tuple[memoryview, int]:
    """Build sectors [445, 456) as a drive with *true_offset* would return them."""
    logical = [
        ((i * 1103515245 + 12345) & 0xFFFFFFFF) or 1 for i in range(456 * SAMPLES_PER_SECTOR)
    ]
    crc = compute_checksum_450(logical, sample_offset=0, window_start_sample=0)
    origin = 445 * SAMPLES_PER_SECTOR
    window = []
    for j in range(11 * SAMPLES_PER_SECTOR):
        k = origin + j - true_offset
        window.append(logical[k] if 0 <= k < len(logical) else 0)
    return _pack(window), crc


def test_scan_finds_known_offset_and_collects_all_hits() -> None:
    window, crc = _window_with_offset(6)
    hits = scan_checksum_450_offsets(
        window,
        {crc},
        window_start_sample=445 * SAMPLES_PER_SECTOR,
        scan=2940,
    )
    assert 6 in hits
    # Scanner must not stop at the first candidate when several offsets match.
    flat = _pack([7] * (11 * SAMPLES_PER_SECTOR))
    flat_crc = compute_checksum_450(
        flat, sample_offset=0, window_start_sample=445 * SAMPLES_PER_SECTOR
    )
    flats = scan_checksum_450_offsets(
        flat,
        {flat_crc},
        window_start_sample=445 * SAMPLES_PER_SECTOR,
        scan=8,
    )
    assert len(flats) > 1


def test_two_track_intersection_required() -> None:
    agreed = _offsets_matching_enough_tracks(
        {
            1: [6, 48],
            2: [6, 102],
        }
    )
    assert agreed == [6]
    only_one = _offsets_matching_enough_tracks({1: [6, 48]})
    assert only_one == [6, 48]


def test_checksum_450_uses_frame_450() -> None:
    assert FRAME_450 == 450


def _two_track_disc() -> tuple[DiscInfo, AccurateRipDatabase]:
    info = DiscInfo(
        device='/dev/sr0',
        tracks=[
            TrackInfo(number=1, start_sector=0, length_sectors=20_000),
            TrackInfo(number=2, start_sector=20_000, length_sectors=20_000),
        ],
    )
    db = AccurateRipDatabase(
        by_track={1: [(11, 3)], 2: [(22, 3)]},
        checksum_450={1: [(101, 4)], 2: [(202, 4)]},
    )
    return info, db


def _patch_disagreeing_frame_450(monkeypatch) -> None:
    monkeypatch.setattr(
        'ready2rip.drive_setup._read_cdda_span',
        lambda _device, _start, _end: memoryview(b'\x01\x00\x00\x00'),
    )

    def fake_scan(samples, targets, **_kwargs):
        # First eligible track matches +6; the other matches +48.
        target = next(iter(targets))
        return [6] if target == 101 else [48]

    monkeypatch.setattr('ready2rip.drive_setup.scan_checksum_450_offsets', fake_scan)


def test_disagreeing_frame_450_hits_return_none(monkeypatch) -> None:
    info, db = _two_track_disc()
    _patch_disagreeing_frame_450(monkeypatch)
    monkeypatch.setattr(
        'ready2rip.drive_setup._confirm_frame_450_window',
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        'ready2rip.drive_setup._confirm_offset_full_track',
        lambda **_kwargs: False,
    )
    result = _calibrate_sector_450(
        '/dev/sr0',
        info,
        db,
        'disc',
        deadline=time.monotonic() + 30,
        progress=lambda _msg, _frac: None,
        cancelled=lambda: False,
        timed_out=lambda: False,
        cdparanoia='cdparanoia',
    )
    assert result is None


def test_frame_450_agreement_accepts_plus_six_without_full_track_confirm(monkeypatch) -> None:
    info, db = _two_track_disc()
    full_calls: list[object] = []
    confirm_tracks: list[int] = []

    monkeypatch.setattr(
        'ready2rip.drive_setup._read_cdda_span',
        lambda _device, _start, _end: memoryview(b'\x01\x00\x00\x00'),
    )
    monkeypatch.setattr(
        'ready2rip.drive_setup.scan_checksum_450_offsets',
        lambda *_args, **_kwargs: [6],
    )

    def window_confirm(_device, track, _db, offset):
        confirm_tracks.append(track.number)
        return offset == 6

    monkeypatch.setattr('ready2rip.drive_setup._confirm_frame_450_window', window_confirm)
    monkeypatch.setattr(
        'ready2rip.drive_setup._confirm_offset_full_track',
        lambda **kwargs: full_calls.append(kwargs) or True,
    )
    result = _calibrate_sector_450(
        '/dev/sr0',
        info,
        db,
        'disc',
        deadline=time.monotonic() + 30,
        progress=lambda _msg, _frac: None,
        cancelled=lambda: False,
        timed_out=lambda: False,
        cdparanoia='cdparanoia',
    )
    assert result is not None and result.success is True
    assert result.offset == 6
    assert full_calls == []
    assert confirm_tracks == []
    assert result.track_number == 2


def test_negative_offset_confirms_on_track_one(monkeypatch) -> None:
    info = DiscInfo(
        device='/dev/sr0',
        tracks=[
            TrackInfo(number=1, start_sector=0, length_sectors=20_000),
            TrackInfo(number=2, start_sector=20_000, length_sectors=20_000),
        ],
    )
    db = AccurateRipDatabase(
        by_track={1: [(11, 3)]},
        checksum_450={1: [(101, 4)]},
    )
    seen: list[int] = []
    monkeypatch.setattr(
        'ready2rip.drive_setup._read_cdda_span',
        lambda _device, _start, _end: memoryview(b'\x01\x00\x00\x00'),
    )
    monkeypatch.setattr(
        'ready2rip.drive_setup.scan_checksum_450_offsets',
        lambda *_args, **_kwargs: [-6],
    )

    def window_confirm(_device, track, _db, offset):
        seen.append(track.number)
        return offset == -6

    monkeypatch.setattr('ready2rip.drive_setup._confirm_frame_450_window', window_confirm)
    monkeypatch.setattr(
        'ready2rip.drive_setup._confirm_offset_full_track',
        lambda **_kwargs: False,
    )
    result = _calibrate_sector_450(
        '/dev/sr0',
        info,
        db,
        'disc',
        deadline=time.monotonic() + 30,
        progress=lambda _msg, _frac: None,
        cancelled=lambda: False,
        timed_out=lambda: False,
        cdparanoia='cdparanoia',
    )
    assert result is not None and result.offset == -6
    assert seen == [1]


def test_fallback_stops_after_the_first_confirmed_edge_track(monkeypatch) -> None:
    info, db = _two_track_disc()
    db.by_track = {1: [(11, 4)], 2: [(22, 4)]}
    reads: list[int] = []

    monkeypatch.setattr('ready2rip.drive_setup.probe_disc', lambda _device, **_kwargs: info)
    monkeypatch.setattr(
        'ready2rip.drive_setup.disc_ids_from_info',
        lambda _info: type('Ids', (), {'disc_id_string': 'disc'})(),
    )
    monkeypatch.setattr(
        'ready2rip.drive_setup.fetch_database',
        lambda _ids: AccurateRipFetchResult(database=db),
    )
    monkeypatch.setattr('ready2rip.drive_setup.find_cdparanoia', lambda: 'cdparanoia')
    monkeypatch.setattr('ready2rip.drive_setup._listed_offset_for_device', lambda _device: None)
    monkeypatch.setattr('ready2rip.drive_setup._calibrate_sector_450', lambda *_a, **_k: None)
    monkeypatch.setattr(
        'ready2rip.drive_setup._calibration_tracks',
        lambda _info, **_kwargs: [info.tracks[1], info.tracks[0]],
    )

    def fake_tool(cmd, **_kwargs):
        # Track number is the argument before the wav path.
        reads.append(int(cmd[-2]))
        Path(cmd[-1]).write_bytes(b'RIFF' + b'\x00' * 2000)
        return None

    monkeypatch.setattr('ready2rip.drive_setup._run_calibration_tool', fake_tool)
    monkeypatch.setattr(
        'ready2rip.drive_setup.load_cdda_wav_samples',
        lambda _path: memoryview(b'\x00\x00\x00\x00' * 32).cast('I'),
    )
    monkeypatch.setattr(
        'ready2rip.drive_setup._scan_offsets',
        lambda *_args, **_kwargs: [(6, 4)],
    )
    monkeypatch.setattr(
        'ready2rip.drive_setup._confirm_found_offsets',
        lambda found, **kwargs: ([(6, 4)], '') if kwargs['track'].number == 2 else ([], 'no'),
    )
    result = _calibrate_drive_offset(
        '/dev/sr0',
        run=_CalibrationRun(None),
        on_progress=None,
    )
    assert result.success is True
    assert result.offset == 6
    assert reads == [2]


def test_disagreeing_frame_450_allows_full_track_scan(monkeypatch) -> None:
    info, db = _two_track_disc()
    _patch_disagreeing_frame_450(monkeypatch)
    monkeypatch.setattr('ready2rip.drive_setup.probe_disc', lambda _device, **_kwargs: info)
    monkeypatch.setattr(
        'ready2rip.drive_setup.disc_ids_from_info',
        lambda _info: type('Ids', (), {'disc_id_string': 'disc'})(),
    )
    monkeypatch.setattr(
        'ready2rip.drive_setup.fetch_database',
        lambda _ids: AccurateRipFetchResult(database=db),
    )
    monkeypatch.setattr('ready2rip.drive_setup.find_cdparanoia', lambda: 'cdparanoia')
    monkeypatch.setattr('ready2rip.drive_setup._listed_offset_for_device', lambda _device: None)
    entered = {'full_track': False}

    def fake_tracks(_info, **_kwargs):
        entered['full_track'] = True
        return []

    monkeypatch.setattr('ready2rip.drive_setup._calibration_tracks', fake_tracks)
    result = _calibrate_drive_offset(
        '/dev/sr0',
        run=_CalibrationRun(None),
        on_progress=None,
    )
    assert entered['full_track'] is True
    assert result.success is False
    assert 'Could not measure this drive with that disc' not in (result.message or '')
