# SPDX-License-Identifier: GPL-3.0-or-later
"""Recovery extraction: no abort-on-skip, retries, and per-track timeout."""

from __future__ import annotations

from pathlib import Path

from ready2rip.rip.engine import RipEngine
from ready2rip.rip.engine_types import RipJob
from ready2rip.rip.job_extract import (
    job_extract_mode,
    recovery_timeout_seconds,
    sync_job_extract_flags,
)
from ready2rip.rip.outcome import compute_tiers
from ready2rip.rip.paranoia_stats import ParanoiaStats
from ready2rip.rip.riplog import RipLog, TrackLogEntry


def _job(**overrides: object) -> RipJob:
    values: dict[str, object] = {
        'device': '/dev/sr0',
        'track_numbers': [1, 2],
        'output_directory': Path('/tmp'),
        'rip_mode': 'recovery',
        'burst_mode': False,
        'test_and_copy': False,
        'recovery_timeout_minutes': 20,
        'verify_accuraterip': True,
    }
    values.update(overrides)
    job = RipJob(**values)  # type: ignore[arg-type]
    sync_job_extract_flags(job)
    return job


def test_recovery_timeout_seconds() -> None:
    assert recovery_timeout_seconds(_job(recovery_timeout_minutes=20)) == 1200
    assert recovery_timeout_seconds(_job(recovery_timeout_minutes=0)) is None
    job = _job()
    assert job_extract_mode(job) == 'recovery'
    assert job.test_and_copy is False
    assert job.min_wav_size_ratio == 0.90


def test_recovery_extract_uses_recovery_mode_and_timeout(tmp_path: Path) -> None:
    calls: list[dict[str, object]] = []
    engine = RipEngine()

    def fake_run(
        device: str,
        track_number: int,
        wav_path: Path,
        **kwargs: object,
    ) -> ParanoiaStats:
        calls.append(dict(kwargs))
        wav_path.write_bytes(b'RIFF' + b'\x00' * 200)
        return ParanoiaStats()

    engine._run_cdparanoia = fake_run  # type: ignore[method-assign]
    engine._assert_wav_ok = lambda *_a, **_k: None  # type: ignore[method-assign]
    wav = tmp_path / 'track01.wav'
    mode, _stats = engine._rip_track(
        '/dev/sr0',
        1,
        wav,
        job=_job(recovery_timeout_minutes=10),
        expected_bytes=None,
        min_ratio=0.90,
        force_mode='recovery',
        expected_sectors=75,
    )
    assert mode == 'recovery'
    assert calls
    assert calls[0]['mode'] == 'recovery'
    assert 1 <= int(calls[0]['timeout']) <= 600


def test_recovery_retries_slower_speeds_after_failure(tmp_path: Path) -> None:
    speeds: list[object] = []
    engine = RipEngine()

    def fake_run(
        device: str,
        track_number: int,
        wav_path: Path,
        **kwargs: object,
    ) -> ParanoiaStats:
        speeds.append(kwargs.get('read_speed'))
        if kwargs.get('read_speed') is None:
            raise RuntimeError('stalled')
        wav_path.write_bytes(b'RIFF' + b'\x00' * 200)
        return ParanoiaStats()

    engine._run_cdparanoia = fake_run  # type: ignore[method-assign]
    engine._assert_wav_ok = lambda *_a, **_k: None  # type: ignore[method-assign]
    mode, _stats = engine._rip_track(
        '/dev/sr0',
        1,
        tmp_path / 'track01.wav',
        job=_job(recovery_timeout_minutes=0),
        force_mode='recovery',
        min_ratio=0.90,
    )
    assert mode == 'recovery'
    assert speeds == [None, 8]


def test_recovery_no_limit_passes_no_timeout(tmp_path: Path) -> None:
    timeouts: list[object] = []
    engine = RipEngine()

    def fake_run(
        device: str,
        track_number: int,
        wav_path: Path,
        **kwargs: object,
    ) -> ParanoiaStats:
        timeouts.append(kwargs.get('timeout'))
        wav_path.write_bytes(b'RIFF' + b'\x00' * 200)
        return ParanoiaStats()

    engine._run_cdparanoia = fake_run  # type: ignore[method-assign]
    engine._assert_wav_ok = lambda *_a, **_k: None  # type: ignore[method-assign]
    engine._rip_track(
        '/dev/sr0',
        1,
        tmp_path / 'track01.wav',
        job=_job(recovery_timeout_minutes=0),
        force_mode='recovery',
        min_ratio=0.90,
    )
    assert timeouts == [None]


def test_recovery_outcome_is_never_secure_ok() -> None:
    tiers = compute_tiers(
        _job(),
        ar_results=[],
        burst_tracks=[],
        fail_reasons=[],
    )
    assert tiers.secure_ok is False
    assert 'Recovery' in tiers.summary
    assert 'Secure OK' not in tiers.summary


def test_riplog_labels_recovery_and_burst() -> None:
    recovery = RipLog()
    recovery.configure_from_job(_job())
    recovery.tracks.append(TrackLogEntry(number=1, title='One'))
    recovery.tracks[0].extract_mode = 'Recovery'
    text = recovery.render()
    assert 'Recovery' in text
    assert 'Burst (no error recovery)' not in text.split('Read:')[1].splitlines()[0]

    burst_job = _job(rip_mode='burst')
    burst = RipLog()
    burst.configure_from_job(burst_job)
    entry = TrackLogEntry(number=1, title='One')
    entry.extract_mode = 'Burst (no error recovery)'
    burst.tracks.append(entry)
    burst_text = burst.render()
    assert 'Burst (no error recovery)' in burst_text


def test_stop_on_failed_track_records_early_stop() -> None:
    from types import SimpleNamespace

    from ready2rip.rip.extract_tracks import TrackPass
    from ready2rip.rip.run_context import RipRunContext

    engine = RipEngine()
    job = _job(rip_mode='archival', stop_on_failed_track=True, test_and_copy=True)
    sync_job_extract_flags(job)
    ctx = RipRunContext(job=job)
    run = SimpleNamespace(status=lambda *_a, **_k: None, pool=None, album_dir=None, rg_tracker=None)
    engine._tracks_finish_pending = lambda *_a, **_k: None  # type: ignore[method-assign]
    stopped = TrackPass._tracks_stop_after_failure(
        engine,
        ctx,
        run,  # type: ignore[arg-type]
        track_no=2,
        idx=1.0,
        log_entry=SimpleNamespace(status='', notes=[]),
        reason='secure extract failed',
    )
    assert stopped is False
    assert ctx.early_stop_track == 2
    assert any('Stopped after track 2' in note for note in ctx.notes)
    assert engine._tracks_should_stop_on_failure(job) is True
    assert engine._tracks_should_stop_on_failure(_job(rip_mode='recovery')) is False


def test_spot_check_timestamps_dedupe_each_second_and_honor_limit() -> None:
    from ready2rip.rip.paranoia_stats import WORDS_PER_SECTOR

    def _frame(sector: int, extra: int = 0) -> int:
        return sector * WORDS_PER_SECTOR + extra

    clamped = ParanoiaStats()
    clamped.suspicious_frames = [
        _frame(1000 + 72 * 75),
        _frame(1000 + 165 * 75),
        _frame(10),
    ]
    assert clamped.spot_check_timestamps(track_start_sector=1000) == [
        '00:00',
        '01:12',
        '02:45',
    ]

    stats = ParanoiaStats()
    start = 200
    stats.suspicious_frames = [
        _frame(start + 75, 1),
        _frame(start + 75, 40),
        _frame(start + 76, 2),
        _frame(start + 150),
        _frame(start + 225),
    ]
    assert stats.spot_check_timestamps(track_start_sector=start) == [
        '00:01',
        '00:02',
        '00:03',
    ]
    assert stats.spot_check_timestamps(track_start_sector=start, limit=2) == [
        '00:01',
        '00:02',
    ]
    lines = stats.summary_lines(track_start_sector=start)
    spot = next(line for line in lines if line.startswith('Spot-check positions'))
    correction = next(line for line in lines if line.startswith('Error correction'))
    assert spot.index(':') == correction.index(':')
    assert '00:01, 00:02, 00:03' in spot


def test_classify_track_statuses() -> None:
    from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult
    from ready2rip.rip.outcome import (
        STATUS_ACCURATERIP,
        STATUS_BURST,
        STATUS_FAILED,
        STATUS_RECOVERED,
        STATUS_SECURE,
        classify_track_statuses,
    )

    def _log_with(entries: list[TrackLogEntry]) -> RipLog:
        log = RipLog()
        log.tracks.extend(entries)
        return log

    secure = TrackLogEntry(number=1, extract_mode='secure (test & copy)', status='OK')
    recovered = TrackLogEntry(
        number=2,
        extract_mode='Recovery',
        status='finished with errors',
        had_errors=True,
        hard_errors=2,
        repair=1,
    )
    burst = TrackLogEntry(number=3, extract_mode='burst', status='OK')
    failed = TrackLogEntry(number=4, extract_mode='secure', status='FAILED')
    matched = TrackLogEntry(number=5, extract_mode='secure', status='OK')

    statuses = classify_track_statuses(
        rip_mode='archival',
        ar_results=[AccurateRipResult(5, AccurateRipConfidence.MATCH)],
        rip_log=_log_with([secure, matched]),
        failed_tracks=[],
        requested_tracks=[1, 5],
    )
    by_number = {row.number: row for row in statuses}
    assert by_number[1].category == STATUS_SECURE
    assert by_number[1].label == 'Secure'
    assert by_number[5].category == STATUS_ACCURATERIP
    assert by_number[5].label == 'AccurateRip Verified'

    recovered_rows = classify_track_statuses(
        rip_mode='recovery',
        ar_results=[],
        rip_log=_log_with([recovered]),
        requested_tracks=[2],
    )
    assert recovered_rows[0].category == STATUS_RECOVERED
    assert recovered_rows[0].label == 'Recovered (3 errors)'

    burst_rows = classify_track_statuses(
        rip_mode='burst',
        ar_results=[],
        rip_log=_log_with([burst]),
        burst_tracks=[3],
        requested_tracks=[3],
    )
    assert burst_rows[0].category == STATUS_BURST
    assert burst_rows[0].label == 'Burst'

    failed_rows = classify_track_statuses(
        rip_mode='archival',
        ar_results=[],
        rip_log=_log_with([failed]),
        failed_tracks=[4],
        requested_tracks=[4, 6],
        success=False,
    )
    failed_by = {row.number: row for row in failed_rows}
    assert failed_by[4].category == STATUS_FAILED
    assert failed_by[4].label == 'Failed'
    assert failed_by[6].category == STATUS_FAILED

    no_log = classify_track_statuses(
        rip_mode='archival',
        ar_results=[],
        rip_log=None,
        failed_tracks=[2],
        requested_tracks=[1, 2],
        success=False,
        completed_tracks=[1],
    )
    no_log_by = {row.number: row for row in no_log}
    assert no_log_by[1].category == STATUS_SECURE
    assert no_log_by[2].category == STATUS_FAILED


def test_recovery_truncation_is_logged_and_named_in_verify_tooltip(tmp_path: Path) -> None:
    from ready2rip.rip.engine_types import _TrackExtract
    from ready2rip.rip.extract_tracks import TrackPass
    from ready2rip.rip.secure import RECOVERY_MIN_WAV_RATIO, wav_size_minimum
    from ready2rip.verify_mark import verify_tooltip

    expected = 10_000
    kept = wav_size_minimum(expected, RECOVERY_MIN_WAV_RATIO) + 20
    assert kept < expected
    wav = tmp_path / 'track01_copy.wav'
    wav.write_bytes(b'R' * kept)
    assert TrackPass._recovery_wav_truncated(wav, expected) is True
    full = tmp_path / 'track01_full.wav'
    full.write_bytes(b'R' * expected)
    assert TrackPass._recovery_wav_truncated(full, expected) is False

    entry = TrackLogEntry(number=1, title='One')
    extracted = _TrackExtract(
        mode='recovery',
        test_crc='',
        copy_crc='abcd',
        peak=None,
        elapsed=1.0,
        stats=ParanoiaStats(),
        matched=True,
        copy_wav=wav,
        test_wav=wav,
        dual_pass=False,
        expected_wav_bytes=expected,
        truncated=True,
    )
    TrackPass._apply_extract_to_log(
        entry,
        extracted=extracted,
        sectors=75,
        expected_bytes=expected,
        test_and_copy=False,
    )
    assert entry.truncated is True
    assert any('shorter than the TOC length' in note for note in entry.notes)
    tip = verify_tooltip('Recovered', None, truncated=True)
    assert 'Recovery truncated' in tip
