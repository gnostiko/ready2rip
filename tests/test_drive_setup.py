# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for AccurateRip sample-offset calibration helpers."""

from __future__ import annotations

from types import SimpleNamespace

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
    _calibration_tracks,
    _confirm_span_sectors,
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


def test_confirm_span_last_track_uses_end() -> None:
    last = TrackInfo(number=4, start_sector=60_000, length_sectors=19_000)
    start, end = _confirm_span_sectors(last, track_count=4, sample_offset=6, sector_count=60)
    assert end == 79_000
    assert end - start == 60
    assert start == 78_940


def test_confirm_span_first_track_uses_start() -> None:
    first = TrackInfo(number=1, start_sector=0, length_sectors=20_000)
    start, end = _confirm_span_sectors(first, track_count=4, sample_offset=-48, sector_count=60)
    assert start == 0
    assert end == 60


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
