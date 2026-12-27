# SPDX-License-Identifier: GPL-3.0-or-later
"""StartupGate transitions for offsets, Drive Setup, and queued rips."""

from __future__ import annotations

from ready2rip.startup_gate import GateState, RipKind, StartupGate


def test_offsets_finish_before_setup_goes_ready_when_drive_is_known() -> None:
    gate = StartupGate()
    assert gate.begin_loading_offsets() is True
    assert gate.state is GateState.LOADING_OFFSETS
    gate.mark_offsets_finished()
    assert gate.decide(needs_setup=False) is GateState.READY
    assert gate.decided is True
    assert gate.request_rip(RipKind.MANUAL) is True


def test_offsets_finish_after_setup_is_needed() -> None:
    gate = StartupGate()
    gate.begin_loading_offsets()
    assert gate.decide(needs_setup=True) is GateState.LOADING_OFFSETS
    gate.mark_offsets_finished()
    assert gate.decide(needs_setup=True) is GateState.NEEDS_SETUP
    gate.open_setup()
    assert gate.state is GateState.SETUP_OPEN
    assert gate.setup_dialog_open is True


def test_manual_rip_queued_during_offset_fetch() -> None:
    gate = StartupGate()
    gate.begin_loading_offsets()
    assert gate.request_rip(RipKind.MANUAL) is False
    assert gate.pending_rip is RipKind.MANUAL
    assert gate.request_rip(RipKind.MANUAL) is False
    gate.mark_offsets_finished()
    gate.decide(needs_setup=False)
    assert gate.take_ready_rip() is RipKind.MANUAL
    assert gate.pending_rip is None


def test_manual_rip_survives_offset_fetch_that_opens_setup() -> None:
    gate = StartupGate()
    gate.begin_loading_offsets()
    gate.request_rip(RipKind.MANUAL)
    gate.mark_offsets_finished()
    gate.decide(needs_setup=True)
    assert gate.take_ready_rip() is None
    assert gate.pending_rip is RipKind.MANUAL
    gate.open_setup()
    assert gate.close_setup(saved=True) is RipKind.MANUAL
    assert gate.state is GateState.READY


def test_auto_rip_queued_during_setup() -> None:
    gate = StartupGate()
    gate.decide(needs_setup=True)
    gate.open_setup()
    assert gate.request_rip(RipKind.AUTO) is False
    assert gate.pending_rip is RipKind.AUTO
    assert gate.close_setup(saved=True) is RipKind.AUTO
    assert gate.state is GateState.READY


def test_user_cancels_setup_drops_queued_rip() -> None:
    gate = StartupGate()
    gate.decide(needs_setup=True)
    gate.open_setup()
    gate.request_rip(RipKind.MANUAL)
    pending = gate.close_setup(saved=False)
    assert pending is RipKind.MANUAL
    assert gate.state is GateState.NEEDS_SETUP
    assert gate.pending_rip is None
    assert gate.take_ready_rip() is None


def test_setup_closed_without_saving_stays_needs_setup() -> None:
    gate = StartupGate()
    gate.decide(needs_setup=True)
    gate.open_setup()
    gate.close_setup(saved=False)
    assert gate.state is GateState.NEEDS_SETUP
    assert gate.setup_dialog_open is False
    assert gate.request_rip(RipKind.AUTO) is False


def test_setup_closed_after_saving_returns_to_ready() -> None:
    gate = StartupGate()
    gate.decide(needs_setup=True)
    gate.open_setup()
    assert gate.close_setup(saved=True) is None
    assert gate.state is GateState.READY
    assert gate.request_rip(RipKind.MANUAL) is True


def test_manual_rip_replaces_queued_auto_rip() -> None:
    gate = StartupGate()
    gate.begin_loading_offsets()
    gate.request_rip(RipKind.AUTO)
    gate.request_rip(RipKind.MANUAL)
    assert gate.pending_rip is RipKind.MANUAL


def test_skipped_setup_goes_ready() -> None:
    gate = StartupGate()
    gate.mark_offsets_finished()
    assert gate.decide(needs_setup=True, skipped=True) is GateState.READY


def test_mark_ready_releases_auto_rip_after_setup_was_dismissed() -> None:
    gate = StartupGate()
    gate.decide(needs_setup=True)
    gate.open_setup()
    gate.close_setup(saved=False)
    assert gate.state is GateState.NEEDS_SETUP
    assert gate.request_rip(RipKind.AUTO) is False
    assert gate.mark_ready() is True
    assert gate.state is GateState.READY
    assert gate.take_ready_rip() is RipKind.AUTO
    assert gate.mark_ready() is False
