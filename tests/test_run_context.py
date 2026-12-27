# SPDX-License-Identifier: GPL-3.0-or-later
"""RipRunContext result helpers."""

from __future__ import annotations

from pathlib import Path

from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.rip.engine_types import RipJob
from ready2rip.rip.run_context import RipRunContext


def _job(**kwargs) -> RipJob:
    values = {
        'device': '/dev/sr0',
        'track_numbers': [1, 2],
        'output_directory': Path('/tmp/music'),
    }
    values.update(kwargs)
    return RipJob(**values)


def test_finish_counts_selected_audio_tracks() -> None:
    ctx = RipRunContext(job=_job(), tracks=[1, 0, 2])
    result = ctx.finish(True)
    assert result.success is True
    assert result.track_count == 2


def test_copy_image_track_count_uses_disc() -> None:
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[
            TrackInfo(number=1, length_sectors=100, start_sector=0),
            TrackInfo(number=2, length_sectors=100, start_sector=100),
        ],
    )
    ctx = RipRunContext(job=_job(copy_image=True, disc_info=disc, track_numbers=[1]))
    assert ctx.finish(True).track_count == 2


def test_cancelled_and_failed_results() -> None:
    ctx = RipRunContext(job=_job(), tracks=[1])
    cancelled = ctx.cancelled()
    assert cancelled.success is False
    assert cancelled.cancelled is True
    failed = ctx.failed('drive busy')
    assert failed.success is False
    assert failed.error == 'drive busy'
    assert failed.cancelled is False


def test_close_rg_tracker_clears_handle() -> None:
    closed = {'n': 0}

    class _Tracker:
        def close(self) -> None:
            closed['n'] += 1

    ctx = RipRunContext(job=_job())
    ctx.rg_tracker = _Tracker()  # type: ignore[assignment]
    ctx.close_rg_tracker()
    assert closed['n'] == 1
    assert ctx.rg_tracker is None
    ctx.close_rg_tracker()
