# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify Encoder + Encoded by contracts across codecs (gi/mutagen-light)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from ready2rip.config import APPLICATION_VERSION
from ready2rip.metadata.models import AlbumMetadata
from ready2rip.rip.encode import encoder_tag_for_format
from ready2rip.rip.engine import RipEngine
from ready2rip.rip.engine_types import EmbedArtworkSet, RipJob
from ready2rip.rip.plan import EncodeDest
from ready2rip.settings_defs import ALSO_ENCODER_IDS, ENCODER_IDS
from ready2rip.tags.writer import (
    TagWriter,
    _write_id3,
    _write_vorbis,
    ripper_tag_value,
    tag_values,
)

_CODECS = {
    '.flac': ['-c:a', 'flac'],
    '.wv': ['-c:a', 'wavpack'],
    '.mp3': ['-c:a', 'libmp3lame'],
    '.m4a': ['-c:a', 'aac'],
    '.mp4': ['-c:a', 'aac'],
    '.opus': ['-c:a', 'libopus'],
    '.ogg': ['-c:a', 'libvorbis'],
    '.wav': ['-c:a', 'pcm_s16le'],
    '.aiff': ['-c:a', 'pcm_s16be'],
    '.aif': ['-c:a', 'pcm_s16be'],
}


def _silence(path: Path, codec: list[str]) -> None:
    if shutil.which('ffmpeg') is None:
        pytest.skip('ffmpeg not available')
    cmd = [
        'ffmpeg',
        '-hide_banner',
        '-loglevel',
        'error',
        '-y',
        '-nostdin',
        '-f',
        'lavfi',
        '-i',
        'anullsrc=r=44100:cl=stereo',
        '-t',
        '0.2',
        *codec,
        str(path),
    ]
    if subprocess.run(cmd, check=False).returncode != 0 or not path.exists():
        pytest.skip(f'ffmpeg cannot encode {path.suffix}')


def _encoded_by(path: Path) -> str | None:
    mutagen = pytest.importorskip('mutagen')
    audio = mutagen.File(path)
    assert audio is not None
    suffix = path.suffix.lower()
    if suffix in {'.flac', '.wv', '.opus', '.ogg'}:
        values = audio.get('ENCODED-BY') or audio.get('encoded-by')
        return None if not values else str(values[0])
    if suffix in {'.m4a', '.mp4'}:
        values = audio.get('\xa9enc')
        return None if not values else str(values[0])
    tags = audio.tags
    assert tags is not None
    frames = tags.getall('TENC')
    return None if not frames else str(frames[0].text[0])


def test_ripper_tag_value_shape() -> None:
    assert ripper_tag_value() == f'Ready to Rip {APPLICATION_VERSION}'


def test_encoder_tag_covers_every_encode_format() -> None:
    for fmt in sorted(ENCODER_IDS | ALSO_ENCODER_IDS):
        tag = encoder_tag_for_format(fmt)
        assert tag
        assert tag != 'unknown'
        assert 'ready2rip' not in tag.lower()


def test_vorbis_writes_encoded_by() -> None:
    audio: dict[str, list[str]] = {}
    album = AlbumMetadata(title='Album', artist='A')
    _write_vorbis(audio, tag_values(album, 1, encoder='flac 1.4.3', encoded_by=ripper_tag_value()))
    assert audio['ENCODER'] == ['flac 1.4.3']
    assert audio['ENCODED-BY'] == [ripper_tag_value()]


def test_id3_writes_encoded_by() -> None:
    import pytest

    pytest.importorskip('mutagen')
    from mutagen.id3 import ID3, TENC, TSSE

    tags = ID3()
    album = AlbumMetadata(title='Album', artist='A')
    _write_id3(
        tags, tag_values(album, 1, encoder='ffmpeg (libmp3lame)', encoded_by=ripper_tag_value())
    )
    assert isinstance(tags['TSSE'], TSSE)
    assert list(tags['TSSE'].text) == ['ffmpeg (libmp3lame)']
    assert isinstance(tags['TENC'], TENC)
    assert list(tags['TENC'].text) == [ripper_tag_value()]


@pytest.mark.parametrize('suffix', sorted(_CODECS))
def test_write_album_tags_writes_encoded_by_for_every_suffix(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / f'01{suffix}'
    _silence(path, _CODECS[suffix])
    album = AlbumMetadata(title='Album', artist='A')
    TagWriter().write_album_tags(
        path,
        album,
        1,
        total_tracks=1,
        encoder='encoder-test',
        encoded_by=ripper_tag_value(),
    )
    assert _encoded_by(path) == ripper_tag_value()


def test_encode_path_tags_without_album_and_honors_ripper_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import wave

    src = tmp_path / 'src.wav'
    with wave.open(str(src), 'wb') as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(b'\x00\x00' * 2 * 441)

    dest = EncodeDest(
        format='flac',
        base_dir=tmp_path,
        album_dir=tmp_path,
        out_path=tmp_path / '01.flac',
        meta_dir=tmp_path,
        primary=True,
    )
    captured: list[dict[str, object]] = []

    def fake_encode(_fmt, _wav_path, out_path, _job):
        out_path.write_bytes(b'fLaC' + b'\0' * 64)

    def fake_tags(path, album, track_number, **kwargs):
        captured.append(
            {
                'album_title': album.title,
                'encoded_by': kwargs.get('encoded_by'),
                'encoder': kwargs.get('encoder'),
                'track_number': track_number,
            }
        )
        path.write_bytes(b'fLaCtagged')

    engine = RipEngine()
    monkeypatch.setattr(engine, '_encode', fake_encode)
    monkeypatch.setattr(engine._tags, 'write_album_tags', fake_tags)

    tagged_job = RipJob(
        device='/dev/sr0',
        track_numbers=[1],
        output_directory=tmp_path,
        album=None,
        add_ripper_tag=True,
    )
    engine._encode_wav_to_destinations(
        src,
        [dest],
        tagged_job,
        track_number=1,
        embed_art=EmbedArtworkSet(),
        disc_track_count=1,
    )
    assert captured[-1]['album_title'] == 'Unknown Album'
    assert captured[-1]['encoded_by'] == ripper_tag_value()
    assert captured[-1]['encoder'] == encoder_tag_for_format('flac')

    captured.clear()
    untagged_job = RipJob(
        device='/dev/sr0',
        track_numbers=[1],
        output_directory=tmp_path,
        album=None,
        add_ripper_tag=False,
    )
    engine._encode_wav_to_destinations(
        src,
        [dest],
        untagged_job,
        track_number=1,
        embed_art=EmbedArtworkSet(),
        disc_track_count=1,
    )
    assert captured[-1]['encoded_by'] is None
