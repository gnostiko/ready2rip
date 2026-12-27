# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared mutable state for a single rip / Copy Image run."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ready2rip.accuraterip import AccurateRipResult, AccurateRipVerifier
from ready2rip.i18n import _
from ready2rip.replaygain import ReplayGainTracker
from ready2rip.rip.engine_types import (
    EmbedArtworkSet,
    RipJob,
    RipResult,
    TrackReportFn,
)
from ready2rip.rip.outcome import finish_result
from ready2rip.rip.riplog import RipLog


@dataclass
class RipRunContext:
    """Holds per-run state shared across rip-engine stages and mixins."""

    job: RipJob
    report: TrackReportFn | Callable[..., None] = field(
        default_factory=lambda: lambda *_a, **_k: None
    )
    rip_log: RipLog | None = None
    tmp_path: Path | None = None

    outputs: list[Path] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    ar_results: list[AccurateRipResult] = field(default_factory=list)
    burst_tracks: list[int] = field(default_factory=list)
    test_copy_mismatches: list[int] = field(default_factory=list)
    skipped_unverified: list[int] = field(default_factory=list)

    album_dir: Path | None = None
    cover_path: Path | None = None
    htoa_ripped: bool = False
    primary_audio_dir: Path | None = None
    embed_art: EmbedArtworkSet = field(default_factory=EmbedArtworkSet)

    # Per-track rip path
    tracks: list[int] = field(default_factory=list)
    defeat_cache: bool = False
    expected_sizes: dict[int, int] = field(default_factory=dict)
    ar_verifier: AccurateRipVerifier | None = None
    # Disc-level Fast First Pass gate, decided after the AccurateRip lookup.
    adaptive_secure_active: bool = False
    disc_track_count: int = 0
    unit_index: float = 0.0
    total_units: float = 1.0
    track_output_pairs: list[tuple[int, Path]] = field(default_factory=list)
    data_output_pairs: list[tuple[int, Path]] = field(default_factory=list)
    htoa_path: Path | None = None
    htoa_paths: list[Path] = field(default_factory=list)
    htoa_info: Any | None = None
    rg_tracker: ReplayGainTracker | None = None

    def finish(self, success: bool, **overrides: Any) -> RipResult:
        """Build a :class:`RipResult` from context state plus *overrides*."""
        kwargs: dict[str, Any] = {
            'success': success,
            'outputs': self.outputs,
            'album_dir': self.album_dir,
            'ar_results': self.ar_results,
            'notes': self.notes,
            'burst_tracks': self.burst_tracks,
            'rip_log': self.rip_log,
            'cover_path': self.cover_path,
            'htoa_ripped': self.htoa_ripped,
            'test_copy_mismatches': self.test_copy_mismatches,
            'log_dir': self.primary_audio_dir,
            'track_count': self._primary_track_count(),
        }
        kwargs.update(overrides)
        return finish_result(**kwargs)

    def _primary_track_count(self) -> int:
        """Primary CD audio tracks for this run, excluding HTOA and copies."""
        if bool(getattr(self.job, 'copy_image', False)):
            disc = getattr(self.job, 'disc_info', None)
            count = int(getattr(disc, 'track_count', 0) or 0)
            if count <= 0:
                count = int(getattr(self.job, 'disc_track_count', 0) or 0)
            return max(0, count)
        return len([number for number in self.tracks if int(number) > 0])

    def cancelled(self, **overrides: Any) -> RipResult:
        """Finish as a user cancel."""
        return self.finish(
            False,
            cancelled=True,
            error=_('Cancelled'),
            archival_ok=False,
            **overrides,
        )

    def failed(self, exc: BaseException | str, **overrides: Any) -> RipResult:
        """Finish as a hard failure (or cancel when ``cancelled=True`` is passed)."""
        return self.finish(
            False,
            error=str(exc),
            archival_ok=False,
            **overrides,
        )

    def close_rg_tracker(self) -> None:
        """Close an open ReplayGain tracker if present."""
        if self.rg_tracker is not None:
            self.rg_tracker.close()
            self.rg_tracker = None
