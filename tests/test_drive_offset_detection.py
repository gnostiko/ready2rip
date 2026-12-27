# SPDX-License-Identifier: GPL-3.0-or-later
"""Sample-offset detection, confirm fallback, and calibration cancellation."""

from __future__ import annotations

import os
import signal
import threading
import time
from pathlib import Path

import pytest

from ready2rip.accuraterip import AccurateRipDatabase, compute_checksums_samples
from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.drive_setup import (
    CalibrationResult,
    _CalibrationRun,
    _confirm_candidate_offset,
    _scan_offsets,
    cancel_active_calibration,
)


def _logical_frames(count: int) -> list[int]:
    return [((i * 1664525 + 1013904223) & 0xFFFFFFFF) or 1 for i in range(count)]


def _drive_read(logical: list[int], offset: int) -> memoryview:
    """Raw rip from a drive whose correction offset is *offset*.

    Calibration applies ``logical[i] = raw[i + offset]``, so the raw stream is
    ``raw[i] = logical[i - offset]``.
    """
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


def test_scan_finds_plus_six_on_the_last_track() -> None:
    """+6 only survives AccurateRip on the last track's trailing skip window."""
    sectors = 40
    logical = _logical_frames(sectors * 588)
    track_number = 2
    total_tracks = 2
    v1, v2 = compute_checksums_samples(_pack(logical), track_number, total_tracks, sample_offset=0)
    db = AccurateRipDatabase()
    db.by_track[track_number] = [(v1, 12), (v2, 12)]
    samples = _drive_read(logical, 6)
    track = TrackInfo(number=track_number, start_sector=sectors, length_sectors=sectors)
    hits = _scan_offsets(
        samples,
        track_number,
        total_tracks,
        {v1, v2},
        db,
        deadline=time.monotonic() + 60,
        track=track,
    )
    assert 6 in [off for off, _conf in hits]


def test_short_confirm_failure_falls_back_to_full_track(monkeypatch, tmp_path: Path) -> None:
    calls: list[str] = []

    def short_fail(**_kwargs) -> bool:
        calls.append('short')
        return False

    def full_ok(**_kwargs) -> bool:
        calls.append('full')
        return True

    monkeypatch.setattr('ready2rip.drive_setup._confirm_offset_secure', short_fail)
    monkeypatch.setattr('ready2rip.drive_setup._confirm_offset_full_track', full_ok)
    track = TrackInfo(number=2, start_sector=1000, length_sectors=800)
    info = DiscInfo(device='/dev/sr0', tracks=[track])
    ok, reason = _confirm_candidate_offset(
        6,
        cdparanoia='cd-paranoia',
        device='/dev/sr0',
        track=track,
        info=info,
        db=AccurateRipDatabase(),
        burst_samples=memoryview(b'\x00\x00\x00\x00' * 16).cast('I'),
        tmp_path=tmp_path,
        deadline=time.monotonic() + 30,
        cancelled=lambda: False,
    )
    assert ok is True
    assert reason == ''
    assert calls == ['short', 'full']


def test_failed_confirms_keep_the_matched_offset_in_the_message(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr('ready2rip.drive_setup._confirm_offset_secure', lambda **_k: False)
    monkeypatch.setattr('ready2rip.drive_setup._confirm_offset_full_track', lambda **_k: False)
    track = TrackInfo(number=2, start_sector=0, length_sectors=800)
    ok, reason = _confirm_candidate_offset(
        6,
        cdparanoia='cd-paranoia',
        device='/dev/sr0',
        track=track,
        info=DiscInfo(device='/dev/sr0', tracks=[track]),
        db=AccurateRipDatabase(),
        burst_samples=memoryview(b'\x00\x00\x00\x00' * 16).cast('I'),
        tmp_path=tmp_path,
        deadline=time.monotonic() + 30,
        cancelled=lambda: False,
    )
    assert ok is False
    assert reason == 'The confirm read failed.'


def test_cancel_kills_the_active_child_process_group() -> None:
    run = _CalibrationRun(lambda: False)
    started = threading.Event()
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            # Own session: the sleeper is the process-group leader.
            started.set()
            run.run(['sleep', '30'], timeout=20)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    assert started.wait(2)
    deadline = time.monotonic() + 2
    proc = None
    while time.monotonic() < deadline:
        with run._lock:
            proc = run._proc
        if proc is not None:
            break
        time.sleep(0.02)
    assert proc is not None
    pid = proc.pid
    run.request_stop()
    thread.join(timeout=5)
    assert not thread.is_alive()
    from ready2rip.drive_setup import CalibrationCancelled

    assert errors and isinstance(errors[0], CalibrationCancelled)
    # The process group leader must be gone, not left sleeping.
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    # killpg on a dead group also fails once the child has been reaped.
    with pytest.raises(ProcessLookupError):
        os.killpg(pid, signal.SIGTERM)


def test_cancel_active_calibration_stops_the_registered_run(monkeypatch) -> None:
    import ready2rip.drive_setup as ds

    run = _CalibrationRun(lambda: False)
    monkeypatch.setattr(ds, '_ACTIVE_RUN', run)
    cancel_active_calibration()
    assert run.cancelled() is True


@pytest.fixture
def gtk_dialog(monkeypatch):
    os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
    os.environ.setdefault('GTK_A11Y', 'none')
    gi = pytest.importorskip('gi')
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, Gtk

    from ready2rip.disc.drive_status import DriveTrayState
    from ready2rip.disc.enumerate import OpticalDrive
    from ready2rip.setup_dialog import DriveSetupDialog

    if not Gtk.init_check():
        pytest.skip('GTK display is unavailable')
    Adw.init()
    drive = OpticalDrive(
        device='/dev/sr0',
        name='sr0',
        vendor='ASUS',
        model='BW-16D1HT',
        rev='A1',
        serial='',
        key='ASUS:BW-16D1HT',
        label='ASUS BW-16D1HT',
    )
    monkeypatch.setattr(
        'ready2rip.setup_dialog.enumerate_optical_drives',
        lambda **_kwargs: [drive],
    )
    monkeypatch.setattr(
        'ready2rip.setup_dialog.query_drive_status',
        lambda _device: type('S', (), {'state': DriveTrayState.DISC_OK})(),
    )

    class Store:
        def __init__(self) -> None:
            self.saved = False
            self._snap = type(
                'Snap',
                (),
                {
                    'device': '/dev/sr0',
                    'drive_profiles': '{}',
                    'drive_sample_offset': 0,
                    'drive_offset_configured': False,
                    'drive_offset_device': '',
                },
            )()

        def get(self):
            return self._snap

        def update(self, **kwargs):
            self.saved = True
            for key, value in kwargs.items():
                setattr(self._snap, key, value)
            return self._snap

    store = Store()
    dialog = DriveSetupDialog(store)
    dialog.apply_tray_status(DriveTrayState.DISC_OK)
    yield dialog, store
    if not dialog._closed:
        dialog._on_closed()


def test_close_during_detection_does_not_save_or_touch_widgets(gtk_dialog, monkeypatch) -> None:
    dialog, store = gtk_dialog
    release = threading.Event()
    started = threading.Event()

    def fake_calibrate(*_args, **_kwargs):
        started.set()
        release.wait(5)
        return CalibrationResult(success=True, offset=6, matches=[6], disc_id='disc')

    saves: list[object] = []

    def fake_save(*_args, **_kwargs):
        saves.append(True)
        store.saved = True
        return CalibrationResult(success=True, offset=6)

    monkeypatch.setattr('ready2rip.setup_dialog.calibrate_drive_offset', fake_calibrate)
    monkeypatch.setattr('ready2rip.setup_dialog.save_calibration', fake_save)

    dialog._on_start()
    assert started.wait(2)
    title_before = dialog._prog_title.get_label()
    # close() is a no-op until the dialog is presented; closed still has to stop work.
    dialog._on_closed()
    assert dialog._closed is True
    release.set()
    # Give the worker time to finish and any queued idle handlers to run.
    deadline = time.monotonic() + 2
    from gi.repository import GLib

    while time.monotonic() < deadline:
        GLib.MainContext.default().iteration(False)
        time.sleep(0.02)
    assert saves == []
    assert store.saved is False
    assert dialog._prog_title.get_label() == title_before
    assert dialog._update_progress('Reading track 1', 0.2) == GLib.SOURCE_REMOVE
    assert dialog._prog_title.get_label() == title_before


def test_progress_fraction_reaches_the_dialog(gtk_dialog) -> None:
    dialog, _store = gtk_dialog
    dialog._show_page('progress')
    assert dialog._update_progress('Checking offsets', 0.45) is False
    assert dialog._progress.get_fraction() == 0.45
    assert dialog._prog_title.get_label() == 'Checking offsets'
    assert dialog._cancel_btn.get_label() == 'Cancel'


def test_drive_polling_pauses_while_setup_is_open() -> None:
    gi = pytest.importorskip('gi')
    gi.require_version('Gtk', '4.0')
    from ready2rip.startup_gate import StartupGate
    from ready2rip.ui.window_drive import DriveMonitorMixin

    started: list[str] = []
    gate = StartupGate()
    gate.open_setup()
    host = type('Host', (), {})()
    host.startup_gate = gate
    host._ripping = False
    host._rip_art_pending = False
    host._probe_in_flight = False
    host._poll_in_flight = False
    host._current_device = lambda: started.append('poll') or '/dev/sr0'
    DriveMonitorMixin._poll_drive(host, force_refresh=False)
    assert started == []
    assert host._poll_in_flight is False


def test_cancel_during_toc_fetch_and_mmc_ends_promptly(monkeypatch) -> None:
    import ready2rip.drive_setup as ds

    def slow_probe(_device, *, runner=None, timeout=20):
        if runner is not None:
            runner(['sleep', '30'], timeout=timeout)
        time.sleep(30)
        return None

    monkeypatch.setattr(ds, 'probe_disc', slow_probe)
    started = time.monotonic()

    def cancel_soon() -> None:
        time.sleep(0.2)
        ds.cancel_active_calibration()

    threading.Thread(target=cancel_soon, daemon=True).start()
    result = ds.calibrate_drive_offset('/dev/sr0', should_cancel=lambda: False)
    assert result.message == 'Detection cancelled.'
    assert time.monotonic() - started < 2.0

    info = _cancel_disc()
    monkeypatch.setattr(ds, 'probe_disc', lambda _device, **_kwargs: info)
    monkeypatch.setattr(
        ds,
        'disc_ids_from_info',
        lambda _info: type('Ids', (), {'disc_id_string': 'disc'})(),
    )

    def slow_fetch(_ids):
        time.sleep(30)
        return None

    monkeypatch.setattr(ds, 'fetch_database', slow_fetch)
    started = time.monotonic()
    threading.Thread(target=cancel_soon, daemon=True).start()
    result = ds.calibrate_drive_offset('/dev/sr0', should_cancel=lambda: False)
    assert result.message == 'Detection cancelled.'
    assert time.monotonic() - started < 2.0

    run = ds._CalibrationRun(lambda: False)
    monkeypatch.setattr(ds, '_ACTIVE_RUN', run)

    class FakeMmc:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read_raw_sectors(self, _lba, _count):
            time.sleep(0.3)
            return b'\x00' * 2352

    monkeypatch.setattr('ready2rip.disc.mmc.MmcDevice', lambda _device: FakeMmc())
    started = time.monotonic()

    def stop_mmc() -> None:
        time.sleep(0.2)
        run.request_stop()

    threading.Thread(target=stop_mmc, daemon=True).start()
    with pytest.raises(ds.CalibrationCancelled):
        ds._read_cdda_span_mmc('/dev/sr0', 0, 64)
    assert time.monotonic() - started < 2.0


def _cancel_disc():
    from ready2rip.disc.probe import DiscInfo, TrackInfo

    return DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=1000)],
    )
