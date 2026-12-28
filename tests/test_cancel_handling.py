# SPDX-License-Identifier: GPL-3.0-or-later
"""Cancelling a rip is a cancel — not a failure, a traceback, or leftover files."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ready2rip.disc import data as data_mod
from ready2rip.disc.probe import DataTrackInfo, DiscInfo
from ready2rip.rip.engine import RipEngine
from ready2rip.rip.engine_types import RipJob
from ready2rip.rip.test_copy import run_secure_test_and_copy

_SECTOR = 2352


# --- secure test & copy -----------------------------------------------------


def test_cancel_mid_extract_is_not_a_failed_attempt(tmp_path: Path, caplog) -> None:
    """Cancel kills cd-paranoia; that must not log 'attempt 0 failed'."""
    cancelled = {'v': False}

    def extract_test(_wav: Path) -> str:
        cancelled['v'] = True  # user cancels while the extractor runs
        raise RuntimeError('secure extraction produced no file for track 1')

    def extract_copy(_wav: Path) -> str:
        raise AssertionError('copy pass must not run after a cancel')

    with caplog.at_level(logging.WARNING, logger='ready2rip.rip.test_copy'):
        result = run_secure_test_and_copy(
            test_wav=tmp_path / 't.wav',
            copy_wav=tmp_path / 'c.wav',
            max_retries=3,
            extract_test=extract_test,
            extract_copy=extract_copy,
            is_cancelled=lambda: cancelled['v'],
        )

    assert result.matched is False
    assert result.error == 'Cancelled'
    assert result.attempt_log == []
    assert not [r for r in caplog.records if 'attempt' in r.getMessage()]


def test_real_failure_still_logs_failed_attempt(tmp_path: Path, caplog) -> None:
    def extract_test(_wav: Path) -> str:
        raise RuntimeError('drive read error')

    with caplog.at_level(logging.WARNING, logger='ready2rip.rip.test_copy'):
        result = run_secure_test_and_copy(
            test_wav=tmp_path / 't.wav',
            copy_wav=tmp_path / 'c.wav',
            max_retries=0,
            extract_test=extract_test,
            extract_copy=lambda _w: 'secure',
            is_cancelled=lambda: False,
        )

    assert result.error == 'drive read error'
    assert any('attempt 0 failed' in r.getMessage() for r in caplog.records)


# --- data tracks ------------------------------------------------------------


class _FakeMmc:
    def __init__(self, *_a, **_k) -> None:
        pass

    def read_raw_sectors(self, _lba: int, count: int) -> bytes:
        return bytes(_SECTOR * count)

    def close(self) -> None:
        pass


def _track(length: int = 200) -> DataTrackInfo:
    return DataTrackInfo(number=1, start_sector=1000, length_sectors=length)


def test_failed_data_read_does_not_destroy_existing_bin(tmp_path: Path, monkeypatch) -> None:
    class FailMmc(_FakeMmc):
        def read_raw_sectors(self, _lba: int, count: int) -> bytes:
            raise RuntimeError('drive read failed')

    existing = tmp_path / 'track01.bin'
    existing.write_bytes(b'KEEP-EXISTING-BIN')
    monkeypatch.setattr(data_mod, 'MmcDevice', FailMmc)
    with pytest.raises(RuntimeError, match='drive read failed'):
        data_mod.extract_data_tracks(
            '/dev/sr0',
            [_track(64)],
            tmp_path,
            cancelled=lambda: False,
            test_and_copy=False,
        )
    assert existing.read_bytes() == b'KEEP-EXISTING-BIN'
    leftovers = [path.name for path in tmp_path.iterdir() if path.name != 'track01.bin']
    assert leftovers == []


def test_data_extract_completes_when_not_cancelled(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(data_mod, 'MmcDevice', _FakeMmc)
    out = data_mod.extract_data_tracks(
        '/dev/sr0', [_track(64)], tmp_path, cancelled=lambda: False, test_and_copy=True
    )
    assert [p.path.name for p in out] == ['track01.bin']
    assert sorted(p.name for p in tmp_path.iterdir()) == ['track01.bin']


@pytest.mark.parametrize('cancel_on_read', [3, 12])  # during test pass / copy pass
def test_cancel_leaves_no_partial_or_scratch_files(
    tmp_path: Path, monkeypatch, cancel_on_read: int
) -> None:
    reads = {'n': 0}

    class CountingMmc(_FakeMmc):
        def read_raw_sectors(self, lba: int, count: int) -> bytes:
            reads['n'] += 1
            return super().read_raw_sectors(lba, count)

    monkeypatch.setattr(data_mod, 'MmcDevice', CountingMmc)

    with pytest.raises(RuntimeError, match='Cancelled'):
        data_mod.extract_data_tracks(
            '/dev/sr0',
            [_track(200)],  # 200 sectors / 32 per batch = 7 reads per pass
            tmp_path,
            cancelled=lambda: reads['n'] >= cancel_on_read,
            test_and_copy=True,
        )

    assert list(tmp_path.iterdir()) == []


# --- engine -----------------------------------------------------------------


def _data_job(tmp_path: Path) -> RipJob:
    disc = DiscInfo(device='/dev/sr0', data_tracks=[_track()])
    return RipJob(
        device='/dev/sr0',
        track_numbers=[1],
        output_directory=tmp_path,
        disc_info=disc,
        rip_data_tracks=True,
    )


def test_data_phase_cancel_returns_nothing_instead_of_raising(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.rip import engine_extract

    eng = RipEngine()
    eng._cancelled = False

    def fake_extract(*_a, **_k):
        eng.cancel()
        raise RuntimeError('Cancelled')

    monkeypatch.setattr(engine_extract, 'extract_data_tracks', fake_extract)
    assert eng._rip_data_tracks(_data_job(tmp_path), [tmp_path], notes=[], rip_log=None) == (
        [],
        [],
    )


def test_data_phase_real_failure_still_raises(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.rip import engine_extract

    eng = RipEngine()

    def fake_extract(*_a, **_k):
        raise RuntimeError('boom')

    monkeypatch.setattr(engine_extract, 'extract_data_tracks', fake_extract)
    with pytest.raises(RuntimeError, match='Data track extract failed: boom'):
        eng._rip_data_tracks(_data_job(tmp_path), [tmp_path], notes=[], rip_log=None)


def _run_with_phase(tmp_path: Path, monkeypatch, phase) -> object:
    from ready2rip.rip import engine as engine_mod

    eng = RipEngine()
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/cd-paranoia')
    monkeypatch.setattr(eng, '_missing_encoder', lambda _fmt: None)
    monkeypatch.setattr(eng, '_probe_job_overread', lambda *_a, **_k: None)
    monkeypatch.setattr(eng, '_detect_disc_layout', lambda *_a, **_k: [])
    monkeypatch.setattr(eng, '_rip_tracks_phase', lambda *_a, **_k: phase(eng))
    job = RipJob(
        device='/dev/sr0',
        track_numbers=[1],
        output_directory=tmp_path,
        write_rip_log=False,
        rip_htoa=False,
    )
    return eng.run(job)


def test_run_reports_cancel_not_failure_when_cancelled_mid_phase(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    def phase(eng: RipEngine):
        eng.cancel()
        raise RuntimeError('secure extraction produced no file for track 1')

    with caplog.at_level(logging.ERROR, logger='ready2rip.rip.engine'):
        result = _run_with_phase(tmp_path, monkeypatch, phase)

    assert result.cancelled is True
    assert result.success is False
    assert result.error == 'Cancelled'
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]  # no traceback


def test_run_still_reports_real_failures(tmp_path: Path, monkeypatch, caplog) -> None:
    def phase(_eng: RipEngine):
        raise RuntimeError('drive exploded')

    with caplog.at_level(logging.ERROR, logger='ready2rip.rip.engine'):
        result = _run_with_phase(tmp_path, monkeypatch, phase)

    assert result.cancelled is False
    assert result.success is False
    assert result.error == 'drive exploded'
    assert any('Rip failed' in r.getMessage() for r in caplog.records)
