# SPDX-License-Identifier: GPL-3.0-or-later
"""Encode-path cancellation, atomic writes, ReplayGain, and lossless MD5."""

from __future__ import annotations

import io
import math
import struct
import subprocess
import wave
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.replaygain import (
    REPLAYGAIN_AUDIO_SUFFIXES,
    analyze_album,
    parse_ebur128_output,
    write_concat_list,
)
from ready2rip.rip.encode import VERIFIED_LOSSLESS_FORMATS
from ready2rip.rip.engine import RipEngine
from ready2rip.rip.engine_encode import _encode_temp_path
from ready2rip.rip.engine_types import EmbedArtworkSet, RipJob, _PendingEncode, _TrackExtract
from ready2rip.rip.paranoia_stats import ParanoiaStats
from ready2rip.rip.pcm_io import wav_pcm_md5
from ready2rip.rip.plan import EncodeDest


def _cdda_wav(path: Path, *, frames: int = 4410, silent: bool = False) -> Path:
    """Write a short 16-bit stereo 44.1 kHz WAV."""
    buf = bytearray()
    for i in range(frames):
        if silent:
            sample = 0
        else:
            sample = int(8000 * math.sin(i / 20.0))
        buf += struct.pack('<hh', sample, sample)
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(bytes(buf))
    return path


def _dest(tmp_path: Path, name: str = '01.flac') -> EncodeDest:
    out = tmp_path / name
    return EncodeDest(
        format='flac',
        base_dir=tmp_path,
        album_dir=tmp_path,
        out_path=out,
        meta_dir=tmp_path,
        primary=True,
    )


def _pending(future: Future, dests: list[EncodeDest], tmp_path: Path) -> _PendingEncode:
    wav = tmp_path / 't.wav'
    extracted = _TrackExtract(
        mode='secure',
        test_crc='',
        copy_crc='abcd',
        peak=None,
        elapsed=0.1,
        stats=ParanoiaStats(),
        matched=True,
        copy_wav=wav,
        test_wav=wav,
    )
    return _PendingEncode(
        future=future,
        track_no=1,
        idx=0.0,
        dests=dests,
        extracted=extracted,
        test_wav=wav,
        copy_wav=wav,
        log_entry=None,
    )


# --- cancellation / atomic publish ------------------------------------------


def test_cancel_escalates_sigterm_to_sigkill() -> None:
    from ready2rip.rip.paranoia_run import stop_process

    calls: list[str] = []

    class Proc:
        pid = 42

        def poll(self):
            return None

        def terminate(self):
            calls.append('term')

        def kill(self):
            calls.append('kill')

        def wait(self, timeout=None):
            if calls[-1] == 'term':
                raise subprocess.TimeoutExpired(cmd='x', timeout=timeout or 1)
            return 0

    stop_process(Proc(), grace=0.01)
    assert calls == ['term', 'kill']


def test_engine_cancel_uses_stop_process(monkeypatch) -> None:
    eng = RipEngine()
    seen: list[object] = []

    class Proc:
        def poll(self):
            return None

    monkeypatch.setattr(
        'ready2rip.rip.engine.stop_process',
        lambda proc, grace=5.0: seen.append(proc),
    )
    proc = Proc()
    with eng._proc_lock:
        eng._procs.add(proc)  # type: ignore[arg-type]
    eng.cancel()
    assert seen == [proc]


def test_cancel_does_not_unlink_pending_destinations(tmp_path: Path) -> None:
    eng = RipEngine()
    dest = _dest(tmp_path)
    dest.out_path.write_bytes(b'good-prior-encode' + b'\0' * 100)
    fut: Future = Future()
    # Leave the future unfinished so abandon would wait; cancel itself must not unlink.
    eng._encode_pending = _pending(fut, [dest], tmp_path)
    eng.cancel()
    assert dest.out_path.is_file()
    assert dest.out_path.read_bytes().startswith(b'good-prior-encode')
    fut.cancel()


def test_mid_encode_cancel_never_publishes_or_tags(tmp_path: Path, monkeypatch) -> None:
    eng = RipEngine()
    src = _cdda_wav(tmp_path / 'src.wav')
    dest = _dest(tmp_path)
    prior = b'KEEP-ME' + b'\0' * 200
    dest.out_path.write_bytes(prior)
    tagged: list[Path] = []

    def fake_encode(fmt, wav_path, out_path, job):
        # Simulate a truncated encode into the temp path, then cancel.
        out_path.write_bytes(b'partial')
        eng._cancelled = True
        raise RuntimeError('Rip cancelled')

    monkeypatch.setattr(eng, '_encode', fake_encode)
    monkeypatch.setattr(
        eng._tags,
        'write_album_tags',
        lambda path, *a, **k: tagged.append(path),
    )
    job = RipJob(device='/dev/sr0', track_numbers=[1], output_directory=tmp_path)
    with pytest.raises(RuntimeError, match='cancelled'):
        eng._encode_wav_to_destinations(
            src,
            [dest],
            job,
            track_number=1,
            embed_art=EmbedArtworkSet(),
            disc_track_count=1,
        )
    assert dest.out_path.read_bytes() == prior
    assert tagged == []
    leftovers = [p for p in tmp_path.iterdir() if p.name.startswith('.r2r-')]
    assert leftovers == []


def test_failed_tagging_removes_temp_keeps_prior(tmp_path: Path, monkeypatch) -> None:
    eng = RipEngine()
    src = _cdda_wav(tmp_path / 'src.wav')
    dest = _dest(tmp_path)
    prior = b'PRIOR-GOOD' + b'\0' * 200
    dest.out_path.write_bytes(prior)

    def fake_encode(fmt, wav_path, out_path, job):
        out_path.write_bytes(b'fLaC' + b'\0' * 500)

    def boom_tags(*_a, **_k):
        raise RuntimeError('tag explode')

    monkeypatch.setattr(eng, '_encode', fake_encode)
    monkeypatch.setattr(eng._tags, 'write_album_tags', boom_tags)
    job = RipJob(device='/dev/sr0', track_numbers=[1], output_directory=tmp_path)
    with pytest.raises(RuntimeError, match='tag explode'):
        eng._encode_wav_to_destinations(
            src,
            [dest],
            job,
            track_number=1,
            embed_art=EmbedArtworkSet(),
            disc_track_count=1,
        )
    assert dest.out_path.read_bytes() == prior
    assert [p for p in tmp_path.iterdir() if p.name.startswith('.r2r-')] == []


def _lyrics_job(tmp_path: Path, *, mode: str, synced: bool) -> RipJob:
    track = TrackMetadata(
        number=1,
        title='Song',
        lyrics='Hello',
        lyrics_synced='[00:01.00]Hello' if synced else '',
    )
    return RipJob(
        device='/dev/sr0',
        track_numbers=[1],
        output_directory=tmp_path,
        album=AlbumMetadata(title='Album', artist='Artist', tracks=[track]),
        embed_lyrics=True,
        lyrics_save_mode=mode,
        save_cover_file=False,
    )


def _sidecar_names(directory: Path) -> set[str]:
    return {p.name for p in directory.iterdir() if p.suffix in {'.lrc', '.txt'}}


@pytest.mark.parametrize(
    ('mode', 'synced', 'suffix'),
    [
        ('sidecar', True, '.lrc'),
        ('sidecar', False, '.txt'),
        ('both', True, '.lrc'),
        ('both', False, '.txt'),
    ],
)
def test_lyrics_sidecar_uses_published_track_stem(
    tmp_path: Path, monkeypatch, mode: str, synced: bool, suffix: str
) -> None:
    eng = RipEngine()
    src = _cdda_wav(tmp_path / 'src.wav')
    dest = _dest(tmp_path, '01 - Song.flac')

    def fake_encode(fmt, wav_path, out_path, job):
        out_path.write_bytes(b'fLaC' + b'\0' * 500)

    monkeypatch.setattr(eng, '_encode', fake_encode)
    monkeypatch.setattr(eng._tags, 'write_album_tags', lambda *_a, **_k: None)
    job = _lyrics_job(tmp_path, mode=mode, synced=synced)
    eng._encode_wav_to_destinations(
        src,
        [dest],
        job,
        track_number=1,
        embed_art=EmbedArtworkSet(),
        disc_track_count=1,
    )
    expected = dest.out_path.with_suffix(suffix)
    assert expected.is_file()
    assert expected.stem == dest.out_path.stem
    assert _sidecar_names(tmp_path) == {expected.name}
    assert [p for p in tmp_path.iterdir() if p.name.startswith('.r2r-')] == []


@pytest.mark.parametrize('fail_at', ['encode', 'tag'])
def test_lyrics_sidecar_not_left_when_encode_fails_before_publish(
    tmp_path: Path, monkeypatch, fail_at: str
) -> None:
    eng = RipEngine()
    src = _cdda_wav(tmp_path / 'src.wav')
    dest = _dest(tmp_path, '01 - Song.flac')

    def fake_encode(fmt, wav_path, out_path, job):
        if fail_at == 'encode':
            raise RuntimeError('encode explode')
        out_path.write_bytes(b'fLaC' + b'\0' * 500)

    def fake_tags(*_a, **_k):
        if fail_at == 'tag':
            raise RuntimeError('tag explode')

    monkeypatch.setattr(eng, '_encode', fake_encode)
    monkeypatch.setattr(eng._tags, 'write_album_tags', fake_tags)
    job = _lyrics_job(tmp_path, mode='both', synced=True)
    with pytest.raises(RuntimeError, match='explode'):
        eng._encode_wav_to_destinations(
            src,
            [dest],
            job,
            track_number=1,
            embed_art=EmbedArtworkSet(),
            disc_track_count=1,
        )
    assert not dest.out_path.exists()
    assert _sidecar_names(tmp_path) == set()
    assert [p for p in tmp_path.iterdir() if p.name.startswith('.r2r-')] == []


def test_finish_pending_abandon_preserves_prior_destination(tmp_path: Path) -> None:
    """Failed/cancelled encode must not unlink a prior good destination file."""
    unfinished_dest = _dest(tmp_path, '02.flac')
    prior = b'prior-track2' + b'\0' * 100
    unfinished_dest.out_path.write_bytes(prior)

    fail_fut: Future = Future()
    fail_fut.set_exception(RuntimeError('Rip cancelled'))
    job_pending = _pending(fail_fut, [unfinished_dest], tmp_path)
    written = None
    try:
        written = job_pending.future.result(timeout=1)
    except Exception:
        written = None
    assert written is None
    # Abandon path no longer unlinks destinations (atomic publish never left a partial).
    assert unfinished_dest.out_path.read_bytes() == prior


# --- ReplayGain -------------------------------------------------------------


def test_replaygain_audio_suffixes_include_aac() -> None:
    assert '.aac' in REPLAYGAIN_AUDIO_SUFFIXES
    assert '.ogg' in REPLAYGAIN_AUDIO_SUFFIXES


def test_parse_ebur128_silent_track_is_finite() -> None:
    text = 'I:         -inf LUFS\nTrue peak:  -inf dBFS\n'
    values = parse_ebur128_output(text)
    assert values is not None
    assert values.track_gain_db == 0.0
    assert values.track_peak == 0.0
    assert math.isfinite(values.track_gain_db)


def test_parse_ebur128_normal_track() -> None:
    text = 'I:         -14.0 LUFS\nTrue peak:  -1.0 dBFS\n'
    values = parse_ebur128_output(text)
    assert values is not None
    assert values.track_gain_db == pytest.approx(-4.0)
    assert values.track_peak == pytest.approx(10 ** (-1.0 / 20.0))


def test_concat_list_generation_for_many_files(tmp_path: Path) -> None:
    paths = [tmp_path / f'{i:02d}.flac' for i in range(45)]
    for p in paths:
        p.write_bytes(b'x')
    buf = io.StringIO()
    write_concat_list(buf, paths)
    lines = buf.getvalue().strip().splitlines()
    assert len(lines) == 45
    assert lines[0].startswith("file '")
    assert lines[0].endswith(".flac'")
    # Paths with quotes are escaped for the concat demuxer.
    quoted = tmp_path / "a'b.flac"
    buf2 = io.StringIO()
    write_concat_list(buf2, [quoted])
    assert r"'\''" in buf2.getvalue()


def test_analyze_album_uses_concat_demuxer_list(tmp_path: Path, monkeypatch) -> None:
    paths = [tmp_path / f'{i:02d}.flac' for i in range(42)]
    for p in paths:
        p.write_bytes(b'x')
    seen: dict[str, object] = {}

    def fake_run(cmd, **kw):
        seen['cmd'] = cmd
        # Pretend ebur128 summary on stderr.
        err = 'I:         -16.0 LUFS\nTrue peak:  -2.0 dBFS\n'
        return MagicMock(returncode=0, stdout='', stderr=err)

    monkeypatch.setattr('ready2rip.replaygain.shutil.which', lambda _n: '/usr/bin/ffmpeg')
    monkeypatch.setattr('ready2rip.replaygain.subprocess.run', fake_run)
    values = analyze_album(paths)
    assert values is not None
    cmd = seen['cmd']
    assert isinstance(cmd, list)
    assert '-f' in cmd and 'concat' in cmd
    assert '-nostdin' in cmd
    # List file is cleaned up after the run (mkstemp may use system temp).
    assert not list(tmp_path.glob('r2r-rg-concat-*'))
    assert values.track_gain_db == pytest.approx(-2.0)


def test_replaygain_cancel_stops_via_runner(tmp_path: Path) -> None:
    from ready2rip.replaygain import analyze_file

    cancelled = {'v': False}

    def runner(cmd, *, what: str, timeout=None):
        cancelled['v'] = True
        raise RuntimeError('Rip cancelled')

    out = analyze_file(
        tmp_path / 'x.flac',
        run_ffmpeg=runner,
        is_cancelled=lambda: cancelled['v'],
    )
    assert out is None
    assert cancelled['v'] is True


# --- lossless MD5 / AIFF ----------------------------------------------------


def test_wav_pcm_md5_matches_ffmpeg_md5(tmp_path: Path) -> None:
    ffmpeg = pytest.importorskip('shutil').which('ffmpeg')
    if not ffmpeg:
        pytest.skip('ffmpeg not installed')
    src = _cdda_wav(tmp_path / 'src.wav', frames=44100)
    py_digest = wav_pcm_md5(src)
    proc = subprocess.run(
        [
            'ffmpeg',
            '-nostdin',
            '-v',
            'error',
            '-i',
            str(src),
            '-map',
            '0:a:0',
            '-c:a',
            'pcm_s16le',
            '-f',
            'md5',
            '-',
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    from ready2rip.rip.encode import parse_pcm_md5

    ff_digest = parse_pcm_md5(proc.stdout)
    assert ff_digest == py_digest


def test_aiff_is_verified_lossless() -> None:
    assert 'aiff' in VERIFIED_LOSSLESS_FORMATS


def test_encode_temp_path_keeps_extension(tmp_path: Path) -> None:
    out = tmp_path / 'track.m4a'
    tmp = _encode_temp_path(out)
    assert tmp.parent == out.parent
    assert tmp.suffix == '.m4a'
    assert tmp.name.startswith('.r2r-')
    tmp.unlink(missing_ok=True)


@pytest.mark.skipif(__import__('shutil').which('ffmpeg') is None, reason='ffmpeg not installed')
def test_aiff_lossless_verify_uses_python_source_md5(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.rip import encode as encode_mod

    if encode_mod.missing_encoder_message('aiff'):
        pytest.skip('aiff encoder missing')
    src = _cdda_wav(tmp_path / 'src.wav')
    out = tmp_path / 'out.aiff'
    eng = RipEngine()
    calls: list[str] = []
    real_pcm = eng._pcm_md5

    def counting(path, *, what: str) -> str:
        calls.append(what)
        return real_pcm(path, what=what)

    monkeypatch.setattr(eng, '_pcm_md5', counting)
    eng._encode(
        'aiff', src, out, RipJob(device='/dev/sr0', track_numbers=[1], output_directory=tmp_path)
    )
    # Only the encoded output is probed via ffmpeg; source uses wav_pcm_md5.
    assert len(calls) == 1
    assert 'verify' in calls[0]
    assert eng._pcm_md5(out, what='check') == wav_pcm_md5(src)
