# SPDX-License-Identifier: GPL-3.0-or-later
"""Failed or unwritten tracks never count as AccurateRip verified."""

from __future__ import annotations

import wave
from dataclasses import replace
from pathlib import Path

import pytest

from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult
from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.rip import engine as engine_mod
from ready2rip.rip.engine import RipEngine, RipJob
from ready2rip.rip.finish import apply_retry_pass, merge_retry_rip_result, retry_escalation
from ready2rip.rip.outcome import STATUS_FAILED, classify_track_statuses, evaluate_archival
from ready2rip.rip.paranoia_stats import ParanoiaStats


def _write_wav(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(44100)
        handle.writeframes(b'\x00\x00' * 2 * 588 * 75)


def _job(tmp_path: Path, **kwargs) -> RipJob:
    values = dict(
        device='/dev/sr0',
        track_numbers=[1, 2],
        output_directory=tmp_path,
        encode_format='wav',
        album=AlbumMetadata(
            title='Album',
            artist='Artist',
            tracks=[
                TrackMetadata(number=1, title='One', artist='Artist'),
                TrackMetadata(number=2, title='Two', artist='Artist'),
            ],
        ),
        filename_template='{track:02d} - {title}',
        album_folder_template='{album}',
        existing_files='overwrite',
        verify_accuraterip=True,
        offset_configured=True,
        test_and_copy=False,
        write_rip_log=False,
        write_cue_file=False,
        apply_replaygain=False,
        rip_htoa=False,
        rip_data_tracks=False,
        disc_info=DiscInfo(
            device='/dev/sr0',
            tracks=[
                TrackInfo(number=1, start_sector=0, length_sectors=75),
                TrackInfo(number=2, start_sector=75, length_sectors=75),
            ],
        ),
        disc_track_count=2,
    )
    values.update(kwargs)
    return RipJob(**values)  # type: ignore[arg-type]


def _match(number: int) -> AccurateRipResult:
    return AccurateRipResult(int(number), AccurateRipConfidence.MATCH, message='match')


def test_failed_or_unfinished_track_is_never_accuraterip_verified() -> None:
    statuses = classify_track_statuses(
        rip_mode='archival',
        ar_results=[_match(1), _match(2)],
        rip_log=None,
        failed_tracks=[1],
        requested_tracks=[1, 2],
        completed_tracks=[1],
        success=False,
    )
    assert {row.number: row.category for row in statuses} == {1: STATUS_FAILED, 2: STATUS_FAILED}


def test_failed_track_match_does_not_count_as_db_verified(tmp_path: Path) -> None:
    reasons, tiers = evaluate_archival(
        _job(tmp_path),
        ar_results=[_match(1), _match(2)],
        burst_tracks=[],
        notes=[],
        failed_tracks=[2],
    )
    assert reasons
    assert tiers.db_verified is False
    assert tiers.archival_ok is False


@pytest.mark.parametrize('write_rip_log', [False, True])
def test_pipelined_encode_failure_leaves_next_track_retryable(
    tmp_path: Path, monkeypatch, write_rip_log: bool
) -> None:
    verified: list[int] = []

    class FakeVerifier:
        fetch_error = None
        disc_in_database = False

        def __init__(self, sample_offset: int = 0) -> None:
            self.sample_offset = sample_offset

        def prepare(self, _disc) -> str:
            return 'AccurateRip ready'

        def set_total_tracks(self, _n: int) -> None:
            return None

        def verify_pcm(self, _pcm, track_number: int) -> AccurateRipResult:
            verified.append(int(track_number))
            return _match(track_number)

        def verify_wav(self, _wav, track_number: int) -> AccurateRipResult:
            return self.verify_pcm(None, track_number)

    def fake_rip(self, device, track_number, wav_path, **_kw):
        _write_wav(Path(wav_path))
        return 'secure', ParanoiaStats()

    failing = {'on': True}

    def fake_encode(self, wav_path, dests, job, **kw):
        if failing['on'] and kw.get('track_number') == 1:
            raise RuntimeError('encoder failed')
        for dest in dests:
            _write_wav(dest.out_path)
        return [dest.out_path for dest in dests]

    monkeypatch.setattr(engine_mod, 'AccurateRipVerifier', FakeVerifier)
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')
    monkeypatch.setattr(RipEngine, '_rip_track', fake_rip)
    monkeypatch.setattr(RipEngine, '_encode_wav_to_destinations', fake_encode)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])

    job = _job(tmp_path, write_rip_log=write_rip_log)
    first = RipEngine().run(job)
    assert verified == [1, 2]
    assert first.success is False
    assert {row.number: row.category for row in first.track_statuses} == {
        1: STATUS_FAILED,
        2: STATUS_FAILED,
    }
    assert first.accuraterip == []
    assert first.db_verified is False

    action = retry_escalation(first)
    assert action is not None
    assert action.track_numbers == [1, 2]

    failing['on'] = False
    retry = replace(job)
    apply_retry_pass(retry, replace(action, track_numbers=[1], rewrite_tracks=[1]))
    second = RipEngine().run(retry)
    assert second.success, second.error

    merged = merge_retry_rip_result(first, second)
    assert merged.success is False
    assert merged.archival_ok is False
    assert merged.db_verified is False
    assert merged.failed_tracks == [2]
    assert [row.track_number for row in merged.accuraterip] == [1]


def test_retry_without_audio_tracks_skips_accuraterip_lookup(tmp_path: Path, monkeypatch) -> None:
    def no_lookup(**_kw):
        raise AssertionError('no audio tracks to verify')

    monkeypatch.setattr(engine_mod, 'AccurateRipVerifier', no_lookup)
    job = _job(tmp_path, track_numbers=[], retry_pass=True, retry_album_tracks=[1, 2])
    ctx = RipEngine()._stage_setup_destinations(job, [], layout_notes=[], on_progress=None)
    assert getattr(ctx, 'ar_verifier', 'missing') is None


def test_cancelled_retry_keeps_earlier_accuraterip_results() -> None:
    from ready2rip.rip.engine_types import RipResult
    from ready2rip.rip.finish import merge_cancelled_retry_accuraterip

    previous = RipResult(
        success=False,
        accuraterip=[_match(1), AccurateRipResult(2, AccurateRipConfidence.ERROR)],
    )
    current = RipResult(success=False, cancelled=True, accuraterip=[_match(2)])
    rows = merge_cancelled_retry_accuraterip(previous, current)
    assert [(row.track_number, row.confidence) for row in rows] == [
        (1, AccurateRipConfidence.MATCH),
        (2, AccurateRipConfidence.MATCH),
    ]
