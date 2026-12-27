# SPDX-License-Identifier: GPL-3.0-or-later
"""Deferred migration, lookup deferral, and gate recovery after setup."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

gi = pytest.importorskip('gi')
gi.require_version('Gtk', '4.0')

from ready2rip.disc.enumerate import OpticalDrive
from ready2rip.drive_profiles import profiles_need_migration
from ready2rip.settings import AppSettings, _hydrate_drive_profiles
from ready2rip.startup_gate import GateState, RipKind, StartupGate

ORIGINAL = OpticalDrive(
    device='/dev/sr1',
    name='sr1',
    vendor='ASUS',
    model='BW-16D1HT',
    key='ASUS:BW-16D1HT',
    label='ASUS BW-16D1HT',
)
OTHER = OpticalDrive(
    device='/dev/sr0',
    name='sr0',
    vendor='PIONEER',
    model='DVD-RW',
    key='PIONEER:DVD-RW',
    label='PIONEER DVD-RW',
)


def test_deferred_migration_does_not_stamp_the_other_drive(monkeypatch) -> None:
    connected = {'drives': [OTHER]}
    monkeypatch.setattr(
        'ready2rip.drive_profiles.enumerate_optical_drives',
        lambda **_kwargs: connected['drives'],
    )
    monkeypatch.setattr(
        'ready2rip.disc.enumerate.enumerate_optical_drives',
        lambda **_kwargs: connected['drives'],
    )
    monkeypatch.setattr('ready2rip.drive_profiles._probe_orphan_drive', lambda _device: None)
    monkeypatch.setattr(
        'ready2rip.drive_offsets.lookup_listed_offset',
        lambda *_args, **_kwargs: None,
    )

    snap = AppSettings(
        device='/dev/sr1',
        drive_profiles='{}',
        drive_sample_offset=6,
        drive_offset_configured=True,
        drive_offset_device='/dev/sr1',
    )
    hydrated = _hydrate_drive_profiles(None, snap)
    assert hydrated.drive_sample_offset == 6
    assert hydrated.drive_offset_configured is True
    assert hydrated.drive_offset_device == '/dev/sr1'
    assert profiles_need_migration(hydrated.drive_profiles)
    assert 'PIONEER:DVD-RW' not in (hydrated.drive_profiles or '')

    connected['drives'] = [ORIGINAL]
    migrated = _hydrate_drive_profiles(None, hydrated)
    assert profiles_need_migration(migrated.drive_profiles) is False
    assert migrated.drive_sample_offset == 6
    assert migrated.drive_offset_configured is True
    assert 'ASUS:BW-16D1HT' in migrated.drive_profiles


def _metadata_host(gate: StartupGate):
    os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
    os.environ.setdefault('GTK_A11Y', 'none')
    gi = pytest.importorskip('gi')
    gi.require_version('Gtk', '4.0')
    from ready2rip.ui.window_metadata import MetadataActionsMixin

    started: list[str] = []
    shown: list[object] = []
    host = SimpleNamespace(
        startup_gate=gate,
        _ripping=False,
        _disc=SimpleNamespace(tracks=[object()], track_count=1),
        _ids=SimpleNamespace(musicbrainz_discid='disc'),
        _looking_up=False,
        _pending_auto_lookup=False,
        _lookup_generation=1,
        _lookup_client=object(),
        store=SimpleNamespace(get=lambda: SimpleNamespace(use_musicbrainz=True)),
        _dismiss_lookup_toast=lambda: None,
        _set_lookup_controls_sensitive=lambda _sensitive: None,
        _toast=lambda *_a, **_k: None,
        _start_disc_meta_enrich=lambda **_k: None,
        _apply_album=lambda *_a, **_k: started.append('apply'),
        _show_picker=lambda pool: shown.append(pool),
    )
    host._start_metadata_lookup = MetadataActionsMixin._start_metadata_lookup.__get__(host)
    host._on_lookup_finished = MetadataActionsMixin._on_lookup_finished.__get__(host)
    host._resume_pending_auto_lookup = MetadataActionsMixin._resume_pending_auto_lookup.__get__(
        host
    )
    return host, started, shown


def test_lookup_waits_while_offsets_are_loading() -> None:
    gate = StartupGate()
    gate.begin_loading_offsets()
    host, started, _shown = _metadata_host(gate)
    host._start_metadata_lookup()
    assert host._pending_auto_lookup is True
    assert host._looking_up is False
    assert started == []

    gate.mark_offsets_finished()
    gate.decide(needs_setup=False)
    resumed: list[str] = []
    host._start_metadata_lookup = lambda: resumed.append('lookup')
    host._resume_pending_auto_lookup()
    assert host._pending_auto_lookup is False
    assert resumed == ['lookup']


def test_lookup_finish_does_not_open_picker_over_drive_setup() -> None:
    gate = StartupGate()
    gate.decide(needs_setup=True)
    gate.open_setup()
    host, started, shown = _metadata_host(gate)
    pool = [SimpleNamespace(release_id='a'), SimpleNamespace(release_id='b')]
    host._on_lookup_finished(1, pool, None, None)
    assert shown == []
    assert started == []
    assert host._pending_auto_lookup is True
    assert gate.state is GateState.SETUP_OPEN


def test_offset_ready_schedules_auto_rip_after_setup_dismiss(monkeypatch) -> None:
    os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
    os.environ.setdefault('GTK_A11Y', 'none')
    gi = pytest.importorskip('gi')
    gi.require_version('Gtk', '4.0')
    from ready2rip.ui.window_drive import DriveMonitorMixin

    monkeypatch.setattr('ready2rip.ui.window_drive.needs_drive_setup', lambda _store: False)
    scheduled: list[str] = []
    gate = StartupGate()
    gate.decide(needs_setup=True)
    gate.open_setup()
    gate.close_setup(saved=False)
    gate.request_rip(RipKind.AUTO)
    host = SimpleNamespace(
        store=SimpleNamespace(get=lambda: SimpleNamespace(auto_rip=True)),
        startup_gate=gate,
        _closed=False,
        _disc=SimpleNamespace(tracks=[object()]),
        _ids=None,
        _start_rip=lambda: scheduled.append('rip'),
        _disc_identity_key=lambda *_args: 'disc',
        _maybe_schedule_auto_rip=lambda key: scheduled.append(key),
    )
    DriveMonitorMixin._note_drive_offset_ready(host)
    assert gate.state is GateState.READY
    assert gate.pending_rip is None
    assert scheduled == ['disc']
