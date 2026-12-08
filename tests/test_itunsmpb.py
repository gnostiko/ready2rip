# SPDX-License-Identifier: GPL-3.0-or-later
"""iTunes-style gapless tag (iTunSMPB) on AAC M4A output.

The tag is derived from the encoded file: priming from the edit-list
media_time, valid samples from the edit-list segment duration, and the total
decoded length from the AAC access-unit count (stsz) × frame length (stts).
"""

from __future__ import annotations

import math
import re
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pytest

from ready2rip.rip.encode import aac_encode_argv, alac_encode_argv
from ready2rip.tags.mp4_gapless import (
    ITUNSMPB_KEY,
    Mp4GaplessError,
    read_mp4_gapless_info,
    write_aac_itunsmpb,
)
from ready2rip.tags.writer import TagWriter

# 5.3333… s: 235200 samples, not a whole number of milliseconds.
_FRAMES = 235200

# ExoPlayer GaplessInfoHolder: leading space, then reserved / delay / padding.
_EXOPLAYER_RE = re.compile(r'^ [0-9a-fA-F]{8} ([0-9a-fA-F]{8}) ([0-9a-fA-F]{8})')


def _source_wav(path: Path, frames: int = _FRAMES) -> Path:
    data = bytearray()
    for i in range(frames):
        v = int(12000 * math.sin(i / 20) + 4000 * math.sin(i / 3.1))
        data += struct.pack('<hh', v, -v)
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(bytes(data))
    return path


def _top_level(path: Path) -> list[tuple[str, int, int]]:
    data = path.read_bytes()
    pos = 0
    out = []
    while pos + 8 <= len(data):
        size, typ = struct.unpack_from('>I4s', data, pos)
        out.append((typ.decode('latin1'), pos, size))
        pos += size
    return out


def _strip_edit_list(src: Path, dst: Path) -> None:
    data = bytearray(src.read_bytes())

    def boxes(start: int, end: int):
        pos = start
        while pos + 8 <= end:
            size, typ = struct.unpack_from('>I4s', data, pos)
            yield typ.decode('latin1'), pos, size
            pos += size

    parents = []
    edts = None
    for typ, pos, size in boxes(0, len(data)):
        if typ != 'moov':
            continue
        parents.append((pos, size))
        for t2, p2, s2 in boxes(pos + 8, pos + size):
            if t2 != 'trak':
                continue
            parents.append((p2, s2))
            for t3, p3, s3 in boxes(p2 + 8, p2 + s2):
                if t3 == 'edts':
                    edts = (p3, s3)
    assert edts is not None
    for pos, size in parents:
        struct.pack_into('>I', data, pos, size - edts[1])
    del data[edts[0] : edts[0] + edts[1]]
    dst.write_bytes(bytes(data))


def _raw_decoded_samples(path: Path) -> int:
    """Samples a decoder emits without honouring the edit list (incl. priming)."""
    proc = subprocess.run(
        ['ffmpeg', '-nostdin', '-v', 'error', '-ignore_editlist', '1', '-i', str(path),
         '-map', '0:a:0', '-f', 's16le', '-c:a', 'pcm_s16le', '-'],
        capture_output=True,
        check=False,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    return len(proc.stdout) // 4


def _itunsmpb_values(path: Path) -> list[bytes]:
    from mutagen.mp4 import MP4

    return [bytes(v) for v in MP4(path).get(ITUNSMPB_KEY, [])]


needs_ffmpeg = pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg not installed')


@pytest.fixture
def aac_file(tmp_path: Path) -> Path:
    wav = _source_wav(tmp_path / 'src.wav')
    out = tmp_path / 'track.m4a'
    proc = subprocess.run(aac_encode_argv(wav, out, 'vbr5'), capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr
    return out


def test_itunsmpb_text_layout() -> None:
    from ready2rip.tags.mp4_gapless import Mp4GaplessInfo

    info = Mp4GaplessInfo(
        codec='mp4a',
        priming=1024,
        valid=235200,
        total=236544,
        movie_timescale=44100,
        media_timescale=44100,
    )
    text = info.itunsmpb()
    fields = text.split(' ')
    assert text.startswith(' 00000000 ')
    assert len(fields) == 13 and fields[0] == ''  # leading space + 12 fields
    assert fields[2] == '00000400'  # 1024
    assert fields[3] == '00000140'  # 320 padding
    assert fields[4] == '00000000000396C0'  # 235200
    assert fields[5:] == ['00000000'] * 8
    m = _EXOPLAYER_RE.match(text)
    assert m is not None
    assert int(m.group(1), 16) == 1024
    assert int(m.group(2), 16) == 320


@needs_ffmpeg
def test_parser_reads_priming_valid_total_from_file(aac_file: Path) -> None:
    info = read_mp4_gapless_info(aac_file)
    assert info.is_aac
    assert info.priming == 1024  # ffmpeg native AAC encoder delay
    assert info.valid == _FRAMES
    # ffmpeg < 9.1 shortens the last stts entry; 9.1 does not. The access-unit
    # count × 1024 gives the full decoded length on every version.
    assert info.total % 1024 == 0
    assert info.priming + info.valid + info.padding == info.total
    assert 0 <= info.padding < 1024


@needs_ffmpeg
def test_tag_written_by_album_tagging_is_idempotent(aac_file: Path) -> None:
    from ready2rip.metadata.models import AlbumMetadata, TrackMetadata

    album = AlbumMetadata(
        title='Album',
        artist='Artist',
        tracks=[TrackMetadata(number=1, title='One', artist='Artist')],
    )
    writer = TagWriter()
    before = _top_level(aac_file)
    writer.write_album_tags(aac_file, album, 1, total_tracks=1)
    writer.embed_artwork(aac_file, _tiny_jpeg())
    writer.write_album_tags(aac_file, album, 1, total_tracks=1)  # re-tag

    values = _itunsmpb_values(aac_file)
    assert len(values) == 1
    assert aac_file.read_bytes().count(b'iTunSMPB') == 1
    info = read_mp4_gapless_info(aac_file)
    assert values[0].decode('ascii') == info.itunsmpb()
    # faststart layout kept (moov before mdat).
    names_before = [t for t, _p, _s in before]
    names_after = [t for t, _p, _s in _top_level(aac_file)]
    assert names_before.index('moov') < names_before.index('mdat')
    assert names_after.index('moov') < names_after.index('mdat')


def _tiny_jpeg() -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new('RGB', (32, 32), (200, 30, 30)).save(buf, format='JPEG')
    return buf.getvalue()


@needs_ffmpeg
def test_alac_gets_no_itunsmpb(tmp_path: Path) -> None:
    wav = _source_wav(tmp_path / 'src.wav')
    out = tmp_path / 'track.m4a'
    proc = subprocess.run(alac_encode_argv(wav, out), capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert not read_mp4_gapless_info(out).is_aac
    assert write_aac_itunsmpb(out) is None
    assert _itunsmpb_values(out) == []


@needs_ffmpeg
def test_missing_edit_list_skips_tag_with_warning(
    aac_file: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    stripped = tmp_path / 'noelst.m4a'
    _strip_edit_list(aac_file, stripped)
    with pytest.raises(Mp4GaplessError, match='edit list'):
        read_mp4_gapless_info(stripped)
    with caplog.at_level('WARNING'):
        assert write_aac_itunsmpb(stripped) is None
    assert 'Skipping iTunSMPB' in caplog.text
    assert _itunsmpb_values(stripped) == []


def test_garbage_file_skips_tag(tmp_path: Path) -> None:
    bad = tmp_path / 'bad.m4a'
    bad.write_bytes(b'not an mp4 file at all')
    assert write_aac_itunsmpb(bad) is None


@needs_ffmpeg
def test_millisecond_edit_list_is_rejected_when_not_sample_exact(
    tmp_path: Path,
) -> None:
    """An edit list rounded to ms (ffmpeg < 9.1 default) must not yield wrong values."""
    wav = _source_wav(tmp_path / 'src.wav')
    out = tmp_path / 'ms.m4a'
    argv = aac_encode_argv(wav, out, 'vbr5')
    i = argv.index('-movie_timescale')
    argv = argv[:i] + argv[i + 2 :]  # let ffmpeg pick its default timescale
    proc = subprocess.run(argv, capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr
    info_or_error: object
    try:
        info_or_error = read_mp4_gapless_info(out)
    except Mp4GaplessError as exc:
        info_or_error = exc
    if isinstance(info_or_error, Mp4GaplessError):
        assert 'whole number of samples' in str(info_or_error)
    else:
        # ffmpeg 9.1+ default is already sample-exact.
        assert info_or_error.valid == _FRAMES  # type: ignore[attr-defined]
