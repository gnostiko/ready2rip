# SPDX-License-Identifier: GPL-3.0-or-later
"""First launch waits for DriveOffsets.bin before deciding Drive Setup."""

from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest

from ready2rip.disc.enumerate import OpticalDrive
from ready2rip.drive_offsets import reset_drive_offsets_cache
from ready2rip.drive_profiles import (
    STATE_LISTED,
    STATE_UNKNOWN,
    dump_drive_profiles,
    empty_profile,
    parse_drive_profiles,
)
from ready2rip.drive_setup import needs_drive_setup, reset_drive_setup_session_skip
from ready2rip.http_util import HttpResponse

DRIVE = OpticalDrive(
    device='/dev/sr0',
    name='sr0',
    vendor='ASUS',
    model='BW-16D1HT',
    rev='A1',
    serial='',
    key='ASUS:BW-16D1HT',
    label='ASUS BW-16D1HT',
)


def _record(offset: int, text: str) -> bytes:
    payload = text.encode('ascii')[:32].ljust(32, b'\x00')
    return struct.pack('<h', offset) + payload + (b'\x00' * 35)


class _Store:
    def __init__(self) -> None:
        profile = empty_profile(label=DRIVE.label, vendor=DRIVE.vendor, model=DRIVE.model)
        profile['state'] = STATE_UNKNOWN
        self._snap = SimpleNamespace(
            device=DRIVE.device,
            drive_profiles=dump_drive_profiles(
                {'version': 1, 'selected': DRIVE.key, 'profiles': {DRIVE.key: profile}}
            ),
            drive_sample_offset=0,
            drive_offset_configured=False,
            drive_offset_device='',
        )

    def get(self):
        return self._snap

    def update(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self._snap, key, value)
        return self._snap

    def invalidate(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _reset_session():
    reset_drive_setup_session_skip()
    reset_drive_offsets_cache()
    yield
    reset_drive_setup_session_skip()
    reset_drive_offsets_cache()


def test_first_launch_waits_for_offset_fetch_before_drive_setup(tmp_path, monkeypatch) -> None:
    pytest.importorskip('gi')
    from ready2rip.application import Application

    cache = tmp_path / 'DriveOffsets.bin'
    monkeypatch.setattr('ready2rip.drive_offsets.cache_path', lambda: cache)
    monkeypatch.setattr(
        'ready2rip.disc.enumerate.enumerate_optical_drives',
        lambda **_kwargs: [DRIVE],
    )
    valid = _record(6, 'ASUS     - BW-16D1HT')
    monkeypatch.setattr(
        'ready2rip.drive_offsets.http_get_bytes',
        lambda *_args, **_kwargs: HttpResponse(body=valid, final_url='http://example.test'),
    )

    app = Application()
    store = _Store()
    app._store = store
    opened = {'setup': False}

    class _Win:
        def set_drive_setup_open(self, is_open: bool) -> None:
            opened['setup'] = bool(is_open)

        def present_drive_setup(self) -> None:
            opened['setup'] = True

    win = _Win()
    app._maybe_show_drive_setup(win)
    assert app.startup_gate.loading_offsets is True
    assert app.startup_gate.decided is False
    assert opened['setup'] is False
    assert needs_drive_setup(store) is True

    from ready2rip.drive_offsets import load_drive_offsets, lookup_listed_offset
    from ready2rip.drive_profiles import apply_listed_offset, ensure_profile_for_drive

    load_drive_offsets(download=True)
    data = parse_drive_profiles(store.get().drive_profiles)
    profile = ensure_profile_for_drive(data, DRIVE)
    listed = lookup_listed_offset(DRIVE.vendor, DRIVE.model, download=False)
    apply_listed_offset(profile, listed)
    store.update(
        drive_profiles=dump_drive_profiles(data),
        drive_sample_offset=6,
        drive_offset_configured=True,
    )

    app.startup_gate.mark_offsets_finished()
    app._maybe_show_drive_setup(win)
    saved = parse_drive_profiles(store.get().drive_profiles)['profiles'][DRIVE.key]
    assert saved['state'] == STATE_LISTED
    assert saved['sample_offset'] == 6
    assert needs_drive_setup(store) is False
    assert app.startup_gate.ready is True
    assert opened['setup'] is False
