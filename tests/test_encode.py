# SPDX-License-Identifier: GPL-3.0-or-later
"""Encoder argv / FDK probe helpers (no PyGObject)."""

from __future__ import annotations

from pathlib import Path

from ready2rip.rip.encode import (
    aac_encode_argv,
    aiff_encode_argv,
    alac_encode_argv,
    encode_command_summary,
    encoder_tag_for_format,
    flac_encode_argv,
    prefer_fdk_aac,
    wavpack_encode_argv,
    wavpack_ffmpeg_argv,
)


def test_flac_encode_argv_includes_verify_by_default() -> None:
    cmd = flac_encode_argv(Path('in.wav'), Path('out.flac'), 8)
    assert cmd[:3] == ['flac', '-8', '--silent']
    assert '--verify' in cmd
    assert cmd[-3:] == ['-o', 'out.flac', 'in.wav']


def test_flac_encode_argv_can_skip_verify() -> None:
    cmd = flac_encode_argv(Path('in.wav'), Path('out.flac'), 5, verify=False)
    assert '--verify' not in cmd
    assert '-5' in cmd


def test_flac_summary_mentions_verify() -> None:
    text = encode_command_summary('flac', flac_compression=8)
    assert '-8' in text
    assert '--verify' in text


def test_prefer_fdk_aac_is_cached() -> None:
    prefer_fdk_aac.cache_clear()
    first = prefer_fdk_aac()
    second = prefer_fdk_aac()
    assert first is second
    info = prefer_fdk_aac.cache_info()
    assert info.hits >= 1
    prefer_fdk_aac.cache_clear()


def test_native_aac_vbr_uses_quality_scale_not_cbr() -> None:
    cmd = aac_encode_argv(Path('in.wav'), Path('out.m4a'), 'vbr5', use_fdk=False)
    assert 'aac' in cmd
    assert '-q:a' in cmd
    assert '-b:a' not in cmd
    q = float(cmd[cmd.index('-q:a') + 1])
    assert q >= 1.0


def test_aiff_encode_argv_is_pcm_be() -> None:
    cmd = aiff_encode_argv(Path('in.wav'), Path('out.aiff'))
    assert cmd[0] == 'ffmpeg'
    assert 'pcm_s16be' in cmd
    assert 'aiff' in cmd
    assert cmd[-1] == 'out.aiff'


def test_aiff_summary() -> None:
    assert 'aiff' in encode_command_summary('aiff').lower()


def test_wavpack_encode_argv_high() -> None:
    cmd = wavpack_encode_argv(Path('in.wav'), Path('out.wv'), 'high')
    assert cmd[0] == 'wavpack'
    assert '-h' in cmd
    assert '-y' in cmd
    assert cmd[cmd.index('-o') + 1] == 'out.wv'
    assert 'in.wav' in cmd


def test_wavpack_ffmpeg_argv() -> None:
    cmd = wavpack_ffmpeg_argv(Path('in.wav'), Path('out.wv'), 'extra')
    assert cmd[0] == 'ffmpeg'
    assert 'wavpack' in cmd
    assert cmd[cmd.index('-compression_level') + 1] == '8'
    assert cmd[-1] == 'out.wv'


def test_alac_encode_argv() -> None:
    cmd = alac_encode_argv(Path('in.wav'), Path('out.m4a'))
    assert cmd[0] == 'ffmpeg'
    assert 'alac' in cmd
    assert cmd[-1] == 'out.m4a'


def test_wavpack_and_alac_summaries() -> None:
    assert 'wavpack' in encode_command_summary('wavpack', wavpack_compression='high').lower()
    assert 'alac' in encode_command_summary('alac').lower()


def test_encoder_tag_for_wav_and_aac(monkeypatch) -> None:
    from ready2rip.rip import encode as encode_mod

    encode_mod.encoder_tag_for_format.cache_clear()
    monkeypatch.setattr(encode_mod, '_ffmpeg_version_label', lambda: 'ffmpeg 7.0.2')
    monkeypatch.setattr(encode_mod, 'prefer_fdk_aac', lambda: True)
    assert encoder_tag_for_format('wav') == 'WAV (PCM)'
    assert encoder_tag_for_format('aac') == 'ffmpeg 7.0.2 (libfdk_aac)'
    encode_mod.encoder_tag_for_format.cache_clear()
