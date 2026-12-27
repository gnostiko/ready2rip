# SPDX-License-Identifier: GPL-3.0-or-later
"""SettingsStore snapshot cache behaviour (requires PyGObject)."""

from __future__ import annotations

import pytest

gi = pytest.importorskip('gi')
gi.require_version('Gio', '2.0')
gi.require_version('GLib', '2.0')

from ready2rip.settings import SettingsStore


def test_settings_store_update_visible_on_next_get() -> None:
    store = SettingsStore()
    before = store.get().auto_eject
    store.update(auto_eject=not before)
    assert store.get().auto_eject is (not before)


def test_settings_store_get_returns_independent_copies() -> None:
    store = SettingsStore()
    first = store.get()
    original_device = first.device
    first.device = '/dev/mutated-by-caller'
    assert store.get().device == original_device


def test_settings_store_repeated_get_matches() -> None:
    store = SettingsStore()
    a = store.get()
    b = store.get()
    assert a == b


def _two_drive_profiles() -> str:
    from ready2rip.drive_profiles import (
        SOURCE_DETECTED,
        STATE_CONFIRMED,
        dump_drive_profiles,
        empty_profile,
    )

    first = empty_profile(vendor='ASUS', model='BW-16D1HT')
    first.update(
        sample_offset=6,
        source=SOURCE_DETECTED,
        state=STATE_CONFIRMED,
        overread_lead_in=True,
        overread_lead_out=False,
        overread_probed=True,
    )
    second = empty_profile(vendor='PIONEER', model='DVD-RW')
    second.update(
        sample_offset=48,
        source=SOURCE_DETECTED,
        state=STATE_CONFIRMED,
        overread_lead_in=False,
        overread_lead_out=True,
        overread_probed=True,
    )
    return dump_drive_profiles(
        {
            'version': 1,
            'selected': 'ASUS:BW-16D1HT',
            'profiles': {
                'ASUS:BW-16D1HT': first,
                'PIONEER:DVD-RW': second,
            },
        }
    )


def _patch_two_drives(monkeypatch) -> None:
    from ready2rip.disc.enumerate import OpticalDrive

    drives = [
        OpticalDrive(
            device='/dev/sr0',
            name='sr0',
            vendor='ASUS',
            model='BW-16D1HT',
            key='ASUS:BW-16D1HT',
            label='ASUS BW-16D1HT',
        ),
        OpticalDrive(
            device='/dev/sr1',
            name='sr1',
            vendor='PIONEER',
            model='DVD-RW',
            key='PIONEER:DVD-RW',
            label='PIONEER DVD-RW',
        ),
    ]
    monkeypatch.setattr(
        'ready2rip.disc.enumerate.enumerate_optical_drives',
        lambda **_kwargs: drives,
    )
    monkeypatch.setattr(
        'ready2rip.drive_offsets.lookup_listed_offset',
        lambda *_args, **_kwargs: None,
    )


def test_update_device_rehydrates_the_selected_drive(monkeypatch) -> None:
    from ready2rip.settings import AppSettings

    _patch_two_drives(monkeypatch)
    store = SettingsStore.__new__(SettingsStore)
    store._settings = None
    store._snapshot = None
    store._window_state = (1000, 700, False)
    store._release_details_expanded = False
    store._memory = AppSettings(
        device='/dev/sr0',
        drive_profiles=_two_drive_profiles(),
        drive_sample_offset=6,
        drive_offset_configured=True,
        drive_offset_device='/dev/sr0',
        drive_overread_lead_in=True,
        drive_overread_lead_out=False,
        drive_overread_probed=True,
        drive_overread_device='/dev/sr0',
    )

    switched = store.update(device='/dev/sr1')
    assert switched.device == '/dev/sr1'
    assert switched.drive_sample_offset == 48
    assert switched.drive_offset_configured is True
    assert switched.drive_overread_lead_in is False
    assert switched.drive_overread_lead_out is True
    assert switched.drive_overread_probed is True
    assert switched.drive_overread_device == '/dev/sr1'
    cached = store.get()
    assert cached.drive_sample_offset == 48
    assert cached.drive_overread_lead_out is True
    assert cached.drive_offset_device == '/dev/sr1'


def test_release_details_expanded_memory_fallback() -> None:
    """In-memory fallback (no GSettings) still stores the expander state."""
    store = SettingsStore.__new__(SettingsStore)
    store._settings = None
    store._release_details_expanded = False
    assert store.load_release_details_expanded() is False
    store.save_release_details_expanded(True)
    assert store.load_release_details_expanded() is True
