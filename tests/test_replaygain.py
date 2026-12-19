# SPDX-License-Identifier: GPL-3.0-or-later
"""ReplayGain helpers (no ffmpeg / PyGObject required)."""

from __future__ import annotations

import io
from pathlib import Path

from ready2rip.replaygain import (
    REPLAYGAIN_AUDIO_SUFFIXES,
    album_reference_paths,
    parse_ebur128_output,
    write_concat_list,
)
from ready2rip.tags.writer import rg2_db_to_r128_q78


def test_album_reference_paths_prefers_lossless() -> None:
    files = [
        Path('/out/FLAC/01.flac'),
        Path('/out/FLAC/02.flac'),
        Path('/out/MP3/01.mp3'),
        Path('/out/MP3/02.mp3'),
    ]
    assert album_reference_paths(files) == [
        Path('/out/FLAC/01.flac'),
        Path('/out/FLAC/02.flac'),
    ]


def test_album_reference_paths_lossy_only_largest_group() -> None:
    files = [
        Path('/out/a.mp3'),
        Path('/out/b.mp3'),
        Path('/out/c.opus'),
    ]
    assert album_reference_paths(files) == [
        Path('/out/a.mp3'),
        Path('/out/b.mp3'),
    ]


def test_rg2_to_r128_q78_offset() -> None:
    # 0 dB @ −18 LUFS → −5 dB @ −23 → −1280 in Q7.8.
    assert rg2_db_to_r128_q78(0.0) == -1280
    # +5 dB RG2 → 0 dB R128.
    assert rg2_db_to_r128_q78(5.0) == 0
    # −1.74 dB RG2 → −6.74 dB R128 → round(-6.74 * 256) = −1725.
    assert rg2_db_to_r128_q78(-1.74) == -1725


def test_shared_suffixes_include_aac_and_ogg() -> None:
    assert {'.aac', '.ogg', '.m4a', '.flac'} <= REPLAYGAIN_AUDIO_SUFFIXES


def test_parse_inf_lufs_silence() -> None:
    values = parse_ebur128_output('I: -inf LUFS\nTrue peak: -inf dBTP\n')
    assert values is not None
    assert values.track_gain_db == 0.0
    assert values.track_peak == 0.0


def test_concat_list_escapes_quotes() -> None:
    buf = io.StringIO()
    write_concat_list(buf, [Path("/music/it's.flac"), Path(r'C:\a\b.flac')])
    text = buf.getvalue()
    assert "file '/music/it'\\''s.flac'" in text
    assert r'\\a\\b' in text or 'b.flac' in text
