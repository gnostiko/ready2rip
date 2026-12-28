# SPDX-License-Identifier: GPL-3.0-or-later
"""TrackExtractor: HTOA, per-track, and low-level extract collaborators."""

from __future__ import annotations

from typing import Any

from ready2rip.disc.data import extract_data_tracks
from ready2rip.disc.htoa import extract_htoa
from ready2rip.rip.engine_state import EngineCollaborator, collaborator_owns
from ready2rip.rip.extract_htoa import HtoaExtractor, _HtoaExtractState
from ready2rip.rip.extract_runner import ExtractRunner
from ready2rip.rip.extract_tracks import TrackPass, _TrackPhaseRun

# Re-export names tests import from this module.
__all__ = [
    'TrackExtractor',
    '_HtoaExtractState',
    '_TrackPhaseRun',
    'extract_data_tracks',
    'extract_htoa',
]


class TrackExtractor(EngineCollaborator):
    """Extract audio tracks, HTOA, and data tracks for one rip engine."""

    def __init__(self, engine: Any, state) -> None:
        super().__init__(engine, state)
        self.htoa = HtoaExtractor(engine, state)
        self.tracks = TrackPass(engine, state)
        self.runner = ExtractRunner(engine, state)

    def owns(self, name: str) -> bool:
        if collaborator_owns(self, name):
            return True
        return any(collaborator_owns(part, name) for part in (self.htoa, self.tracks, self.runner))

    def __getattr__(self, name: str) -> Any:
        for part in (self.htoa, self.tracks, self.runner):
            if collaborator_owns(part, name):
                return getattr(part, name)
        return super().__getattr__(name)
