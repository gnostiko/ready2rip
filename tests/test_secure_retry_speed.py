# SPDX-License-Identifier: GPL-3.0-or-later
"""Secure retry read-speed step-down."""

from __future__ import annotations

from pathlib import Path

from ready2rip.rip.engine import RipEngine
from ready2rip.rip.engine_types import RipJob
from ready2rip.rip.job_extract import secure_retry_read_speed
from ready2rip.rip.paranoia_stats import ParanoiaStats
from ready2rip.rip.secure import SECURE_RETRY_SPEEDS


def test_secure_retry_speed_progression() -> None:
    assert SECURE_RETRY_SPEEDS == (8, 4)
    assert secure_retry_read_speed(0) is None
    assert secure_retry_read_speed(1) == 8
    assert secure_retry_read_speed(2) == 4
    assert secure_retry_read_speed(3) == 4


def _job(**overrides: object) -> RipJob:
    values: dict[str, object] = {
        'device': '/dev/sr0',
        'track_numbers': [1],
        'output_directory': Path('/tmp'),
        'rip_mode': 'archival',
        'burst_mode': False,
        'test_and_copy': True,
        'adaptive_secure': False,
        'test_copy_max_retries': 3,
    }
    values.update(overrides)
    return RipJob(**values)  # type: ignore[arg-type]


def _payload(marker: bytes) -> bytes:
    return b'RIFF' + marker * 80


def test_secure_track_retries_step_down_read_speed(tmp_path: Path) -> None:
    speeds: list[object] = []
    copy_calls = {'n': 0}
    engine = RipEngine()

    def fake_rip(
        device: str,
        track_number: int,
        wav_path: Path,
        **kwargs: object,
    ) -> tuple[str, ParanoiaStats]:
        speeds.append(kwargs.get('read_speed'))
        marker = b'\x11\x22'
        if wav_path.name.endswith('_copy.wav'):
            copy_calls['n'] += 1
            # First two copy passes disagree with the test WAV.
            if copy_calls['n'] < 3:
                marker = b'\x33\x44'
        wav_path.write_bytes(_payload(marker))
        return 'secure', ParanoiaStats()

    engine._rip_track = fake_rip  # type: ignore[method-assign]
    notes: list[str] = []
    extracted = engine._extract_track_secure(
        job=_job(),
        track_no=1,
        test_wav=tmp_path / 'track01_test.wav',
        copy_wav=tmp_path / 'track01_copy.wav',
        expected=None,
        sectors=75,
        defeat_cache=False,
        idx=0.0,
        report=lambda *_args, **_kwargs: None,
        notes=notes,
        adaptive_secure=False,
    )
    assert extracted.matched is True
    # Attempt 0: test + copy. Retry 1: test + copy. Retry 2: test + copy.
    assert speeds == [None, None, 8, 8, 4, 4]
    assert any('read speed 8x' in line for line in extracted.attempt_log)
    assert any('read speed 4x' in line for line in extracted.attempt_log)


def test_burst_and_fast_first_pass_keep_default_speed(tmp_path: Path) -> None:
    from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult

    speeds: list[object] = []
    modes: list[str] = []
    engine = RipEngine()

    def fake_rip(
        device: str,
        track_number: int,
        wav_path: Path,
        **kwargs: object,
    ) -> tuple[str, ParanoiaStats]:
        modes.append(str(kwargs.get('force_mode') or ''))
        speeds.append(kwargs.get('read_speed'))
        wav_path.write_bytes(_payload(b'\x11\x22'))
        return str(kwargs.get('force_mode') or 'secure'), ParanoiaStats()

    engine._rip_track = fake_rip  # type: ignore[method-assign]

    class _Verifier:
        disc_in_database = True

        def verify_wav(self, path: Path, track_number: int) -> AccurateRipResult:
            return AccurateRipResult(
                track_number=track_number,
                confidence=AccurateRipConfidence.MATCH,
            )

    burst = engine._extract_track_secure(
        job=_job(rip_mode='burst', burst_mode=True, test_and_copy=False),
        track_no=1,
        test_wav=tmp_path / 'burst_test.wav',
        copy_wav=tmp_path / 'burst_copy.wav',
        expected=None,
        sectors=75,
        defeat_cache=False,
        idx=0.0,
        report=lambda *_args, **_kwargs: None,
        notes=[],
    )
    assert burst.mode == 'burst'
    assert modes == ['burst']
    assert speeds == [None]

    speeds.clear()
    modes.clear()
    fast = engine._extract_track_secure(
        job=_job(adaptive_secure=True, verify_accuraterip=True, offset_configured=True),
        track_no=1,
        test_wav=tmp_path / 'fast_test.wav',
        copy_wav=tmp_path / 'fast_copy.wav',
        expected=None,
        sectors=75,
        defeat_cache=False,
        idx=0.0,
        report=lambda *_args, **_kwargs: None,
        notes=[],
        ar_verifier=_Verifier(),
        adaptive_secure=True,
    )
    assert fast.mode == 'fast-first-pass'
    assert modes == ['burst']
    assert speeds == [None]
