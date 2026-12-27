# SPDX-License-Identifier: GPL-3.0-or-later
"""Fast First Pass: keep a single fast read only when AccurateRip matches."""

from __future__ import annotations

from pathlib import Path

import pytest

from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult
from ready2rip.rip.engine import RipEngine
from ready2rip.rip.engine_extract import ExtractMixin
from ready2rip.rip.engine_types import RipJob, _TrackExtract
from ready2rip.rip.job_build import job_from_settings
from ready2rip.rip.job_extract import adaptive_secure_ready
from ready2rip.rip.outcome import archival_fail_reasons, compute_tiers, evaluate_archival
from ready2rip.rip.paranoia_stats import ParanoiaStats
from ready2rip.rip.riplog import RipLog, TrackLogEntry
from ready2rip.settings_defs import RIP_MODES, fast_first_pass_shown


def _job(**overrides: object) -> RipJob:
    values: dict[str, object] = {
        'device': '/dev/sr0',
        'track_numbers': [1],
        'output_directory': Path('/tmp'),
        'rip_mode': 'archival',
        'burst_mode': False,
        'test_and_copy': True,
        'adaptive_secure': True,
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
        adaptive_secure=adaptive,
    )


def test_rip_modes_are_secure_and_burst() -> None:
    assert [mode for mode, _label in RIP_MODES] == ['archival', 'burst']
    assert [label for _mode, label in RIP_MODES] == ['Secure', 'Burst']


def test_secure_defaults_enable_fast_first_pass() -> None:
    from pathlib import Path

    pytest.importorskip('gi')
    from ready2rip.settings import AppSettings

    assert AppSettings().adaptive_secure is True
    assert AppSettings().burst_fallback is False
    schema = (
        Path(__file__).resolve().parents[1] / 'data' / 'io.github.gnostiko.ready2rip.gschema.xml'
    ).read_text(encoding='utf-8')
    adaptive = schema.split('adaptive-secure', 1)[1].split('</key>', 1)[0]
    fallback = schema.split('burst-fallback', 1)[1].split('</key>', 1)[0]
    assert '<default>true</default>' in adaptive
    assert '<default>false</default>' in fallback


def test_fast_first_pass_row_shown_only_for_secure_with_accuraterip() -> None:
    assert fast_first_pass_shown('archival', True) is True
    assert fast_first_pass_shown('archival', False) is False
    assert fast_first_pass_shown('burst', True) is False
    # Legacy Normal is treated as Secure.
    assert fast_first_pass_shown('normal', True) is True


def test_adaptive_secure_ready_requires_every_disc_condition() -> None:
    job = _job()
    assert adaptive_secure_ready(job, disc_in_database=True) is True
    assert adaptive_secure_ready(_job(adaptive_secure=False), disc_in_database=True) is False
    assert adaptive_secure_ready(_job(verify_accuraterip=False), disc_in_database=True) is False
    assert adaptive_secure_ready(_job(offset_configured=False), disc_in_database=True) is False
    assert adaptive_secure_ready(job, disc_in_database=False) is False
    assert adaptive_secure_ready(_job(copy_image=True), disc_in_database=True) is False
    assert adaptive_secure_ready(_job(rip_mode='normal'), disc_in_database=True) is True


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
    assert 'burst' not in ExtractMixin._format_extract_mode(extracted, test_and_copy=True)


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
    label = ExtractMixin._format_extract_mode(extracted, test_and_copy=True)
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
        (_job(), False),
    ):
        modes: list[str] = []
        engine = _engine_with_reads(tmp_path, modes)
        active = adaptive_secure_ready(job, disc_in_database=in_database)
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


def test_outcome_counts_fast_first_pass_as_secure() -> None:
    job = _job()
    results = [
        AccurateRipResult(track_number=1, confidence=AccurateRipConfidence.MATCH),
    ]
    notes: list[str] = []
    reasons, tiers = evaluate_archival(
        job,
        ar_results=results,
        burst_tracks=[],
        notes=notes,
    )
    assert reasons == []
    assert tiers.secure_ok is True
    assert tiers.archival_ok is True
    assert tiers.db_verified is True

    missing = [
        AccurateRipResult(track_number=1, confidence=AccurateRipConfidence.NOT_IN_DB),
    ]
    fail = archival_fail_reasons(job, ar_results=missing, burst_tracks=[])
    assert fail == []
    tiers_missing = compute_tiers(job, ar_results=missing, burst_tracks=[], fail_reasons=fail)
    assert tiers_missing.secure_ok is True
    assert tiers_missing.archival_ok is True


def test_riplog_notes_fast_first_pass_and_secure_reread() -> None:
    log = RipLog()
    log.configure_from_job(_job())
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
    ExtractMixin._apply_extract_to_log(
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
    ExtractMixin._apply_extract_to_log(
        reread,
        extracted=reread_extract,
        sectors=75,
        expected_bytes=None,
        test_and_copy=True,
    )
    log.tracks.append(reread)
    log.finish()
    text = log.render()
    assert 'fast first pass on' in text
    assert 'fast first pass (AccurateRip verified)' in text
    assert 'Verified by AccurateRip on the fast first pass' in text
    assert 'secure (test & copy) after fast first pass' in text
    assert 'Secure test & copy re-extraction' in text
    assert 'burst' not in text.lower()


def test_job_from_settings_passes_adaptive_secure_without_burst() -> None:
    from tests.test_job_build import _settings

    settings = _settings(rip_mode='archival', adaptive_secure=True)
    job = job_from_settings(settings, track_numbers=[1])
    assert job.adaptive_secure is True
    assert job.burst_mode is False
    assert job.test_and_copy is True
    assert job_from_settings(_settings(), track_numbers=[1]).adaptive_secure is True
