# SPDX-License-Identifier: GPL-3.0-or-later
"""Fast First Pass: keep a single fast read only when AccurateRip matches."""

from __future__ import annotations

from pathlib import Path

import pytest

from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult
from ready2rip.rip.engine import RipEngine
from ready2rip.rip.engine_types import RipJob, _TrackExtract
from ready2rip.rip.extract_tracks import TrackPass
from ready2rip.rip.job_extract import fast_first_pass_ready
from ready2rip.rip.paranoia_stats import ParanoiaStats
from ready2rip.rip.riplog import RipLog, TrackLogEntry
from ready2rip.settings_defs import (
    RECOVERY_TIMEOUT_MINUTES,
    RIP_MODES,
    normalize_recovery_timeout_minutes,
)


def _job(**overrides: object) -> RipJob:
    values: dict[str, object] = {
        'device': '/dev/sr0',
        'track_numbers': [1],
        'output_directory': Path('/tmp'),
        'rip_mode': 'archival',
        'burst_mode': False,
        'test_and_copy': True,
        'always_test_and_copy': False,
        'verify_accuraterip': True,
        'offset_configured': True,
        'copy_image': False,
    }
    values.update(overrides)
    return RipJob(**values)  # type: ignore[arg-type]


def _payload(marker: bytes) -> bytes:
    return b'RIFF' + marker * 80


class _Verifier:
    def __init__(self, confidence: AccurateRipConfidence, *, in_database: bool = True) -> None:
        self.confidence = confidence
        self.disc_in_database = in_database
        self.checked: list[Path] = []

    def verify_wav(self, path: Path, track_number: int) -> AccurateRipResult:
        self.checked.append(path)
        assert path.is_file()
        return AccurateRipResult(track_number=track_number, confidence=self.confidence)


def _engine_with_reads(tmp_path: Path, modes: list[str]) -> RipEngine:
    engine = RipEngine()

    def fake_rip(
        device: str,
        track_number: int,
        wav_path: Path,
        **kwargs: object,
    ) -> tuple[str, ParanoiaStats]:
        force = str(kwargs.get('force_mode') or '')
        modes.append(force)
        marker = b'\x11\x22' if force == 'burst' else b'\x33\x44'
        wav_path.write_bytes(_payload(marker))
        return force or 'secure', ParanoiaStats()

    engine._rip_track = fake_rip  # type: ignore[method-assign]
    return engine


def _extract(
    engine: RipEngine,
    tmp_path: Path,
    *,
    job: RipJob,
    verifier: _Verifier | None,
    adaptive: bool,
    statuses: list[str] | None = None,
) -> _TrackExtract:
    def report(*_args: object, **kwargs: object) -> None:
        if statuses is not None and kwargs.get('message'):
            statuses.append(str(kwargs['message']))

    return engine._extract_track_secure(
        job=job,
        track_no=1,
        test_wav=tmp_path / 'track01_test.wav',
        copy_wav=tmp_path / 'track01_copy.wav',
        expected=None,
        sectors=75,
        defeat_cache=False,
        idx=0.0,
        report=report,
        notes=[],
        ar_verifier=verifier,
        fast_first_pass=adaptive,
    )


def test_rip_modes_are_secure_recovery_and_burst() -> None:
    assert [mode for mode, _label in RIP_MODES] == ['archival', 'recovery', 'burst']
    assert [label for _mode, label in RIP_MODES] == ['Secure', 'Recovery', 'Burst']
    assert [minutes for minutes, _label in RECOVERY_TIMEOUT_MINUTES] == [10, 20, 30, 0]
    assert [label for _minutes, label in RECOVERY_TIMEOUT_MINUTES] == [
        '10 Minutes',
        '20 Minutes',
        '30 Minutes',
        'No Limit',
    ]
    assert normalize_recovery_timeout_minutes(20) == 20
    assert normalize_recovery_timeout_minutes(0) == 0
    assert normalize_recovery_timeout_minutes('nope') == 20


def test_secure_defaults_keep_deprecated_keys_and_new_flags() -> None:
    pytest.importorskip('gi')
    from ready2rip.settings import AppSettings

    assert AppSettings().always_test_and_copy is False
    assert AppSettings().stop_on_failed_track is False
    assert AppSettings().recovery_track_timeout_minutes == 20
    schema = (
        Path(__file__).resolve().parents[1] / 'data' / 'io.github.gnostiko.ready2rip.gschema.xml'
    ).read_text(encoding='utf-8')
    assert '<choice value="recovery"/>' in schema
    assert 'always-test-and-copy' in schema
    assert 'stop-on-failed-track' in schema
    assert 'recovery-track-timeout-minutes' in schema
    adaptive = schema.split('adaptive-secure', 1)[1].split('</key>', 1)[0]
    fallback = schema.split('burst-fallback', 1)[1].split('</key>', 1)[0]
    assert '<default>true</default>' in adaptive
    assert '<default>false</default>' in fallback


def test_fast_first_pass_ready_requires_every_disc_condition() -> None:
    job = _job()
    assert fast_first_pass_ready(job, disc_in_database=True) is True
    assert fast_first_pass_ready(_job(always_test_and_copy=True), disc_in_database=True) is False
    assert fast_first_pass_ready(_job(verify_accuraterip=False), disc_in_database=True) is False
    assert fast_first_pass_ready(_job(offset_configured=False), disc_in_database=True) is False
    assert fast_first_pass_ready(job, disc_in_database=False) is False
    assert fast_first_pass_ready(_job(copy_image=True), disc_in_database=True) is False
    assert fast_first_pass_ready(_job(rip_mode='normal'), disc_in_database=True) is True
    assert fast_first_pass_ready(_job(rip_mode='recovery'), disc_in_database=True) is False


def test_fast_first_pass_match_skips_test_and_copy(tmp_path: Path) -> None:
    modes: list[str] = []
    engine = _engine_with_reads(tmp_path, modes)
    verifier = _Verifier(AccurateRipConfidence.MATCH)
    extracted = _extract(
        engine,
        tmp_path,
        job=_job(),
        verifier=verifier,
        adaptive=True,
    )
    assert modes == ['burst']
    assert extracted.mode == 'fast-first-pass'
    assert extracted.matched is True
    assert extracted.dual_pass is False
    assert extracted.fast_pass_fallback is False
    assert (tmp_path / 'track01_copy.wav').read_bytes() == _payload(b'\x11\x22')
    assert not (tmp_path / 'track01_fast.wav').exists()
    assert 'burst' not in TrackPass._format_extract_mode(extracted, test_and_copy=True)


def test_accuraterip_mismatch_discards_fast_wav_and_rereads(tmp_path: Path) -> None:
    modes: list[str] = []
    statuses: list[str] = []
    engine = _engine_with_reads(tmp_path, modes)
    verifier = _Verifier(AccurateRipConfidence.MISMATCH)
    extracted = _extract(
        engine,
        tmp_path,
        job=_job(),
        verifier=verifier,
        adaptive=True,
        statuses=statuses,
    )
    assert modes[0] == 'burst'
    assert modes.count('secure') >= 2
    assert extracted.mode == 'secure'
    assert extracted.dual_pass is True
    assert extracted.matched is True
    assert extracted.fast_pass_fallback is True
    assert not (tmp_path / 'track01_fast.wav').exists()
    # The discarded fast read must not become the Secure copy.
    assert (tmp_path / 'track01_copy.wav').read_bytes() == _payload(b'\x33\x44')
    assert any('Secure re-reading' in text for text in statuses)
    label = TrackPass._format_extract_mode(extracted, test_and_copy=True)
    assert 'fast first pass' in label
    assert 'test & copy' in label
    assert 'burst' not in label


def test_track_missing_from_accuraterip_falls_back_without_error(tmp_path: Path) -> None:
    modes: list[str] = []
    engine = _engine_with_reads(tmp_path, modes)
    verifier = _Verifier(AccurateRipConfidence.NOT_IN_DB)
    extracted = _extract(
        engine,
        tmp_path,
        job=_job(),
        verifier=verifier,
        adaptive=True,
    )
    assert modes[0] == 'burst'
    assert extracted.mode == 'secure'
    assert extracted.matched is True
    assert extracted.error is None
    assert extracted.fast_pass_fallback is True
    assert not (tmp_path / 'track01_fast.wav').exists()


def test_disc_gate_skips_fast_pass_when_conditions_fail(tmp_path: Path) -> None:
    for job, in_database in (
        (_job(verify_accuraterip=False), True),
        (_job(offset_configured=False), True),
        (_job(always_test_and_copy=True), True),
        (_job(), False),
    ):
        modes: list[str] = []
        engine = _engine_with_reads(tmp_path, modes)
        active = fast_first_pass_ready(job, disc_in_database=in_database)
        assert active is False
        extracted = _extract(
            engine,
            tmp_path,
            job=job,
            verifier=_Verifier(AccurateRipConfidence.MATCH, in_database=in_database),
            adaptive=active,
        )
        assert 'burst' not in modes
        assert extracted.mode == 'secure'
        assert extracted.dual_pass is True
        assert extracted.fast_pass_fallback is False


def test_riplog_notes_fast_first_pass_and_secure_reread() -> None:
    log = RipLog()
    log.configure_from_job(_job())
    log.fast_first_pass_active = True
    kept = TrackLogEntry(number=1, title='One')
    kept_extract = _TrackExtract(
        mode='fast-first-pass',
        test_crc='',
        copy_crc='abcd',
        peak=None,
        elapsed=1.0,
        stats=ParanoiaStats(),
        matched=True,
        copy_wav=Path('/tmp/track01_copy.wav'),
        test_wav=Path('/tmp/track01_test.wav'),
        dual_pass=False,
        copy_mode='fast-first-pass',
    )
    TrackPass._apply_extract_to_log(
        kept,
        extracted=kept_extract,
        sectors=75,
        expected_bytes=None,
        test_and_copy=True,
    )
    log.tracks.append(kept)

    reread = TrackLogEntry(number=2, title='Two')
    reread_extract = _TrackExtract(
        mode='secure',
        test_crc='abcd',
        copy_crc='abcd',
        peak=None,
        elapsed=2.0,
        stats=ParanoiaStats(),
        matched=True,
        copy_wav=Path('/tmp/track02_copy.wav'),
        test_wav=Path('/tmp/track02_test.wav'),
        dual_pass=True,
        test_mode='secure',
        copy_mode='secure',
        fast_pass_fallback=True,
    )
    TrackPass._apply_extract_to_log(
        reread,
        extracted=reread_extract,
        sectors=75,
        expected_bytes=None,
        test_and_copy=True,
    )
    log.tracks.append(reread)
    log.finish()
    text = log.render()
    assert 'fast first pass (AccurateRip verified)' in text
    assert 'Verified by AccurateRip on the fast first pass' in text
    assert 'secure (test & copy) after fast first pass' in text
    assert 'Secure test & copy re-extraction' in text
    assert 'burst' not in text.lower()


class _TrackVerifier:
    def __init__(self, by_track: dict[int, AccurateRipConfidence]) -> None:
        self.by_track = by_track
        self.disc_in_database = True
        self.wav_calls: list[tuple[Path, int]] = []
        self.pcm_calls: list[int] = []

    def verify_wav(self, path: Path, track_number: int) -> AccurateRipResult:
        self.wav_calls.append((path, track_number))
        assert path.is_file()
        return AccurateRipResult(
            track_number=track_number,
            confidence=self.by_track[track_number],
        )

    def verify_pcm(self, pcm: bytes, track_number: int) -> AccurateRipResult:
        self.pcm_calls.append(track_number)
        return AccurateRipResult(
            track_number=track_number,
            confidence=self.by_track[track_number],
        )


def _engine_with_track_reads(modes_by_track: dict[int, list[str]]) -> RipEngine:
    engine = RipEngine()

    def fake_rip(
        device: str,
        track_number: int,
        wav_path: Path,
        **kwargs: object,
    ) -> tuple[str, ParanoiaStats]:
        force = str(kwargs.get('force_mode') or '')
        modes_by_track.setdefault(int(track_number), []).append(force)
        marker = b'\x11\x22' if force == 'burst' else b'\x33\x44'
        wav_path.write_bytes(_payload(marker))
        return force or 'secure', ParanoiaStats()

    engine._rip_track = fake_rip  # type: ignore[method-assign]
    return engine


def _extract_and_verify(engine: RipEngine, tmp_path: Path, ctx, track_no: int) -> _TrackExtract:
    from ready2rip.rip.engine_extract import _TrackPhaseRun
    from ready2rip.rip.status_text import OverlapStatus

    extracted = engine._extract_track_secure(
        job=ctx.job,
        track_no=track_no,
        test_wav=tmp_path / f'track{track_no:02d}_test.wav',
        copy_wav=tmp_path / f'track{track_no:02d}_copy.wav',
        expected=None,
        sectors=75,
        defeat_cache=False,
        idx=0.0,
        report=lambda *_a, **_k: None,
        notes=ctx.notes,
        ar_verifier=ctx.ar_verifier,
        fast_first_pass=bool(ctx.fast_first_pass_active),
    )
    log_entry = TrackLogEntry(number=track_no, title=f'Track {track_no}')
    if ctx.rip_log is not None:
        ctx.rip_log.tracks.append(log_entry)
    run = _TrackPhaseRun(status=OverlapStatus(lambda *_a, **_k: None))
    engine._tracks_verify_and_report(
        ctx,
        run,
        track_no=track_no,
        idx=0.0,
        extracted=extracted,
        log_entry=log_entry,
        sectors=75,
        expected=None,
    )
    return extracted


def test_three_consecutive_accuraterip_misses_disable_fast_first_pass(tmp_path: Path) -> None:
    from ready2rip.rip.run_context import RipRunContext

    modes: dict[int, list[str]] = {}
    engine = _engine_with_track_reads(modes)
    verifier = _TrackVerifier({n: AccurateRipConfidence.MISMATCH for n in range(1, 5)})
    ctx = RipRunContext(
        job=_job(track_numbers=[1, 2, 3, 4]),
        ar_verifier=verifier,  # type: ignore[arg-type]
        fast_first_pass_active=True,
        rip_log=RipLog(),
    )
    assert ctx.rip_log is not None
    ctx.rip_log.fast_first_pass_active = True
    for track_no in (1, 2, 3, 4):
        _extract_and_verify(engine, tmp_path, ctx, track_no)
    assert ctx.fast_pass_misses == 3
    assert ctx.fast_first_pass_active is False
    assert modes[1][0] == 'burst'
    assert modes[2][0] == 'burst'
    assert modes[3][0] == 'burst'
    assert 'burst' not in modes[4]
    assert modes[4].count('secure') >= 2
    note = 'Fast first pass disabled after 3 consecutive AccurateRip misses'
    assert note in ctx.notes
    assert note in ctx.rip_log.notes
    assert ctx.rip_log.fast_first_pass_disabled is True
    text = ctx.rip_log.render()
    assert 'fast first pass disabled after AccurateRip misses' in text
    assert 'fast first pass on' not in text


def test_accuraterip_match_resets_fast_first_pass_miss_counter(tmp_path: Path) -> None:
    from ready2rip.rip.run_context import RipRunContext

    modes: dict[int, list[str]] = {}
    engine = _engine_with_track_reads(modes)
    verifier = _TrackVerifier(
        {
            1: AccurateRipConfidence.MISMATCH,
            2: AccurateRipConfidence.MISMATCH,
            3: AccurateRipConfidence.MATCH,
            4: AccurateRipConfidence.MISMATCH,
            5: AccurateRipConfidence.MISMATCH,
            6: AccurateRipConfidence.MISMATCH,
        }
    )
    ctx = RipRunContext(
        job=_job(track_numbers=[1, 2, 3, 4, 5, 6]),
        ar_verifier=verifier,  # type: ignore[arg-type]
        fast_first_pass_active=True,
        rip_log=RipLog(),
    )
    for track_no in (1, 2, 3, 4, 5):
        _extract_and_verify(engine, tmp_path, ctx, track_no)
    assert ctx.fast_pass_misses == 2
    assert ctx.fast_first_pass_active is True
    _extract_and_verify(engine, tmp_path, ctx, 6)
    assert modes[3] == ['burst']
    assert modes[6][0] == 'burst'
    assert ctx.fast_first_pass_active is False


def test_fast_pass_reuses_accuraterip_result_without_second_hash(tmp_path: Path) -> None:
    from ready2rip.rip.run_context import RipRunContext

    modes: dict[int, list[str]] = {}
    engine = _engine_with_track_reads(modes)
    verifier = _TrackVerifier({1: AccurateRipConfidence.MATCH})
    ctx = RipRunContext(
        job=_job(),
        ar_verifier=verifier,  # type: ignore[arg-type]
        fast_first_pass_active=True,
        rip_log=RipLog(),
    )
    extracted = _extract_and_verify(engine, tmp_path, ctx, 1)
    assert extracted.mode == 'fast-first-pass'
    assert extracted.ar_result is not None
    assert extracted.ar_result.confidence is AccurateRipConfidence.MATCH
    assert len(verifier.wav_calls) == 1
    assert verifier.pcm_calls == []
    assert ctx.ar_results == [extracted.ar_result]
    assert ctx.fast_pass_misses == 0
