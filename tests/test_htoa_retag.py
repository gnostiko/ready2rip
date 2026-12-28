# SPDX-License-Identifier: GPL-3.0-or-later
"""HTOA post-encode title retag covers every encode suffix."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from ready2rip.rip.engine_helpers import _retag_title
from ready2rip.rip.plan import ENCODE_EXTENSIONS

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


def _title_and_track(path: Path) -> tuple[str, str]:
    mutagen = pytest.importorskip('mutagen')
    audio = mutagen.File(path)
    assert audio is not None
    suffix = path.suffix.lower()
    if suffix in {'.m4a', '.mp4'}:
        title = str((audio.get('\xa9nam') or [''])[0])
        track = audio.get('trkn') or [(0, 0)]
        return title, str(track[0][0])
    if suffix in {'.mp3', '.wav', '.aiff', '.aif'}:
        tags = audio.tags
        assert tags is not None
        title = str(tags.getall('TIT2')[0].text[0])
        track = str(tags.getall('TRCK')[0].text[0])
        return title, track
    title = str((audio.get('TITLE') or [''])[0])
    track = str((audio.get('TRACKNUMBER') or [''])[0])
    return title, track


@pytest.mark.parametrize(
    'suffix',
    sorted(set(ENCODE_EXTENSIONS.values()) | {'.aif', '.mp4'}),
)
def test_retag_title_covers_all_encode_suffixes(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / f'00{suffix}'
    _silence(path, _CODECS[suffix])
    _retag_title(path, 'Hidden Track', track_number=0)
    assert _title_and_track(path) == ('Hidden Track', '0')
