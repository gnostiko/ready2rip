# SPDX-License-Identifier: GPL-3.0-or-later
"""Secure test-and-copy session helper (no optical hardware)."""

from __future__ import annotations

from pathlib import Path

from ready2rip.rip.test_copy import run_secure_test_and_copy, run_secure_test_copy_session


def _write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def test_match_on_first_pass(tmp_path: Path) -> None:
    test_wav = tmp_path / 't.wav'
    copy_wav = tmp_path / 'c.wav'
    pcm = b'RIFF' + b'\x01\x02' * 200

    def extract_test(dest: Path) -> str:
        _write(dest, pcm)
        return 'secure'

    def extract_copy(dest: Path) -> str:
        _write(dest, pcm)
        return 'secure'

    result = run_secure_test_and_copy(
        test_wav=test_wav,
        copy_wav=copy_wav,
        max_retries=2,
        extract_test=extract_test,
        extract_copy=extract_copy,
        label='track 1',
    )
    assert result.matched is True
    assert result.test_crc == result.copy_crc
    assert result.test_crc
    assert any('CRC match' in line for line in result.attempt_log)


def test_retry_then_match(tmp_path: Path) -> None:
    test_wav = tmp_path / 't.wav'
    copy_wav = tmp_path / 'c.wav'
    good = b'RIFF' + b'\x11\x22' * 200
    bad = b'RIFF' + b'\x33\x44' * 200
    calls = {'n': 0}

    def extract_test(dest: Path) -> str:
        _write(dest, good)
        return 'secure'

    def extract_copy(dest: Path) -> str:
        calls['n'] += 1
        _write(dest, bad if calls['n'] == 1 else good)
        return 'secure'

    mismatches: list[tuple[str, str, int]] = []
    result = run_secure_test_and_copy(
        test_wav=test_wav,
        copy_wav=copy_wav,
        max_retries=2,
        extract_test=extract_test,
        extract_copy=extract_copy,
        on_mismatch=lambda t, c, a: mismatches.append((t, c, a)),
        label='track 2',
    )
    assert result.matched is True
    assert len(mismatches) == 1
    assert mismatches[0][2] == 0
    assert any('CRC MISMATCH' in line for line in result.attempt_log)
    assert any('CRC match' in line for line in result.attempt_log)


def test_exhaust_retries_stays_unmatched(tmp_path: Path) -> None:
    test_wav = tmp_path / 't.wav'
    copy_wav = tmp_path / 'c.wav'
    good = b'RIFF' + b'\xaa\xbb' * 200
    bad = b'RIFF' + b'\xcc\xdd' * 200

    def extract_test(dest: Path) -> str:
        _write(dest, good)
        return 'secure'

    def extract_copy(dest: Path) -> str:
        _write(dest, bad)
        return 'secure'

    result = run_secure_test_and_copy(
        test_wav=test_wav,
        copy_wav=copy_wav,
        max_retries=1,
        extract_test=extract_test,
        extract_copy=extract_copy,
        label='HTOA',
    )
    assert result.matched is False
    assert result.mode == 'secure'
    assert result.test_crc
    assert result.copy_crc
    assert result.test_crc != result.copy_crc
    assert 'CRC mismatch' in (result.error or '')


def test_reuse_initial_test_skips_first_extract(tmp_path: Path) -> None:
    test_wav = tmp_path / 't.wav'
    copy_wav = tmp_path / 'c.wav'
    pcm = b'RIFF' + b'\x10\x20' * 150
    _write(test_wav, pcm)
    test_calls = {'n': 0}

    def extract_test(dest: Path) -> str:
        test_calls['n'] += 1
        _write(dest, pcm)
        return 'secure'

    def extract_copy(dest: Path) -> str:
        _write(dest, pcm)
        return 'secure'

    result = run_secure_test_and_copy(
        test_wav=test_wav,
        copy_wav=copy_wav,
        max_retries=0,
        extract_test=extract_test,
        extract_copy=extract_copy,
        reuse_initial_test=True,
        label='HTOA',
    )
    assert result.matched is True
    assert test_calls['n'] == 0


def test_copy_exception_fails_the_attempt(tmp_path: Path) -> None:
    test_wav = tmp_path / 't.wav'
    copy_wav = tmp_path / 'c.wav'
    pcm = b'RIFF' + b'\x55\x66' * 120
    _write(test_wav, pcm)

    def extract_copy(_dest: Path) -> str:
        raise RuntimeError('secure copy failed')

    result = run_secure_test_and_copy(
        test_wav=test_wav,
        copy_wav=copy_wav,
        max_retries=0,
        extract_test=lambda d: (_write(d, pcm), 'secure')[1],
        extract_copy=extract_copy,
        reuse_initial_test=True,
        label='HTOA',
    )
    assert result.matched is False
    assert result.mode == 'secure'
    assert result.error == 'secure copy failed'


def test_session_adapter_steps_retry_speed_and_keeps_both_wavs(tmp_path: Path) -> None:
    test_wav = tmp_path / 't.wav'
    copy_wav = tmp_path / 'c.wav'
    good = b'RIFF' + b'\x11\x22' * 200
    bad = b'RIFF' + b'\x33\x44' * 200
    speeds: list[int | None] = []
    copy_calls = {'n': 0}

    def extract_test(dest: Path, _attempt: int, read_speed: int | None) -> str:
        speeds.append(read_speed)
        _write(dest, good)
        return 'secure'

    def extract_copy(dest: Path, _attempt: int, read_speed: int | None) -> str:
        speeds.append(read_speed)
        copy_calls['n'] += 1
        _write(dest, bad if copy_calls['n'] == 1 else good)
        return 'secure'

    result = run_secure_test_copy_session(
        test_wav=test_wav,
        copy_wav=copy_wav,
        max_retries=2,
        label='HTOA',
        extract_test=extract_test,
        extract_copy=extract_copy,
        defeat_cache=False,
    )
    assert result.matched is True
    assert speeds == [None, None, 8, 8]
    assert any('read speed 8x' in line for line in result.attempt_log)
    assert test_wav.is_file()
    assert copy_wav.is_file()


def test_secure_pass_aborted_rejects_hard_errors_and_short_nonzero_exits(tmp_path: Path) -> None:
    from ready2rip.rip.extract_runner import ExtractRunner
    from ready2rip.rip.paranoia_stats import ParanoiaStats

    wav = tmp_path / 't.wav'
    wav.write_bytes(b'RIFF' + b'\0' * 5000)
    aborted = (
        ParanoiaStats(exit_code=1, skips=2, finished=True),
        ParanoiaStats(exit_code=0, readerrs=1, finished=True),
        ParanoiaStats(exit_code=1, cacheerrs=3, finished=False),
    )
    for stats in aborted:
        assert ExtractRunner._secure_pass_aborted(stats, wav, 10_000) is True
    assert (
        ExtractRunner._secure_pass_aborted(
            ParanoiaStats(exit_code=0, finished=True),
            wav,
            10_000,
        )
        is False
    )


def test_stop_off_continues_after_secure_extract_error(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from ready2rip.rip.engine import RipEngine
    from ready2rip.rip.engine_types import RipJob
    from ready2rip.rip.extract_tracks import TrackPass
    from ready2rip.rip.job_extract import sync_job_extract_flags
    from ready2rip.rip.run_context import RipRunContext

    job = RipJob(
        device='/dev/sr0',
        track_numbers=[1, 2],
        output_directory=tmp_path,
        rip_mode='archival',
        stop_on_failed_track=False,
        verify_accuraterip=False,
        existing_files='overwrite',
    )
    sync_job_extract_flags(job)
    engine = RipEngine()
    ctx = RipRunContext(job=job, tmp_path=tmp_path)
    test_wav = tmp_path / 'track01_test.wav'
    copy_wav = tmp_path / 'track01_copy.wav'
    test_wav.write_bytes(b'RIFF')
    copy_wav.write_bytes(b'RIFF')
    encoded: list[int] = []

    def boom(**_kwargs):
        raise RuntimeError('secure extract failed')

    engine._extract_track_secure = boom  # type: ignore[method-assign]
    engine._tracks_queue_encode = lambda *_a, **_k: encoded.append(1)  # type: ignore[method-assign]
    engine._tracks_skip_existing = lambda *_a, **_k: False  # type: ignore[method-assign]
    run = SimpleNamespace(
        status=lambda *_a, **_k: None,
        pool=None,
        pending=None,
        album_dir=None,
        rg_tracker=None,
    )
    continued = TrackPass._tracks_process_one(
        engine,
        ctx,
        run,  # type: ignore[arg-type]
        track_no=1,
        idx=0.0,
    )
    assert continued is True
    assert ctx.failed_tracks == [1]
    assert encoded == []
    assert not test_wav.exists()
    assert not copy_wav.exists()


def test_stop_off_continues_after_test_copy_mismatch(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from ready2rip.rip.engine import RipEngine
    from ready2rip.rip.engine_types import RipJob, _TrackExtract
    from ready2rip.rip.extract_tracks import TrackPass
    from ready2rip.rip.job_extract import sync_job_extract_flags
    from ready2rip.rip.paranoia_stats import ParanoiaStats
    from ready2rip.rip.run_context import RipRunContext

    job = RipJob(
        device='/dev/sr0',
        track_numbers=[1, 2],
        output_directory=tmp_path,
        rip_mode='archival',
        stop_on_failed_track=False,
        verify_accuraterip=False,
        existing_files='overwrite',
    )
    sync_job_extract_flags(job)
    engine = RipEngine()
    ctx = RipRunContext(job=job, tmp_path=tmp_path)
    test_wav = tmp_path / 'track02_test.wav'
    copy_wav = tmp_path / 'track02_copy.wav'
    test_wav.write_bytes(b'RIFF-test')
    copy_wav.write_bytes(b'RIFF-copy')
    encoded: list[int] = []
    extracted = _TrackExtract(
        mode='secure',
        test_crc='aaaa',
        copy_crc='bbbb',
        peak=None,
        elapsed=1.0,
        stats=ParanoiaStats(),
        matched=False,
        copy_wav=copy_wav,
        test_wav=test_wav,
        error='track 2 test/copy CRC mismatch',
        dual_pass=True,
    )
    engine._extract_track_secure = lambda **_k: extracted  # type: ignore[method-assign]
    engine._tracks_queue_encode = lambda *_a, **_k: encoded.append(2)  # type: ignore[method-assign]
    engine._tracks_skip_existing = lambda *_a, **_k: False  # type: ignore[method-assign]
    run = SimpleNamespace(
        status=lambda *_a, **_k: None,
        pool=None,
        pending=None,
        album_dir=None,
        rg_tracker=None,
    )
    continued = TrackPass._tracks_process_one(
        engine,
        ctx,
        run,  # type: ignore[arg-type]
        track_no=2,
        idx=1.0,
    )
    assert continued is True
    assert ctx.failed_tracks == [2]
    assert ctx.test_copy_mismatches == [2]
    assert encoded == []
    assert not test_wav.exists()
    assert not copy_wav.exists()


def test_secure_test_copy_extraction_error_is_not_a_crc_mismatch(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from ready2rip.rip.engine import RipEngine
    from ready2rip.rip.engine_types import RipJob
    from ready2rip.rip.extract_tracks import TrackPass
    from ready2rip.rip.job_extract import sync_job_extract_flags
    from ready2rip.rip.paranoia_stats import ParanoiaStats
    from ready2rip.rip.riplog import RipLog
    from ready2rip.rip.run_context import RipRunContext

    job = RipJob(
        device='/dev/sr0',
        track_numbers=[1],
        output_directory=tmp_path,
        rip_mode='archival',
        stop_on_failed_track=False,
        verify_accuraterip=False,
        existing_files='overwrite',
    )
    sync_job_extract_flags(job)
    assert job.test_and_copy and not job.burst_mode
    job.test_copy_max_retries = 1
    engine = RipEngine()
    rip_log = RipLog()
    ctx = RipRunContext(job=job, tmp_path=tmp_path, rip_log=rip_log, defeat_cache=False)
    passes: list[str] = []

    def fake_rip(_device, _track_no, dest: Path, **_kwargs):
        passes.append(dest.name)
        if dest.name.endswith('_copy.wav'):
            raise RuntimeError('drive read error during copy pass')
        _write(dest, b'RIFF' + b'\x01\x02' * 200)
        return 'secure', ParanoiaStats()

    engine._rip_track = fake_rip  # type: ignore[method-assign]
    engine._tracks_skip_existing = lambda *_a, **_k: False  # type: ignore[method-assign]
    verified: list = []

    def status(*_args, **kwargs) -> None:
        if kwargs.get('verify_result') is not None:
            verified.append(kwargs['verify_result'])

    run = SimpleNamespace(status=status, pool=None, pending=None, album_dir=None, rg_tracker=None)
    continued = TrackPass._tracks_process_one(
        engine,
        ctx,
        run,  # type: ignore[arg-type]
        track_no=1,
        idx=0.0,
    )
    assert continued is True
    assert passes.count('track01_copy.wav') == 2
    assert ctx.failed_tracks == [1]
    assert ctx.test_copy_mismatches == []
    assert len(verified) == 1
    assert verified[0].crc_verified is not False
    assert verified[0].message == 'drive read error during copy pass'
    entry = rip_log.tracks[0]
    assert entry.status == 'FAILED'
    assert entry.crc_verified is None
    assert 'drive read error during copy pass' in entry.notes
    rip_log.finish()
    text = rip_log.render()
    assert 'Copy FAILED' in text
    assert 'CRCs differ' not in text


def test_extraction_error_on_retry_drops_earlier_mismatch_crcs(tmp_path: Path) -> None:
    calls = {'n': 0}

    def extract_test(dest: Path) -> str:
        _write(dest, b'RIFF' + b'\x11\x22' * 200)
        return 'secure'

    def extract_copy(dest: Path) -> str:
        calls['n'] += 1
        if calls['n'] > 1:
            raise RuntimeError('copy pass failed')
        _write(dest, b'RIFF' + b'\x33\x44' * 200)
        return 'secure'

    result = run_secure_test_and_copy(
        test_wav=tmp_path / 't.wav',
        copy_wav=tmp_path / 'c.wav',
        max_retries=1,
        extract_test=extract_test,
        extract_copy=extract_copy,
    )
    assert result.matched is False
    assert result.error == 'copy pass failed'
    assert result.copy_crc == ''


def test_stop_on_failed_track_continues_after_accuraterip_mismatch(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult
    from ready2rip.rip.engine import RipEngine
    from ready2rip.rip.engine_types import RipJob, _TrackExtract
    from ready2rip.rip.extract_tracks import TrackPass
    from ready2rip.rip.job_extract import sync_job_extract_flags
    from ready2rip.rip.paranoia_stats import ParanoiaStats
    from ready2rip.rip.run_context import RipRunContext

    job = RipJob(
        device='/dev/sr0',
        track_numbers=[1, 2],
        output_directory=tmp_path,
        rip_mode='archival',
        stop_on_failed_track=True,
        verify_accuraterip=True,
        existing_files='overwrite',
    )
    sync_job_extract_flags(job)
    engine = RipEngine()
    ctx = RipRunContext(job=job, tmp_path=tmp_path)
    copy_wav = tmp_path / 'track01_copy.wav'
    test_wav = tmp_path / 'track01_test.wav'
    copy_wav.write_bytes(b'RIFF-copy')
    test_wav.write_bytes(b'RIFF-test')
    encoded: list[int] = []
    extracted = _TrackExtract(
        mode='secure',
        test_crc='aaaa',
        copy_crc='aaaa',
        peak=None,
        elapsed=1.0,
        stats=ParanoiaStats(),
        matched=True,
        copy_wav=copy_wav,
        test_wav=test_wav,
        error=None,
        dual_pass=True,
    )

    def fake_verify(ctx, run, *, track_no, **_kwargs):
        ctx.ar_results.append(
            AccurateRipResult(track_no, AccurateRipConfidence.MISMATCH, crc_verified=True)
        )

    engine._extract_track_secure = lambda **_k: extracted  # type: ignore[method-assign]
    engine._tracks_verify_and_report = fake_verify  # type: ignore[method-assign]
    engine._tracks_queue_encode = lambda *_a, **_k: encoded.append(1)  # type: ignore[method-assign]
    engine._tracks_skip_existing = lambda *_a, **_k: False  # type: ignore[method-assign]
    engine._tracks_skip_encode_existing = lambda *_a, **_k: False  # type: ignore[method-assign]
    run = SimpleNamespace(
        status=lambda *_a, **_k: None,
        pool=None,
        pending=None,
        album_dir=None,
        rg_tracker=None,
    )
    continued = TrackPass._tracks_process_one(
        engine,
        ctx,
        run,  # type: ignore[arg-type]
        track_no=1,
        idx=0.0,
    )
    assert engine._tracks_verification_failed(ctx, 1) is False
    assert continued is True
    assert ctx.failed_tracks == []
    assert ctx.early_stop_track is None
    assert encoded == [1]


def test_failed_sector_repair_continues_slower_retries(tmp_path: Path) -> None:
    from ready2rip.rip.sector_repair import SectorRepairResult

    test_wav = tmp_path / 't.wav'
    copy_wav = tmp_path / 'c.wav'
    good = b'RIFF' + b'\x11\x22' * 200
    bad = b'RIFF' + b'\x33\x44' * 200
    copy_calls = {'n': 0}
    repair_calls = {'n': 0}

    def extract_test(dest: Path) -> str:
        _write(dest, good)
        return 'secure'

    def extract_copy(dest: Path) -> str:
        copy_calls['n'] += 1
        _write(dest, bad if copy_calls['n'] < 3 else good)
        return 'secure'

    def repair(_test: Path, _copy: Path) -> SectorRepairResult:
        repair_calls['n'] += 1
        return SectorRepairResult(
            attempted=True,
            declined=False,
            repaired=False,
            error='sector repair found no consensus',
            log_lines=['Sector repair could not recover 00:00 after 6 reads'],
        )

    result = run_secure_test_and_copy(
        test_wav=test_wav,
        copy_wav=copy_wav,
        max_retries=2,
        extract_test=extract_test,
        extract_copy=extract_copy,
        unlink_test_after_crc=False,
        repair_mismatch=repair,
        label='track 4',
    )
    assert repair_calls['n'] == 2
    assert copy_calls['n'] == 3
    assert result.matched is True
    assert result.sector_repaired is False
    assert result.test_crc == result.copy_crc
    assert any('Sector repair could not recover' in line for line in result.attempt_log)
    assert any('CRC match' in line for line in result.attempt_log)
