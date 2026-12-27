# SPDX-License-Identifier: GPL-3.0-or-later
"""Drive Setup blocks auto-rip and offset-fetch rip resume."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
os.environ.setdefault('GTK_A11Y', 'none')

gi = pytest.importorskip('gi')
gi.require_version('Gtk', '4.0')

from ready2rip.startup_gate import GateState, RipKind, StartupGate
from ready2rip.ui.window_drive import DriveMonitorMixin


def test_auto_rip_does_not_start_while_drive_setup_is_open() -> None:
    started: list[str] = []
    gate = StartupGate()
    gate.decide(needs_setup=True)
    gate.open_setup()
    host = SimpleNamespace(
        store=SimpleNamespace(
            get=lambda: SimpleNamespace(auto_rip=True, auto_lookup_metadata=False)
        ),
        startup_gate=gate,
        _ripping=False,
        _auto_rip_disc_key=None,
        _auto_rip_id=None,
        _disc=SimpleNamespace(tracks=[object()]),
        _ids=None,
        _toast=lambda _msg: started.append('toast'),
        _start_rip=lambda: started.append('rip'),
        _disc_identity_key=lambda *_args: 'disc',
    )
    DriveMonitorMixin._maybe_schedule_auto_rip(host, 'disc')
    assert started == []
    assert gate.pending_rip is RipKind.AUTO
    assert gate.state is GateState.SETUP_OPEN

    start = None

    def capture_timeout(_delay, callback):
        nonlocal start
        start = callback
        return 1

    import ready2rip.ui.window_drive as drive_mod

    original = drive_mod.GLib.timeout_add
    drive_mod.GLib.timeout_add = capture_timeout
    try:
        gate.close_setup(saved=True)
        gate.pending_rip = None
        DriveMonitorMixin._maybe_schedule_auto_rip(host, 'disc')
        gate.open_setup()
        assert start is not None
        start()
    finally:
        drive_mod.GLib.timeout_add = original
    assert 'rip' not in started
    assert host._auto_rip_disc_key is None
    assert gate.pending_rip is RipKind.AUTO


def test_offset_fetch_resume_waits_while_drive_setup_is_open() -> None:
    from ready2rip.window import Ready2RipWindow

    started: list[str] = []
    gate = StartupGate()
    gate.begin_loading_offsets()
    gate.request_rip(RipKind.MANUAL)
    gate.mark_offsets_finished()
    gate.decide(needs_setup=True)
    gate.open_setup()
    host = SimpleNamespace(
        startup_gate=gate,
        _closed=False,
        _start_rip=lambda: started.append('rip'),
    )
    Ready2RipWindow._continue_rip_after_drive_offsets(host)
    assert started == []
    assert gate.pending_rip is RipKind.MANUAL

    assert gate.close_setup(saved=True) is RipKind.MANUAL
    assert gate.ready is True
    gate.pending_rip = RipKind.MANUAL
    Ready2RipWindow._continue_rip_after_drive_offsets(host)
    assert started == ['rip']
    assert gate.pending_rip is None
