# SPDX-License-Identifier: GPL-3.0-or-later
"""Rip status line stays steady while a background encode overlaps extraction."""

from __future__ import annotations

import itertools
import math
import shutil
import struct
import time
import wave
from pathlib import Path

import pytest

from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.rip import engine as engine_mod
from ready2rip.rip.engine import RipEngine, RipJob
from ready2rip.rip.engine_types import RipState
from ready2rip.rip.paranoia_stats import ParanoiaStats
from ready2rip.rip.status_text import OverlapStatus, compose_status


def test_compose_joins_drive_and_earlier_encode() -> None:
    assert (
        compose_status('Testing track 3…', 3, 'Encoding track 2 to FLAC…', 2)
        == 'Testing track 3 · Encoding track 2 to FLAC…'
    )
    assert (
        compose_status('Defeating drive cache…', 3, 'Encoding track 2…', 2)
        == 'Defeating drive cache · Encoding track 2…'
    )


def test_compose_same_track_keeps_drive_line() -> None:
    assert (
        compose_status('Finishing encode for track 4…', 4, 'Encoding track 4 to FLAC…', 4)
        == 'Finishing encode for track 4…'
    )


def test_compose_without_background_is_unchanged() -> None:
    assert compose_status('Testing track 1…', 1, '', None) == 'Testing track 1…'
    assert compose_status('', None, 'Encoding track 1…', 1) == 'Encoding track 1…'


def test_overlap_status_merges_background_heartbeats() -> None:
    seen: list[tuple[int, str, object]] = []

    def sink(track, state, **kw):
        seen.append((track, kw.get('message', ''), kw.get('verify_result')))

    status = OverlapStatus(sink)
    status(1, RipState.ENCODING, message='Encoding track 1…')
    status.encode_started(1, 'Encoding track 1…')
    status(2, RipState.RIPPING, message='Testing track 2…')
    status.background(1, RipState.ENCODING, message='Encoding track 1 to FLAC…', nudge=True)
    status(2, RipState.RIPPING, message='Copying track 2…', verify_result='vr')
    status.encode_finished(1)
    status(2, RipState.RIPPING, message='Checking CRC for track 2…')
    status(1, RipState.ENCODING, message='Finishing encode for track 1…')
    assert [m for _t, m, _v in seen] == [
        'Encoding track 1…',
        'Testing track 2 · Encoding track 1…',
        'Testing track 2 · Encoding track 1 to FLAC…',
        'Copying track 2 · Encoding track 1 to FLAC…',
        'Checking CRC for track 2…',
        'Finishing encode for track 1…',
    ]
    assert seen[3][2] == 'vr'


def test_overlap_status_ignores_stale_finish_of_other_track() -> None:
    seen: list[str] = []
    status = OverlapStatus(lambda _t, _s, **kw: seen.append(kw.get('message', '')))
    status.encode_started(2, 'Encoding track 2…')
    status.encode_finished(1)
    status(3, RipState.RIPPING, message='Testing track 3…')
    assert seen == ['Testing track 3 · Encoding track 2…']


def _phase(message: str) -> str:
    """Coarse label family, ignoring track numbers and the combined suffix."""
    head = message.split(' · ')[0]
    return head.split(' track')[0].rstrip('…')


def _flip_flops(messages: list[str]) -> int:
    """Count A → B → A returns between consecutive distinct phases."""
    phases: list[str] = []
    for m in messages:
        p = _phase(m)
        if not phases or phases[-1] != p:
            phases.append(p)
    return sum(1 for a, _b, c in zip(phases, phases[1:], phases[2:], strict=False) if a == c)


pytestmark_ffmpeg = pytest.mark.skipif(
    shutil.which('ffmpeg') is None, reason='ffmpeg not installed'
)


@pytestmark_ffmpeg
@pytest.mark.parametrize('encode_delay', [0.0, 1.2])
def test_simulated_rip_status_does_not_alternate(
    tmp_path: Path, monkeypatch, encode_delay: float
) -> None:
    """Drive a 4-track rip with a fake reader and log every status message."""
    n_tracks, secs = 4, 8
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[
            TrackInfo(number=i + 1, length_sectors=secs * 75, start_sector=150 + i * secs * 75)
            for i in range(n_tracks)
        ],
        leadout_lba=150 + n_tracks * secs * 75,
    )

    def fake_rip(self, device, track_number, wav_path, **kw):
        cb = kw.get('on_extract_progress')
        frames = bytearray()
        for i in range(44100 * secs):
            v = int(9000 * math.sin(i / (17 + track_number)))
            frames += struct.pack('<hh', v, -v)
        for step in range(8):
            time.sleep(0.04)
            if cb is not None:
                cb((step + 1) / 8)
        with wave.open(str(wav_path), 'wb') as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(44100)
            w.writeframes(bytes(frames))
        return 'secure', ParanoiaStats()

    monkeypatch.setattr(RipEngine, '_rip_track', fake_rip)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    # Do not probe the real drive (layout/data tracks would hang this unit test).
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')
    if encode_delay:
        orig_encode = RipEngine._encode

        def slow_encode(self, *args, **kwargs):
            time.sleep(encode_delay)
            return orig_encode(self, *args, **kwargs)

        monkeypatch.setattr(RipEngine, '_encode', slow_encode)

    messages: list[str] = []
    job = RipJob(
        device='/dev/sr0',
        track_numbers=list(range(1, n_tracks + 1)),
        output_directory=tmp_path,
        encode_format='flac',
        disc_info=disc,
        disc_track_count=n_tracks,
        verify_accuraterip=False,
        test_and_copy=True,
        write_rip_log=False,
        rip_htoa=False,
        apply_replaygain=False,
        rip_data_tracks=False,
    )
    result = RipEngine().run(job, on_progress=lambda p: messages.append(p.message))
    assert result.success, result.error
    assert any(m.startswith('Testing track 2') for m in messages)
    # No message ever goes back to a plain "Encoding track" line once the next
    # track's "Testing"/"Copying" has started, and phases never flip A → B → A.
    assert _flip_flops(messages) == 0, messages
    for prev, cur in itertools.pairwise(messages):
        assert not (
            prev.startswith(('Testing track', 'Copying track')) and cur.startswith('Encoding track')
        ), messages
