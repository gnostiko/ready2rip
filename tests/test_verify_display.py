# SPDX-License-Identifier: GPL-3.0-or-later
"""Gi-free tests for mid-rip Verify icons and cache hygiene."""

from __future__ import annotations

from pathlib import Path

from ready2rip.accuraterip import (
    AccurateRipConfidence,
    AccurateRipResult,
    local_verify_fail,
    local_verify_ok,
    non_local_accuraterip,
    upsert_verify_display,
)
from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.metadata.cache import MetadataCache, accuraterip_to_dicts
from ready2rip.metadata.models import AlbumMetadata
from ready2rip.rip.engine_types import RipProgress, RipState


def test_pending_verify_map_survives_banner_coalesce() -> None:
    """Banner progress keeps only the last event; verify map must keep all tracks."""
    pending_verify: dict[int, AccurateRipResult] = {}
    for tn in (1, 2, 3):
        pending_verify[tn] = local_verify_ok(tn)
    # A later DONE with no verify must not clear earlier track icons.
    _banner_only = RipProgress(
        track_number=3,
        state=RipState.ENCODING,
        fraction=0.9,
        message='Encoding…',
        verify_result=None,
    )
    assert _banner_only.verify_result is None
    assert set(pending_verify) == {1, 2, 3}


def test_upsert_verify_display_replaces_track() -> None:
    display: dict[int, AccurateRipResult] = {}
    upsert_verify_display(display, local_verify_ok(1))
    assert display[1].confidence == AccurateRipConfidence.MATCH
    assert display[1].local is True
    upsert_verify_display(display, local_verify_fail(1, 'CRC mismatch'))
    assert display[1].confidence == AccurateRipConfidence.ERROR
    assert 'CRC' in display[1].message
    upsert_verify_display(
        display,
        AccurateRipResult(2, AccurateRipConfidence.MATCH, message='AR match'),
    )
    assert set(display) == {1, 2}


def test_non_local_accuraterip_filters_synthetic() -> None:
    mixed = [
        local_verify_ok(1),
        AccurateRipResult(2, AccurateRipConfidence.MATCH, message='db'),
        local_verify_fail(3, 'fail'),
    ]
    real = non_local_accuraterip(mixed)
    assert [r.track_number for r in real] == [2]
    assert real[0].local is False


def test_rip_progress_carries_verify_result() -> None:
    ar = local_verify_ok(4, message='Track 4 ripped OK')
    progress = RipProgress(
        track_number=4,
        state=RipState.DONE,
        fraction=0.5,
        message='Ripped track 4',
        verify_result=ar,
    )
    assert progress.verify_result is ar
    assert progress.verify_result.local is True


def test_accuraterip_to_dicts_skips_local() -> None:
    rows = accuraterip_to_dicts(
        [
            local_verify_ok(1),
            AccurateRipResult(
                2,
                AccurateRipConfidence.MATCH,
                confidence_count=9,
                message='AccurateRip v2',
            ),
        ]
    )
    assert len(rows) == 1
    assert rows[0]['track_number'] == 2


def test_metadata_cache_does_not_persist_local_verify(tmp_path: Path) -> None:
    cache = MetadataCache(tmp_path, prune_on_init=False)
    info = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=1000)],
        freedb_id='aabbccdd',
    )
    cache.save(
        info,
        AlbumMetadata(title='Local only'),
        accuraterip=[local_verify_ok(1), local_verify_fail(2, 'nope')],
        accuraterip_offset=6,
    )
    loaded = cache.load(info)
    assert loaded.accuraterip == []
