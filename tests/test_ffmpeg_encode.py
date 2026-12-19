# SPDX-License-Identifier: GPL-3.0-or-later
"""Real ffmpeg encodes: every format decodes; lossless output is PCM-verified."""

from __future__ import annotations

import math
import random
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pytest

from ready2rip.rip import encode as encode_mod
from ready2rip.rip.encode import missing_encoder_message
from ready2rip.rip.engine import RipEngine, RipJob
from ready2rip.settings_defs import (
    AAC_QUALITIES,
    FLAC_LEVELS,
    MP3_QUALITIES,
    OPUS_BITRATES,
    VORBIS_QUALITIES,
    WAVPACK_LEVELS,
)

_FORMATS = {
    'flac': '.flac',
    'wavpack': '.wv',
    'alac': '.m4a',
    'aiff': '.aiff',
    'mp3': '.mp3',
    'aac': '.m4a',
    'opus': '.opus',
    'vorbis': '.ogg',
}

pytestmark = pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg not installed')


def _needs(fmt: str) -> None:
    reason = missing_encoder_message(fmt)
    if reason:
        pytest.skip(reason)


@pytest.fixture(scope='module')
def source_wav(tmp_path_factory) -> Path:
    """Two seconds of CD-format noise + tones (compressible but not trivial)."""
    path = tmp_path_factory.mktemp('wav') / 'src.wav'
    rng = random.Random(7)
    frames = bytearray()
    for i in range(44100 * 2):
        left = int(12000 * math.sin(i / 20) + rng.randint(-800, 800))
        right = int(9000 * math.sin(i / 31) + rng.randint(-800, 800))
        frames += struct.pack('<hh', left, right)
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(bytes(frames))
    return path


def _job(tmp_path: Path, **kw) -> RipJob:
    return RipJob(device='/dev/sr0', track_numbers=[1], output_directory=tmp_path, **kw)


def _decodes(path: Path) -> bool:
    proc = subprocess.run(
        ['ffmpeg', '-v', 'error', '-nostdin', '-i', str(path), '-f', 'null', '-'],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0 and not proc.stderr.strip()


@pytest.mark.parametrize('fmt', list(_FORMATS))
def test_every_format_encodes_and_decodes(fmt: str, source_wav: Path, tmp_path: Path) -> None:
    _needs(fmt)
    out = tmp_path / f'out{_FORMATS[fmt]}'
    RipEngine()._encode(fmt, source_wav, out, _job(tmp_path))
    assert out.stat().st_size > 1000
    assert _decodes(out)


@pytest.mark.parametrize('fmt', ['flac', 'wavpack', 'alac', 'aiff'])
def test_lossless_outputs_decode_to_identical_pcm(
    fmt: str, source_wav: Path, tmp_path: Path
) -> None:
    _needs(fmt)
    out = tmp_path / f'out{_FORMATS[fmt]}'
    eng = RipEngine()
    eng._encode(fmt, source_wav, out, _job(tmp_path))
    assert eng._pcm_md5(out, what='t') == eng._pcm_md5(source_wav, what='t')


@pytest.mark.parametrize('level', [level for level, _label in FLAC_LEVELS])
def test_flac_levels_are_lossless(level: int, source_wav: Path, tmp_path: Path) -> None:
    _needs('flac')
    out = tmp_path / 'l.flac'
    eng = RipEngine()
    eng._encode('flac', source_wav, out, _job(tmp_path, flac_compression=level))
    assert eng._pcm_md5(out, what='t') == eng._pcm_md5(source_wav, what='t')


@pytest.mark.parametrize('preset', [qid for qid, _label in MP3_QUALITIES])
def test_mp3_presets_encode(preset: str, source_wav: Path, tmp_path: Path) -> None:
    _needs('mp3')
    out = tmp_path / 'p.mp3'
    RipEngine()._encode('mp3', source_wav, out, _job(tmp_path, mp3_quality=preset))
    assert _decodes(out)


def test_vorbis_qualities_encode_and_get_bigger(source_wav: Path, tmp_path: Path) -> None:
    _needs('vorbis')
    sizes = {}
    for q in ('q4', 'q5', 'q10'):
        out = tmp_path / f'{q}.ogg'
        RipEngine()._encode('vorbis', source_wav, out, _job(tmp_path, vorbis_quality=q))
        assert _decodes(out)
        sizes[q] = out.stat().st_size
    assert sizes['q4'] < sizes['q5'] < sizes['q10']


def test_flac_verify_passes_for_good_file(source_wav: Path, tmp_path: Path) -> None:
    _needs('flac')
    out = tmp_path / 'ok.flac'
    eng = RipEngine()
    eng._encode('flac', source_wav, out, _job(tmp_path))  # runs the verify itself
    eng._verify_lossless_encode('flac', source_wav, out)
    assert out.is_file()


def test_flac_verify_fails_and_removes_corrupted_file(source_wav: Path, tmp_path: Path) -> None:
    _needs('flac')
    out = tmp_path / 'bad.flac'
    eng = RipEngine()
    eng._encode('flac', source_wav, out, _job(tmp_path))
    data = bytearray(out.read_bytes())
    mid = len(data) // 2
    for i in range(mid, mid + 64):
        data[i] ^= 0xFF
    out.write_bytes(bytes(data))
    with pytest.raises(RuntimeError, match=r'FLAC verify failed|ffmpeg flac verify failed'):
        eng._verify_lossless_encode('flac', source_wav, out)
    assert not out.exists()


def test_verify_mismatch_fails_the_track_like_flac_verify_did(
    source_wav: Path, tmp_path: Path, monkeypatch
) -> None:
    out = tmp_path / 'x.flac'
    out.write_bytes(b'fLaC' + b'\0' * 200)
    eng = RipEngine()
    hashes = {str(source_wav): 'a' * 32, str(out): 'b' * 32}
    monkeypatch.setattr(eng, '_pcm_md5', lambda p, *, what: hashes[str(p)])
    with pytest.raises(RuntimeError, match='FLAC verify failed: the decoded FLAC audio'):
        eng._verify_lossless_encode('flac', source_wav, out)
    assert not out.exists()


def test_encode_runs_verify_only_for_lossless_formats(
    source_wav: Path, tmp_path: Path, monkeypatch
) -> None:
    _needs('flac')
    _needs('mp3')
    eng = RipEngine()
    seen: list[str] = []
    monkeypatch.setattr(eng, '_verify_lossless_encode', lambda fmt, *_a: seen.append(fmt))
    eng._encode('flac', source_wav, tmp_path / 'a.flac', _job(tmp_path))
    eng._encode('mp3', source_wav, tmp_path / 'a.mp3', _job(tmp_path))
    assert seen == ['flac']


def test_engine_reports_missing_encoder_before_ripping(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.rip import engine as engine_mod

    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/cd-paranoia')
    monkeypatch.setattr(
        encode_mod, 'ffmpeg_encoders', lambda: frozenset({'flac', 'libmp3lame', 'aac'})
    )
    eng = RipEngine()
    job = _job(
        tmp_path,
        also_encode=True,
        also_encode_format='vorbis',
        write_rip_log=False,
        rip_htoa=False,
    )
    result = eng.run(job)
    assert result.success is False
    assert result.error is not None and 'libvorbis' in result.error

    job = _job(tmp_path, encode_format='wavpack', write_rip_log=False, rip_htoa=False)
    result = RipEngine().run(job)
    assert result.success is False and 'wavpack' in (result.error or '')


def test_engine_reports_missing_ffmpeg_before_ripping(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.rip import engine as engine_mod

    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/cd-paranoia')
    monkeypatch.setattr(encode_mod, 'ffmpeg_encoders', lambda: None)
    result = RipEngine().run(_job(tmp_path, write_rip_log=False, rip_htoa=False))
    assert result.success is False
    assert result.error == 'ffmpeg not found (install ffmpeg)'


def test_verify_probe_failure_keeps_output_and_explains(tmp_path: Path, monkeypatch) -> None:
    out = tmp_path / 'x.flac'
    out.write_bytes(b'fLaC' + b'\0' * 200)
    src = tmp_path / 'src.wav'
    src.write_bytes(b'RIFF' + b'\0' * 200)
    eng = RipEngine()

    def boom(_path, *, what: str) -> str:
        raise RuntimeError(f'{what} failed: ffmpeg not found')

    monkeypatch.setattr('ready2rip.rip.engine_encode.wav_pcm_md5', lambda _p: 'a' * 32)
    monkeypatch.setattr(eng, '_pcm_md5', boom)
    with pytest.raises(RuntimeError, match='could not verify the FLAC encode'):
        eng._verify_lossless_encode('flac', src, out)
    assert out.is_file()


def test_verify_cancel_during_probe_raises_cancelled(tmp_path: Path, monkeypatch) -> None:
    out = tmp_path / 'x.flac'
    out.write_bytes(b'fLaC' + b'\0' * 200)
    src = tmp_path / 'src.wav'
    src.write_bytes(b'RIFF' + b'\0' * 200)
    eng = RipEngine()

    def boom(_path, *, what: str) -> str:
        eng._cancelled = True
        raise RuntimeError('Rip cancelled')

    monkeypatch.setattr(eng, '_pcm_md5', boom)
    monkeypatch.setattr('ready2rip.rip.engine_encode.wav_pcm_md5', lambda _p: 'a' * 32)
    with pytest.raises(RuntimeError, match='cancelled'):
        eng._verify_lossless_encode('flac', src, out)


def test_verify_cancel_after_hashes_raises_cancelled(tmp_path: Path, monkeypatch) -> None:
    out = tmp_path / 'x.flac'
    out.write_bytes(b'fLaC' + b'\0' * 200)
    src = tmp_path / 'src.wav'
    src.write_bytes(b'RIFF' + b'\0' * 200)
    eng = RipEngine()
    monkeypatch.setattr(eng, '_pcm_md5', lambda _p, *, what: 'a' * 32)
    monkeypatch.setattr('ready2rip.rip.engine_encode.wav_pcm_md5', lambda _p: 'a' * 32)
    eng._cancelled = True
    with pytest.raises(RuntimeError, match='cancelled'):
        eng._verify_lossless_encode('flac', src, out)


def test_run_capture_text_closes_stdin(monkeypatch) -> None:
    import ready2rip.rip.engine_paranoia as paranoia

    seen: dict[str, object] = {}

    class _Proc:
        returncode = 0

        def communicate(self, timeout=None):
            return '', ''

    def fake_popen(cmd, **kw):
        seen.update(kw)
        return _Proc()

    monkeypatch.setattr(paranoia.subprocess, 'Popen', fake_popen)
    eng = RipEngine()
    code, stdout, stderr = eng._run_capture_text(['true'], what='true')
    assert code == 0 and stdout == '' and stderr == ''
    assert seen.get('stdin') is subprocess.DEVNULL


@pytest.mark.parametrize('level', [level for level, _label in WAVPACK_LEVELS])
def test_wavpack_presets_are_lossless(level: str, source_wav: Path, tmp_path: Path) -> None:
    _needs('wavpack')
    out = tmp_path / 'p.wv'
    eng = RipEngine()
    eng._encode('wavpack', source_wav, out, _job(tmp_path, wavpack_compression=level))
    assert eng._pcm_md5(out, what='t') == eng._pcm_md5(source_wav, what='t')


@pytest.mark.parametrize('qid', [qid for qid, _label in AAC_QUALITIES])
def test_aac_presets_encode(qid: str, source_wav: Path, tmp_path: Path) -> None:
    _needs('aac')
    out = tmp_path / 'p.m4a'
    RipEngine()._encode('aac', source_wav, out, _job(tmp_path, aac_quality=qid))
    assert _decodes(out)


@pytest.mark.parametrize('kbps', OPUS_BITRATES)
def test_opus_presets_encode(kbps: int, source_wav: Path, tmp_path: Path) -> None:
    _needs('opus')
    out = tmp_path / 'p.opus'
    RipEngine()._encode('opus', source_wav, out, _job(tmp_path, opus_bitrate=kbps))
    assert _decodes(out)


@pytest.mark.parametrize('qid', [qid for qid, _label in VORBIS_QUALITIES])
def test_vorbis_presets_encode(qid: str, source_wav: Path, tmp_path: Path) -> None:
    _needs('vorbis')
    out = tmp_path / 'p.ogg'
    RipEngine()._encode('vorbis', source_wav, out, _job(tmp_path, vorbis_quality=qid))
    assert _decodes(out)


def _stream_info(path: Path) -> dict[str, str]:
    proc = subprocess.run(
        [
            'ffprobe',
            '-v',
            'error',
            '-select_streams',
            'a:0',
            '-show_entries',
            'stream=codec_name,sample_rate,channels,bits_per_raw_sample',
            '-of',
            'default=nw=1',
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return dict(line.split('=', 1) for line in proc.stdout.splitlines() if '=' in line)


@pytest.mark.skipif(shutil.which('ffprobe') is None, reason='ffprobe not installed')
@pytest.mark.parametrize('fmt', ['flac', 'wavpack', 'alac'])
def test_lossless_encodes_keep_16_bit_44k1_stereo(
    fmt: str, source_wav: Path, tmp_path: Path
) -> None:
    """CDDA stays 16-bit / 44.1 kHz / stereo: no promotion to 24-bit or float."""
    _needs(fmt)
    out = tmp_path / f'o{_FORMATS[fmt]}'
    RipEngine()._encode(fmt, source_wav, out, _job(tmp_path))
    info = _stream_info(out)
    assert info['bits_per_raw_sample'] == '16'
    assert (info['sample_rate'], info['channels']) == ('44100', '2')


@pytest.mark.skipif(shutil.which('ffprobe') is None, reason='ffprobe not installed')
@pytest.mark.parametrize(
    ('fmt', 'rate'), [('mp3', '44100'), ('aac', '44100'), ('vorbis', '44100'), ('opus', '48000')]
)
def test_lossy_encodes_are_not_resampled_except_opus(
    fmt: str, rate: str, source_wav: Path, tmp_path: Path
) -> None:
    """Only Opus changes the rate: libopus accepts 8/12/16/24/48 kHz, so ffmpeg feeds it 48 kHz."""
    _needs(fmt)
    out = tmp_path / f'o{_FORMATS[fmt]}'
    RipEngine()._encode(fmt, source_wav, out, _job(tmp_path))
    info = _stream_info(out)
    assert (info['sample_rate'], info['channels']) == (rate, '2')
