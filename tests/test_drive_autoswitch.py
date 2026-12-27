# SPDX-License-Identifier: GPL-3.0-or-later
"""Auto-selecting a drive refreshes offset and overread rows."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
os.environ.setdefault('GTK_A11Y', 'none')

gi = pytest.importorskip('gi')
gi.require_version('Gtk', '4.0')

from ready2rip.disc.enumerate import OpticalDrive


def test_sync_connected_drives_refreshes_offset_and_overread(monkeypatch) -> None:
    from ready2rip.window import Ready2RipWindow

    first = OpticalDrive(
        device='/dev/sr0',
        name='sr0',
        vendor='ASUS',
        model='BW-16D1HT',
        key='ASUS:BW-16D1HT',
        label='ASUS BW-16D1HT',
    )
    second = OpticalDrive(
        device='/dev/sr1',
        name='sr1',
        vendor='PIONEER',
        model='DVD-RW',
        key='PIONEER:DVD-RW',
        label='PIONEER DVD-RW',
    )
    monkeypatch.setattr(
        'ready2rip.disc.enumerate.enumerate_optical_drives',
        lambda **_kwargs: [second],
    )
    monkeypatch.setattr(
        'ready2rip.disc.enumerate.pick_active_drive',
        lambda *_args, **_kwargs: second,
    )

    refreshed = {'picker': 0, 'calibration': 0, 'overread': 0}

    class _Store:
        def __init__(self) -> None:
            self.device = first.device

        def get(self):
            return SimpleNamespace(device=self.device)

        def update(self, **kwargs):
            if 'device' in kwargs:
                self.device = kwargs['device']
            return self.get()

    prefs = SimpleNamespace(
        refresh_drive_picker=lambda: refreshed.__setitem__('picker', refreshed['picker'] + 1),
        update_calibration_row=lambda: refreshed.__setitem__(
            'calibration', refreshed['calibration'] + 1
        ),
    )
    host = SimpleNamespace(
        store=_Store(),
        prefs=prefs,
        _device=first.device,
        update_overread_row=lambda: refreshed.__setitem__('overread', refreshed['overread'] + 1),
    )
    chosen = Ready2RipWindow._sync_connected_drives(host)
    assert chosen == '/dev/sr1'
    assert host.store.device == '/dev/sr1'
    assert refreshed == {'picker': 1, 'calibration': 1, 'overread': 1}
