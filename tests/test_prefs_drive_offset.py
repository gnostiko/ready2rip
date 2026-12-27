# SPDX-License-Identifier: GPL-3.0-or-later
"""Preferences Sample Offset row follows the selected drive."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
os.environ.setdefault('GTK_A11Y', 'none')

gi = pytest.importorskip('gi')
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk

from ready2rip.drive_profiles import (
    SOURCE_DETECTED,
    STATE_CONFIRMED,
    dump_drive_profiles,
    empty_profile,
)
from ready2rip.ui.prefs_controller import PreferencesController


def _profiles() -> str:
    first = empty_profile(vendor='ASUS', model='BW-16D1HT')
    first.update(sample_offset=6, source=SOURCE_DETECTED, state=STATE_CONFIRMED)
    second = empty_profile(vendor='PIONEER', model='DVD-RW')
    second.update(sample_offset=48, source=SOURCE_DETECTED, state=STATE_CONFIRMED)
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


class _Store:
    def __init__(self) -> None:
        self.manual_saves: list[int] = []
        self._snap = SimpleNamespace(
            device='/dev/sr0',
            drive_profiles=_profiles(),
            drive_sample_offset=6,
            drive_offset_configured=True,
            drive_offset_device='/dev/sr0',
        )

    def get(self):
        return self._snap

    def update(self, **kwargs):
        if 'drive_sample_offset' in kwargs and 'device' not in kwargs:
            self.manual_saves.append(int(kwargs['drive_sample_offset']))
        if kwargs.get('device') == '/dev/sr1':
            self._snap.device = '/dev/sr1'
            self._snap.drive_sample_offset = 48
            self._snap.drive_offset_device = '/dev/sr1'
            data_selected = 'PIONEER:DVD-RW'
            profiles = _profiles()
            # Keep the hydrated offset the switch is expected to show.
            self._snap.drive_profiles = profiles.replace(
                '"selected":"ASUS:BW-16D1HT"',
                f'"selected":"{data_selected}"',
            )
        else:
            for key, value in kwargs.items():
                setattr(self._snap, key, value)
        return self._snap


def test_switching_drives_refreshes_sample_offset_without_manual_save(monkeypatch) -> None:
    if not Gtk.init_check():
        pytest.skip('GTK display is unavailable')
    Adw.init()
    monkeypatch.setattr('ready2rip.ui.prefs_controller.sync_gsettings', lambda: None, raising=False)

    store = _Store()
    window = SimpleNamespace(
        current_device='/dev/sr0',
        set_device=lambda device: setattr(window, 'current_device', device),
        refresh_disc=lambda **_kwargs: None,
        update_overread_row=lambda: None,
        get_display=lambda: None,
        schedule_overread_probe=lambda: None,
    )
    prefs = PreferencesController.__new__(PreferencesController)
    prefs.store = store
    prefs.window = window
    prefs._syncing_offset = False
    prefs._setup_btn = Gtk.Button()
    prefs._setup_row = Adw.ExpanderRow(title='Detect Sample Offset')
    prefs._setup_ok_icon = Gtk.Image()
    prefs._offset_row = Adw.SpinRow(
        title='Sample Offset',
        adjustment=Gtk.Adjustment(value=6, lower=-2940, upper=2940, step_increment=1),
        digits=0,
    )
    prefs._offset_row.connect('changed', prefs._on_offset_changed)

    combo = Adw.ComboRow()
    combo.set_model(Gtk.StringList.new(['ASUS', 'PIONEER']))
    prefs._drive_combo_devices = ['/dev/sr0', '/dev/sr1']
    combo.set_selected(1)
    prefs._on_drive_combo_changed(combo)

    assert int(prefs._offset_row.get_value()) == 48
    assert store.manual_saves == []
    assert store.get().drive_sample_offset == 48
