# SPDX-License-Identifier: GPL-3.0-or-later
"""Open tagged audio containers through mutagen."""

from __future__ import annotations

from pathlib import Path


def open_flac(path: Path):
    from mutagen.flac import FLAC

    return FLAC(path)


def open_wavpack(path: Path):
    from mutagen.wavpack import WavPack

    return WavPack(path)


def open_mp3(path: Path):
    from mutagen.id3 import ID3
    from mutagen.mp3 import MP3

    audio = MP3(path, ID3=ID3)
    if audio.tags is None:
        audio.add_tags()
    return audio


def open_mp4(path: Path):
    from mutagen.mp4 import MP4

    return MP4(path)


def open_ogg(path: Path):
    """Open Ogg Opus, falling back to Ogg Vorbis."""
    from mutagen.oggopus import OggOpus
    from mutagen.oggvorbis import OggVorbis

    try:
        return OggOpus(path)
    except Exception:
        return OggVorbis(path)


def open_id3_container(path: Path, *, container: str):
    """Open WAVE or AIFF and ensure an ID3 tag bag exists."""
    from mutagen.id3 import ID3

    if container == '.wav':
        from mutagen.wave import WAVE

        audio = WAVE(path)
    else:
        from mutagen.aiff import AIFF

        audio = AIFF(path)
    if audio.tags is None:
        audio.add_tags()
    if audio.tags is None or not isinstance(audio.tags, ID3):
        raise RuntimeError(f'No ID3 tags on {path}')
    return audio
