# SPDX-License-Identifier: GPL-3.0-or-later
"""Gapless M4A: the MP4 edit list must be sample-exact for AAC / ALAC tracks.

ffmpeg before 9.1 defaults to an MP4 movie timescale of 1000 (milliseconds). The edit-list
segment duration is stored in movie-timescale units, so at 44.1 kHz a track
whose length is not a whole number of milliseconds gets an edit list that is
off by up to 44 samples. Players that honour the edit list (ffmpeg 9.x, Apple)
then drop those samples at the end of the track. ready2rip passes
``-movie_timescale 44100`` for M4A output so the edit list counts samples.
"""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pytest

from ready2rip.rip.encode import aac_encode_argv, alac_encode_argv

# 5.3333… s: 235200 samples, not an integer number of milliseconds.
_FRAMES = 235200


def _boxes(data: bytes, start: int, end: int):
    p = start
    while p + 8 <= end:
        size, typ = struct.unpack('>I4s', data[p : p + 8])
        hdr = 8
        if size == 1:
            size = struct.unpack('>Q', data[p + 8 : p + 16])[0]
            hdr = 16
        if size == 0:
            size = end - p
        yield typ.decode('latin1'), p + hdr, p + size
        p += size


def _find(data: bytes, path: tuple[str, ...], start: int = 0, end: int | None = None):
    end = len(data) if end is None else end
    for typ, b0, b1 in _boxes(data, start, end):
        if typ == path[0]:
            if len(path) == 1:
                return b0, b1
            return _find(data, path[1:], b0, b1)
    return None


def mp4_edit_list(path: Path) -> tuple[int, list[tuple[int, int]]]:
    """``(movie_timescale, [(segment_duration, media_time), …])`` of the audio track."""
    data = path.read_bytes()
    mvhd = _find(data, ('moov', 'mvhd'))
    assert mvhd is not None
    b = data[mvhd[0] : mvhd[1]]
    movie_ts = struct.unpack('>I', b[12:16])[0] if b[0] == 0 else struct.unpack('>I', b[20:24])[0]
    elst = _find(data, ('moov', 'trak', 'edts', 'elst'))
    entries: list[tuple[int, int]] = []
    if elst is not None:
        b = data[elst[0] : elst[1]]
        n = struct.unpack('>I', b[4:8])[0]
        q = 8
        for _ in range(n):
            if b[0] == 1:
                sd, mt = struct.unpack('>Qq', b[q : q + 16])
                q += 20
            else:
                sd, mt = struct.unpack('>Ii', b[q : q + 8])
                q += 12
            entries.append((sd, mt))
    return movie_ts, entries


@pytest.fixture
def source_wav(tmp_path: Path) -> Path:
    path = tmp_path / 'src.wav'
    frames = bytearray()
    for i in range(_FRAMES):
        v = int(12000 * math.sin(i / 20) + 4000 * math.sin(i / 3.1))
        frames += struct.pack('<hh', v, -v)
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(bytes(frames))
    return path


def _decoded_samples(path: Path) -> int:
    proc = subprocess.run(
        ['ffmpeg', '-nostdin', '-v', 'error', '-i', str(path), '-map', '0:a:0',
         '-f', 's16le', '-c:a', 'pcm_s16le', '-'],
        capture_output=True,
        check=False,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    return len(proc.stdout) // 4


def test_argv_sets_sample_rate_movie_timescale() -> None:
    for cmd in (
        aac_encode_argv(Path('a.wav'), Path('a.m4a'), 'vbr5'),
        aac_encode_argv(Path('a.wav'), Path('a.m4a'), 'cbr256'),
        alac_encode_argv(Path('a.wav'), Path('a.m4a')),
    ):
        i = cmd.index('-movie_timescale')
        assert cmd[i + 1] == '44100'


needs_ffmpeg = pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg not installed')


@needs_ffmpeg
@pytest.mark.parametrize('fmt', ['aac_vbr', 'aac_cbr', 'alac'])
def test_m4a_edit_list_is_sample_exact(fmt: str, source_wav: Path, tmp_path: Path) -> None:
    out = tmp_path / f'{fmt}.m4a'
    if fmt == 'aac_vbr':
        argv = aac_encode_argv(source_wav, out, 'vbr5')
    elif fmt == 'aac_cbr':
        argv = aac_encode_argv(source_wav, out, 'cbr256')
    else:
        argv = alac_encode_argv(source_wav, out)
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr

    movie_ts, entries = mp4_edit_list(out)
    assert movie_ts == 44100
    assert len(entries) == 1
    segment_duration, media_time = entries[0]
    # Presented length in samples = segment_duration × media_rate / movie_timescale.
    assert segment_duration * 44100 % movie_ts == 0
    assert segment_duration * 44100 // movie_ts == _FRAMES
    if fmt != 'alac':
        assert media_time == 1024  # AAC encoder priming (one frame) is skipped
    # Structural check above is the contract; decoding is checked separately
    # because ffmpeg 8.0's AAC decoder does not trim the end padding.
    if fmt == 'alac':
        assert _decoded_samples(out) == _FRAMES
