# SPDX-License-Identifier: GPL-3.0-or-later
"""Startup, Drive Setup, and queued-rip state machine (no GTK imports)."""

from __future__ import annotations

from enum import Enum, auto


class GateState(Enum):
    """Explicit startup phases. Only one is current at a time."""

    LOADING_OFFSETS = auto()
    NEEDS_SETUP = auto()
    SETUP_OPEN = auto()
    READY = auto()


class RipKind(Enum):
    """Who asked for the queued rip."""

    MANUAL = auto()
    AUTO = auto()


class StartupGate:
    """One place for offset wait, Drive Setup, and a single pending rip."""

    def __init__(self) -> None:
        self.state = GateState.READY
        self.pending_rip: RipKind | None = None
        self._decided = False
        self._offsets_finished = False

    @property
    def decided(self) -> bool:
        return self._decided

    @property
    def offsets_finished(self) -> bool:
        return self._offsets_finished

    @property
    def loading_offsets(self) -> bool:
        return self.state is GateState.LOADING_OFFSETS

    @property
    def setup_dialog_open(self) -> bool:
        return self.state is GateState.SETUP_OPEN

    @property
    def ready(self) -> bool:
        return self.state is GateState.READY

    def begin_loading_offsets(self) -> bool:
        """Wait for DriveOffsets.bin unless the setup decision is already made."""
        if self._decided or self._offsets_finished:
            return False
        self.state = GateState.LOADING_OFFSETS
        return True

    def mark_offsets_finished(self) -> None:
        self._offsets_finished = True

    def decide(self, *, needs_setup: bool, skipped: bool = False) -> GateState:
        """Choose READY or NEEDS_SETUP once offsets are known."""
        if self.state is GateState.LOADING_OFFSETS and not self._offsets_finished:
            return self.state
        if self._decided and self.state is not GateState.LOADING_OFFSETS:
            return self.state
        self._decided = True
        self._offsets_finished = True
        if skipped or not needs_setup:
            self.state = GateState.READY
        else:
            self.state = GateState.NEEDS_SETUP
        return self.state

    def mark_ready(self) -> bool:
        """Move NEEDS_SETUP to READY once the active drive offset is known.

        Returns True when the state changed. An open setup dialog stays in
        SETUP_OPEN until it closes.
        """
        if self.state is not GateState.NEEDS_SETUP:
            return False
        self.state = GateState.READY
        self._decided = True
        return True

    def open_setup(self) -> None:
        """Drive Setup is on screen. Metadata and new rips wait."""
        self._decided = True
        self.state = GateState.SETUP_OPEN

    def close_setup(self, *, saved: bool) -> RipKind | None:
        """Leave Drive Setup and return the rip that was queued, if any."""
        pending = self.pending_rip
        self.pending_rip = None
        self._decided = True
        self.state = GateState.READY if saved else GateState.NEEDS_SETUP
        return pending

    def request_rip(self, kind: RipKind) -> bool:
        """True when *kind* may start now. Otherwise keep it in the pending slot."""
        if self.state is GateState.READY:
            if kind is RipKind.MANUAL and self.pending_rip is RipKind.AUTO:
                self.pending_rip = None
            return True
        if self.pending_rip is None or kind is RipKind.MANUAL:
            self.pending_rip = kind
        return False

    def note_auto_rip_scheduled(self) -> None:
        """Remember that an auto-rip timer is armed."""
        if self.pending_rip is None:
            self.pending_rip = RipKind.AUTO

    def take_ready_rip(self) -> RipKind | None:
        """Consume the pending rip when the gate is READY."""
        if self.state is not GateState.READY or self.pending_rip is None:
            return None
        kind = self.pending_rip
        self.pending_rip = None
        return kind

    def clear_auto_rip(self) -> None:
        if self.pending_rip is RipKind.AUTO:
            self.pending_rip = None

    def note_disc_removed(self) -> None:
        self.clear_auto_rip()
