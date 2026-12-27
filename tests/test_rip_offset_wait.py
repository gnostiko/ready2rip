# SPDX-License-Identifier: GPL-3.0-or-later
"""Rip start waits for the first DriveOffsets.bin fetch."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
os.environ.setdefault('GTK_A11Y', 'none')

gi = pytest.importorskip('gi')
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from ready2rip.disc.enumerate import OpticalDrive
from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.drive_offsets import reset_drive_offsets_cache
from ready2rip.drive_profiles import (
    STATE_UNKNOWN,
    dump_drive_profiles,
    empty_profile,
)
from ready2rip.drive_setup import reset_drive_setup_session_skip
from ready2rip.startup_gate import RipKind, StartupGate
from ready2rip.ui.window_rip import RipActionsMixin

DRIVE = OpticalDrive(
    device='/dev/sr0',
    name='sr0',
    vendor='ASUS',
    model='BW-16D1HT',
    key='ASUS:BW-16D1HT',
    label='ASUS BW-16D1HT',
)


class _Store:
    def __init__(self) -> None:
        profile = empty_profile(vendor=DRIVE.vendor, model=DRIVE.model)
        profile['state'] = STATE_UNKNOWN
        self._snap = SimpleNamespace(
            device=DRIVE.device,
            drive_profiles=dump_drive_profiles(
                {'version': 1, 'selected': DRIVE.key, 'profiles': {DRIVE.key: profile}}
            ),
            drive_sample_offset=0,
            drive_offset_configured=False,
            drive_offset_device='',
            copy_image=False,
            verify_accuraterip=True,
        )

    def get(self):
        return self._snap

    def update(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self._snap, key, value)
        return self._snap


@pytest.fixture(autouse=True)
def _reset(monkeypatch, tmp_path):
    reset_drive_setup_session_skip()
    reset_drive_offsets_cache()
    monkeypatch.setattr('ready2rip.drive_offsets.cache_path', lambda: tmp_path / 'DriveOffsets.bin')
    monkeypatch.setattr(
        'ready2rip.disc.enumerate.enumerate_optical_drives',
        lambda **_kwargs: [DRIVE],
    )
    yield
    reset_drive_setup_session_skip()
    reset_drive_offsets_cache()


def test_rip_waits_for_offset_fetch_then_uses_listed_offset() -> None:
    from ready2rip.window import Ready2RipWindow

    store = _Store()
    started: list[int] = []
    prompts: list[str] = []
    fetches = {'n': 0}

    host = SimpleNamespace(
        store=store,
        _disc=DiscInfo(
            device=DRIVE.device,
            tracks=[TrackInfo(number=1, start_sector=0, length_sectors=1000)],
        ),
        _closed=False,
        startup_gate=StartupGate(),
        _drive_offsets_fetch_started=False,
        _drive_offsets_fetch_done=False,
        _toast=lambda _msg: None,
        _selected_track_numbers=lambda: [1],
        _require_offset_calibration=lambda: prompts.append('calibrate'),
        _start_rip_after_offset_check=lambda: started.append(int(store.get().drive_sample_offset)),
    )

    def download() -> None:
        fetches['n'] += 1
        host._drive_offsets_fetch_started = True

    host._download_drive_offsets = download
    host._drive_offsets_fetch_pending = Ready2RipWindow._drive_offsets_fetch_pending.__get__(host)
    host._continue_rip_after_drive_offsets = (
        Ready2RipWindow._continue_rip_after_drive_offsets.__get__(host)
    )
    host._start_rip = RipActionsMixin._start_rip.__get__(host)

    host._start_rip()
    host._start_rip()
    assert fetches['n'] == 1
    assert started == []
    assert prompts == []
    assert host.startup_gate.pending_rip is RipKind.MANUAL

    store.update(drive_sample_offset=6, drive_offset_configured=True)
    host._drive_offsets_fetch_done = True
    host.startup_gate.mark_offsets_finished()
    host.startup_gate.decide(needs_setup=False)
    host._continue_rip_after_drive_offsets()

    assert prompts == []
    assert started == [6]
    assert host.startup_gate.pending_rip is None
