# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for AccurateRip sample-offset calibration helpers."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

from ready2rip.accuraterip import (
    AccurateRipDatabase,
    AccurateRipFetchResult,
    compute_checksums_samples,
)
from ready2rip.disc.enumerate import OpticalDrive
from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.drive_profiles import (
    SOURCE_DRIVE_LIST,
    STATE_LISTED,
    dump_drive_profiles,
    empty_profile,
)
from ready2rip.drive_setup import (
    CalibrationResult,
    _calibrate_drive_offset,
    _calibration_tracks,
    _CalibrationRun,
    _confirm_offset_secure,
    _confirm_span_sectors,
    _scan_offsets,
    _software_offset_span,
    _span_samples_match,
    calibrate_drive_offset,
    save_calibration,
)


def test_calibration_tracks_prefers_last_then_first() -> None:
    """Positive offsets like +6 only match on the last track's AR skip window."""
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[
            TrackInfo(number=1, start_sector=0, length_sectors=20_000),
            TrackInfo(number=2, start_sector=20_000, length_sectors=18_000),
            TrackInfo(number=3, start_sector=38_000, length_sectors=22_000),
            TrackInfo(number=4, start_sector=60_000, length_sectors=19_000),
        ],
    )
    ordered = _calibration_tracks(disc)
    assert [t.number for t in ordered[:2]] == [4, 1]
    shorter_first = DiscInfo(
        device='/dev/sr0',
        tracks=[
            TrackInfo(number=1, start_sector=0, length_sectors=10_000),
            TrackInfo(number=2, start_sector=10_000, length_sectors=18_000),
            TrackInfo(number=3, start_sector=28_000, length_sectors=22_000),
            TrackInfo(number=4, start_sector=50_000, length_sectors=20_000),
        ],
    )
    assert [t.number for t in _calibration_tracks(shorter_first)[:2]] == [4, 1]
    assert _calibration_tracks(shorter_first, listed_offset=6)[0].number == 4
    assert _calibration_tracks(shorter_first, listed_offset=-48)[0].number == 1


def test_confirm_span_last_track_stays_inside_the_end() -> None:
    last = TrackInfo(number=4, start_sector=60_000, length_sectors=19_000)
    start, end = _confirm_span_sectors(last, track_count=4, sample_offset=6, sector_count=60)
    # ceil(6/588)+2 = 3 sectors inside the track end at 79_000.
    assert end == 78_997
    assert end < 79_000
    assert end - start == 60
    assert start == 78_937


def test_confirm_span_first_track_starts_after_sector_zero() -> None:
    first = TrackInfo(number=1, start_sector=0, length_sectors=20_000)
    start, end = _confirm_span_sectors(first, track_count=4, sample_offset=-282, sector_count=60)
    # ceil(282/588)+2 = 3 sectors after the track start.
    assert start == 3
    assert start > 0
    assert end == 63


def test_confirm_span_grows_for_large_offset() -> None:
    last = TrackInfo(number=4, start_sector=60_000, length_sectors=19_000)
    start, end = _confirm_span_sectors(last, track_count=4, sample_offset=1674, sector_count=60)
    # margin for 1674 samples ≈ 3 sectors; n >= 5 + 3 + 8 = 16, still capped by
    # max(60, …) so length stays 60 unless margin pushes above.
    assert end - start >= 60


def test_software_offset_span_and_match() -> None:
    # 3 sectors of synthetic frames; offset +2 shifts source index.
    burst = list(range(3 * 588))
    expected = _software_offset_span(
        burst,
        track_start_sector=10,
        span_start=10,
        span_end=12,
        sample_offset=2,
    )
    assert len(expected) == 2 * 588
    assert expected[0] == 2
    assert _span_samples_match(expected, expected, slack=0) is True
    bad = list(expected)
    for i in range(100, 200):
        bad[i] = 999999
    assert _span_samples_match(expected, bad, slack=0) is False


def test_calibrate_drive_offset_cancels_the_previous_run_and_clears_it(monkeypatch) -> None:
    import ready2rip.drive_setup as drive_setup

    stopped: list[bool] = []

    class _Previous:
        def request_stop(self) -> None:
            stopped.append(True)

    drive_setup._ACTIVE_RUN = _Previous()

    def _fake(device, *, run, on_progress):
        assert device == '/dev/sr0'
        assert drive_setup._ACTIVE_RUN is run
        return CalibrationResult(success=True, message='ok', offset=6)

    monkeypatch.setattr(drive_setup, '_calibrate_drive_offset', _fake)
    try:
        result = calibrate_drive_offset('/dev/sr0')
        assert result.success and result.offset == 6
        assert stopped == [True]
        assert drive_setup._ACTIVE_RUN is None

        def _boom(device, *, run, on_progress):
            assert drive_setup._ACTIVE_RUN is run
            raise RuntimeError('scan failed')

        monkeypatch.setattr(drive_setup, '_calibrate_drive_offset', _boom)
        try:
            calibrate_drive_offset('/dev/sr0')
        except RuntimeError:
            pass
        else:
            raise AssertionError('calibration failure should propagate')
        assert drive_setup._ACTIVE_RUN is None
    finally:
        drive_setup._ACTIVE_RUN = None


def test_save_calibration_keeps_listed_offset_when_candidates_disagree(monkeypatch) -> None:
    drive = OpticalDrive(
        device='/dev/sr0',
        name='sr0',
        vendor='ASUS',
        model='BW-16D1HT',
        serial='',
        key='ASUS:BW-16D1HT',
        label='ASUS BW-16D1HT',
    )
    profile = empty_profile(vendor='ASUS', model='BW-16D1HT')
    profile.update(
        sample_offset=6,
        source=SOURCE_DRIVE_LIST,
        state=STATE_LISTED,
    )
    profiles = {
        'version': 1,
        'selected': drive.key,
        'profiles': {drive.key: profile},
    }

    class _Store:
        def __init__(self) -> None:
            self._snap = SimpleNamespace(
                device=drive.device,
                drive_profiles=dump_drive_profiles(profiles),
                drive_sample_offset=6,
                drive_offset_configured=True,
                drive_offset_device=drive.device,
            )

        def get(self):
            return self._snap

        def update(self, **kwargs):
            for key, value in kwargs.items():
                setattr(self._snap, key, value)

    store = _Store()
    monkeypatch.setattr(
        'ready2rip.disc.enumerate.enumerate_optical_drives',
        lambda **_kwargs: [drive],
    )
    monkeypatch.setattr(
        'ready2rip.drive_offsets.lookup_listed_offset',
        lambda *_args, **_kwargs: 6,
    )
    monkeypatch.setattr('ready2rip.drive_setup._sync_gsettings', lambda: None)
    monkeypatch.setattr(
        'ready2rip.drive_setup.probe_and_persist_overread',
        lambda *_args, **_kwargs: None,
    )
    result = save_calibration(
        store,
        device=drive.device,
        disc_id='disc-a',
        matches=[6, 48],
        listed_offset=6,
    )
    saved = store.get()
    assert saved.drive_sample_offset == 6
    assert saved.drive_offset_configured is True
    assert result.offset == 6
    assert result.state == STATE_LISTED


def test_save_calibration_missing_device_does_not_touch_other_drive(monkeypatch) -> None:
    connected = OpticalDrive(
        device='/dev/sr0',
        name='sr0',
        vendor='ASUS',
        model='BW-16D1HT',
        serial='',
        key='ASUS:BW-16D1HT',
        label='ASUS BW-16D1HT',
    )
    profile = empty_profile(vendor='ASUS', model='BW-16D1HT')
    profile.update(sample_offset=48, source='detected', state='confirmed')
    profiles = {
        'version': 1,
        'selected': connected.key,
        'profiles': {connected.key: profile},
    }
    before = dump_drive_profiles(profiles)

    class _Store:
        def __init__(self) -> None:
            self._snap = SimpleNamespace(
                device=connected.device,
                drive_profiles=before,
                drive_sample_offset=48,
                drive_offset_configured=True,
                drive_offset_device=connected.device,
            )
            self.updates = 0

        def get(self):
            return self._snap

        def update(self, **kwargs):
            self.updates += 1
            for key, value in kwargs.items():
                setattr(self._snap, key, value)

    store = _Store()
    monkeypatch.setattr(
        'ready2rip.disc.enumerate.enumerate_optical_drives',
        lambda **_kwargs: [connected],
    )
    monkeypatch.setattr('ready2rip.drive_setup._sync_gsettings', lambda: None)
    monkeypatch.setattr(
        'ready2rip.drive_setup.probe_and_persist_overread',
        lambda *_args, **_kwargs: None,
    )
    result = save_calibration(store, device='/dev/sr1', offset=6, source='manual')
    assert result.success is False
    assert 'no longer connected' in (result.message or '')
    assert store.updates == 0
    assert store.get().drive_profiles == before
    assert store.get().drive_sample_offset == 48
    saved = store.get().drive_profiles
    assert '"sample_offset":48' in saved.replace(' ', '')


def _logical_frames(count: int) -> list[int]:
    return [((i * 1664525 + 1013904223) & 0xFFFFFFFF) or 1 for i in range(count)]


def _drive_read(logical: list[int], offset: int) -> memoryview:
    shifted = []
    n = len(logical)
    for i in range(n):
        src = i - offset
        shifted.append(logical[src] if 0 <= src < n else 0)
    raw = bytearray()
    for word in shifted:
        raw.extend(int(word).to_bytes(4, 'little'))
    return memoryview(raw).cast('I')


def _pack(logical: list[int]) -> memoryview:
    raw = bytearray()
    for word in logical:
        raw.extend(int(word).to_bytes(4, 'little'))
    return memoryview(raw).cast('I')


def _confirm_db(
    samples_logical: list[int], track_number: int, total_tracks: int
) -> AccurateRipDatabase:
    v1, v2 = compute_checksums_samples(
        _pack(samples_logical),
        track_number,
        total_tracks,
        sample_offset=0,
    )
    db = AccurateRipDatabase()
    db.by_track[track_number] = [(v1, 12), (v2, 12)]
    return db


def test_negative_confirm_uses_burst_and_starts_after_sector_zero(
    monkeypatch, tmp_path: Path
) -> None:
    sectors = 80
    logical = _logical_frames(sectors * 588)
    offset = -282
    track = TrackInfo(number=1, start_sector=0, length_sectors=sectors)
    info = DiscInfo(
        device='/dev/sr0',
        tracks=[
            track,
            TrackInfo(number=2, start_sector=sectors, length_sectors=sectors),
        ],
    )
    captured: dict[str, object] = {}

    def fake_extract(cmd, _wav_path, *, timeout):
        captured['cmd'] = list(cmd)
        captured['timeout'] = timeout
        return False

    monkeypatch.setattr('ready2rip.drive_setup._run_secure_extract', fake_extract)
    ok = _confirm_offset_secure(
        cdparanoia='cd-paranoia',
        device='/dev/sr0',
        track=track,
        info=info,
        offset=offset,
        db=_confirm_db(logical, 1, 2),
        burst_samples=_drive_read(logical, offset),
        tmp_path=tmp_path,
        timeout=15,
    )
    assert ok is False
    cmd = captured['cmd']
    assert isinstance(cmd, list)
    assert '-Z' in cmd
    assert '--never-skip=40' not in cmd
    assert '-X' not in cmd
    assert '-o' not in cmd
    span = next(part for part in cmd if isinstance(part, str) and part.startswith('[.'))
    assert not span.startswith('[.0]')
    assert captured['timeout'] == 15


def test_positive_confirm_stays_inside_the_last_track(monkeypatch, tmp_path: Path) -> None:
    sectors = 80
    logical = _logical_frames(sectors * 588)
    offset = 6
    first = TrackInfo(number=1, start_sector=0, length_sectors=sectors)
    last = TrackInfo(number=2, start_sector=sectors, length_sectors=sectors)
    info = DiscInfo(device='/dev/sr0', tracks=[first, last])
    captured: dict[str, object] = {}

    def fake_extract(cmd, _wav_path, *, timeout):
        captured['cmd'] = list(cmd)
        captured['timeout'] = timeout
        return False

    monkeypatch.setattr('ready2rip.drive_setup._run_secure_extract', fake_extract)
    _confirm_offset_secure(
        cdparanoia='cd-paranoia',
        device='/dev/sr0',
        track=last,
        info=info,
        offset=offset,
        db=_confirm_db(logical, 2, 2),
        burst_samples=_drive_read(logical, offset),
        tmp_path=tmp_path,
        timeout=15,
    )
    start, end = _confirm_span_sectors(last, track_count=2, sample_offset=offset)
    track_end = last.start_sector + last.length_sectors
    assert end < track_end
    assert start > last.start_sector
    cmd = captured['cmd']
    assert isinstance(cmd, list)
    assert '-Z' in cmd
    span = next(part for part in cmd if isinstance(part, str) and part.startswith('[.'))
    assert f'[.{track_end - 1}]' not in span
    assert captured['timeout'] == 15


def test_listed_offset_is_checked_before_the_full_scan(monkeypatch) -> None:
    sectors = 40
    logical = _logical_frames(sectors * 588)
    track_number = 2
    v1, v2 = compute_checksums_samples(_pack(logical), track_number, 2, sample_offset=0)
    db = AccurateRipDatabase()
    db.by_track[track_number] = [(v1, 12), (v2, 12)]
    samples = _drive_read(logical, 6)
    native_calls: list[object] = []

    def fake_native(*_args, **kwargs):
        native_calls.append(kwargs.get('offsets', (kwargs.get('lo'), kwargs.get('hi'))))
        raise AssertionError('listed +6 should match before a native offset scan')

    monkeypatch.setattr('ready2rip.drive_setup._ensure_native_helper', lambda: Path('/nonexistent'))
    monkeypatch.setattr('ready2rip.drive_setup._run_native_scan', fake_native)
    hits = _scan_offsets(
        samples,
        track_number,
        2,
        {v1, v2},
        db,
        deadline=time.monotonic() + 30,
        listed_offset=6,
    )
    assert hits == [(6, 12)]
    assert native_calls == []

    info = DiscInfo(
        device='/dev/sr0',
        tracks=[
            TrackInfo(number=1, start_sector=0, length_sectors=sectors),
            TrackInfo(number=2, start_sector=sectors, length_sectors=sectors),
        ],
    )
    assert _calibration_tracks(info, listed_offset=6)[0].number == 2

    scan_listed: list[int | None] = []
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
    monkeypatch.setattr('ready2rip.drive_setup._listed_offset_for_device', lambda _device: 6)
    monkeypatch.setattr('ready2rip.drive_setup._calibrate_sector_450', lambda *_a, **_k: None)

    def fake_tool(cmd, **_kwargs):
        reads.append(int(cmd[-2]))
        Path(cmd[-1]).write_bytes(b'RIFF' + b'\x00' * 2000)
        return None

    def fake_scan(*_args, **kwargs):
        scan_listed.append(kwargs.get('listed_offset'))
        if native_calls:
            raise AssertionError('full scan ran before the listed offset')
        return [(6, 12)]

    monkeypatch.setattr('ready2rip.drive_setup._run_calibration_tool', fake_tool)
    monkeypatch.setattr(
        'ready2rip.drive_setup.load_cdda_wav_samples',
        lambda _path: samples,
    )
    monkeypatch.setattr('ready2rip.drive_setup._scan_offsets', fake_scan)
    monkeypatch.setattr(
        'ready2rip.drive_setup._confirm_found_offsets',
        lambda found, **_kwargs: ([(6, 12)], ''),
    )
    result = _calibrate_drive_offset(
        '/dev/sr0',
        run=_CalibrationRun(None),
        on_progress=None,
    )
    assert result.success is True
    assert result.offset == 6
    assert reads == [2]
    assert scan_listed == [6]
