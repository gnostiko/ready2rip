# SPDX-License-Identifier: GPL-3.0-or-later
"""Native AccurateRip track checksums match the pure-Python implementation."""

from __future__ import annotations

import random
import shutil
import subprocess
import wave
from pathlib import Path

import pytest

from ready2rip import accuraterip
from ready2rip.accuraterip import (
    AccurateRipConfidence,
    AccurateRipDatabase,
    AccurateRipVerifier,
    compute_checksums_from_pcm,
    compute_checksums_from_wav,
    compute_checksums_samples,
    load_cdda_wav_samples,
)

SOURCE = Path(accuraterip.__file__).resolve().parent / 'native' / 'ar_offset_scan.c'


@pytest.fixture(scope='module')
def helper(tmp_path_factory: pytest.TempPathFactory) -> Path:
    cc = shutil.which('cc') or shutil.which('gcc')
    if cc is None or not SOURCE.is_file():
        pytest.skip('C compiler or helper source not available')
    binary = tmp_path_factory.mktemp('native') / 'ar_offset_scan'
    subprocess.run([cc, '-O2', '-o', str(binary), str(SOURCE)], check=True, capture_output=True)
    return binary


def _pcm(frames: int = 14 * 588) -> bytes:
    return random.Random(frames).randbytes(frames * 4)


def _wav(path: Path, pcm: bytes) -> Path:
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(44100)
        wf.writeframes(pcm)
    return path


def _use_helper(monkeypatch: pytest.MonkeyPatch, helper: Path | None) -> None:
    monkeypatch.setattr(accuraterip, '_native_helper', lambda: helper)


@pytest.mark.parametrize(('track', 'total'), [(1, 5), (3, 5), (5, 5), (1, 1)])
@pytest.mark.parametrize('offset', [0, 6, 667, -12, -1200])
def test_native_checksums_match_python(
    helper: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    track: int,
    total: int,
    offset: int,
) -> None:
    pcm = _pcm()
    wav = _wav(tmp_path / 'track.wav', pcm)
    expected = compute_checksums_samples(
        load_cdda_wav_samples(wav), track, total, sample_offset=offset
    )
    out = subprocess.run(
        [str(helper), '--track-crc', str(wav), str(track), str(total), str(offset)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert out.strip() == f'{expected[0]:08x} {expected[1]:08x}'

    _use_helper(monkeypatch, helper)

    def no_python(*_args, **_kwargs):
        raise AssertionError('fell back to Python')

    monkeypatch.setattr(accuraterip, 'compute_checksums_samples', no_python)
    assert compute_checksums_from_wav(wav, track, total, sample_offset=offset) == expected
    assert compute_checksums_from_pcm(pcm, track, total, sample_offset=offset) == expected


def test_native_checksums_match_for_truncated_wav(
    helper: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav = _wav(tmp_path / 'cut.wav', _pcm())
    wav.write_bytes(wav.read_bytes()[:-1001])
    expected = compute_checksums_samples(load_cdda_wav_samples(wav), 2, 4)
    _use_helper(monkeypatch, helper)
    assert accuraterip._native_checksums('--track-crc', str(wav), 2, 4, 0) == expected


def test_native_short_audio_is_an_error(
    helper: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pcm = _pcm(10 * 588 - 1)
    wav = _wav(tmp_path / 'short.wav', pcm)
    with pytest.raises(ValueError, match='Audio too short'):
        compute_checksums_samples(load_cdda_wav_samples(wav), 1, 2)
    done = subprocess.run(
        [str(helper), '--track-crc', str(wav), '1', '2', '0'], capture_output=True, check=False
    )
    assert done.returncode == 3
    assert done.stdout == b''
    _use_helper(monkeypatch, helper)
    with pytest.raises(ValueError, match='Audio too short'):
        compute_checksums_from_wav(wav, 1, 2)
    with pytest.raises(ValueError, match='Audio too short'):
        compute_checksums_from_pcm(pcm, 1, 2)


def test_verifier_uses_native_checksums(
    helper: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pcm = _pcm()
    wav = _wav(tmp_path / 'track.wav', pcm)
    v1, _v2 = compute_checksums_samples(load_cdda_wav_samples(wav), 2, 3, sample_offset=6)
    verifier = AccurateRipVerifier(sample_offset=6)
    verifier._db = AccurateRipDatabase()
    verifier._db.by_track[2] = [(v1, 5)]
    verifier.set_total_tracks(3)
    _use_helper(monkeypatch, helper)
    monkeypatch.setattr(accuraterip, 'compute_checksums_samples', None)
    assert verifier.verify_wav(wav, 2).confidence == AccurateRipConfidence.MATCH
    assert verifier.verify_pcm(pcm, 2).confidence == AccurateRipConfidence.MATCH


@pytest.mark.parametrize('missing', [None, Path('/nonexistent/ar_offset_scan')])
def test_checksums_fall_back_to_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: Path | None
) -> None:
    pcm = _pcm()
    wav = _wav(tmp_path / 'track.wav', pcm)
    expected = compute_checksums_samples(load_cdda_wav_samples(wav), 1, 3, sample_offset=-6)
    calls: list[int] = []

    def spy(*args, **kwargs):
        calls.append(1)
        return compute_checksums_samples(*args, **kwargs)

    _use_helper(monkeypatch, missing)
    monkeypatch.setattr(accuraterip, '_native_path', missing)
    monkeypatch.setattr(accuraterip, 'compute_checksums_samples', spy)
    assert compute_checksums_from_wav(wav, 1, 3, sample_offset=-6) == expected
    assert compute_checksums_from_pcm(pcm, 1, 3, sample_offset=-6) == expected
    assert len(calls) == 2
