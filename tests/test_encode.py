# SPDX-License-Identifier: GPL-3.0-or-later
"""ffmpeg encoder argv / capability / tag helpers (no PyGObject)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ready2rip.rip import encode as encode_mod
from ready2rip.rip.encode import (
    aac_encode_argv,
    aac_vbr_qscale,
    aiff_encode_argv,
    alac_encode_argv,
    encode_command_summary,
    encoder_tag_for_format,
    ffmpeg_encoders,
    flac_encode_argv,
    missing_encoder_message,
    mp3_encode_argv,
    native_aac_uses_nmr_vbr,
    opus_ffmpeg_argv,
    parse_pcm_md5,
    pcm_md5_argv,
    vorbis_encode_argv,
    wavpack_ffmpeg_argv,
)

WAV = Path('in.wav')


def _flag(cmd: list[str], name: str) -> str:
    return cmd[cmd.index(name) + 1]


def test_no_standalone_encoder_builders_remain() -> None:
    for gone in ('opus_encode_argv', 'wavpack_encode_argv', 'lame_args_for_mp3_quality'):
        assert not hasattr(encode_mod, gone)
    for gone in (
        '_flac_version_label',
        '_lame_version_label',
        '_opusenc_version_label',
        'prefer_fdk_aac',
    ):
        assert not hasattr(encode_mod, gone)


@pytest.mark.parametrize('level', range(9))
def test_flac_argv_uses_ffmpeg_compression_level(level: int) -> None:
    cmd = flac_encode_argv(WAV, Path('out.flac'), level)
    assert cmd[0] == 'ffmpeg'
    assert _flag(cmd, '-c:a') == 'flac'
    assert _flag(cmd, '-compression_level') == str(level)
    assert '--verify' not in cmd and cmd[0] != 'flac'
    assert cmd[cmd.index('-i') + 1] == 'in.wav'
    assert cmd[-1] == 'out.flac'


def test_flac_level_is_clamped_to_0_8() -> None:
    assert _flag(flac_encode_argv(WAV, Path('o.flac'), 99), '-compression_level') == '8'
    assert _flag(flac_encode_argv(WAV, Path('o.flac'), -3), '-compression_level') == '0'


@pytest.mark.parametrize(
    ('quality', 'flags'),
    [
        ('v0', ['-q:a', '0']),
        ('v2', ['-q:a', '2']),
        ('v4', ['-q:a', '4']),
        ('v6', ['-q:a', '6']),
        ('v9', ['-q:a', '6']),  # retired preset → nearest (V6)
        ('cbr128', ['-b:a', '128k']),
        ('cbr160', ['-b:a', '192k']),  # retired preset → next one up
        ('cbr192', ['-b:a', '192k']),
        ('cbr256', ['-b:a', '256k']),
        ('cbr320', ['-b:a', '320k']),
        ('bogus', ['-q:a', '0']),
    ],
)
def test_mp3_argv_maps_presets_to_lame_via_ffmpeg(quality: str, flags: list[str]) -> None:
    cmd = mp3_encode_argv(WAV, Path('out.mp3'), quality)
    assert cmd[0] == 'ffmpeg'
    assert _flag(cmd, '-c:a') == 'libmp3lame'
    start = cmd.index(flags[0])
    assert cmd[start : start + 2] == flags
    # CBR gets compression_level 2; ffmpeg otherwise leaves the default of 3.
    # VBR needs no such flag.
    if '-b:a' in cmd:
        assert _flag(cmd, '-compression_level') == '2'
    else:
        assert '-compression_level' not in cmd
    assert 'lame' not in cmd and '--noreplaygain' not in cmd
    # ffmpeg writes no ReplayGain tag, and its own "Lavf" tag is dropped.
    assert not any('replaygain' in part.lower() for part in cmd)
    assert _flag(cmd, '-map_metadata') == '-1'


def test_opus_argv_is_libopus_vbr_audio() -> None:
    cmd = opus_ffmpeg_argv(WAV, Path('out.opus'), 160)
    assert cmd[0] == 'ffmpeg'
    assert _flag(cmd, '-c:a') == 'libopus'
    assert _flag(cmd, '-b:a') == '160k'
    assert _flag(cmd, '-vbr') == 'on'
    assert _flag(cmd, '-application') == 'audio'
    assert _flag(opus_ffmpeg_argv(WAV, Path('o.opus'), 9999), '-b:a') == '512k'


@pytest.mark.parametrize(
    ('q', 'scale'),
    [
        ('q4', '4'),
        ('q5', '5'),
        ('q6', '6'),
        ('q8', '8'),
        ('q10', '10'),
        ('q3', '4'),  # retired presets → nearest
        ('q7', '8'),
        ('q9', '8'),
    ],
)
def test_vorbis_argv(q: str, scale: str) -> None:
    cmd = vorbis_encode_argv(WAV, Path('out.ogg'), q)
    assert cmd[0] == 'ffmpeg'
    assert _flag(cmd, '-c:a') == 'libvorbis'
    assert _flag(cmd, '-q:a') == scale
    assert _flag(cmd, '-f') == 'ogg'
    assert cmd[-1] == 'out.ogg'


def test_vorbis_unknown_quality_falls_back_to_default() -> None:
    assert _flag(vorbis_encode_argv(WAV, Path('o.ogg'), 'nope'), '-q:a') == '5'


@pytest.mark.parametrize(
    ('level', 'compression'),
    [
        ('fast', '0'),
        ('normal', '1'),
        ('high', '3'),
        ('veryhigh', '4'),
        ('extra', '4'),  # retired preset (was level 8, ~14x slower than 3) → Very High
        ('bogus', '3'),
    ],
)
def test_wavpack_argv_presets(level: str, compression: str) -> None:
    cmd = wavpack_ffmpeg_argv(WAV, Path('out.wv'), level)
    assert cmd[0] == 'ffmpeg'
    assert _flag(cmd, '-c:a') == 'wavpack'
    assert _flag(cmd, '-compression_level') == compression
    assert cmd[-1] == 'out.wv'


def test_native_aac_vbr_uses_quality_scale_not_cbr() -> None:
    cmd = aac_encode_argv(WAV, Path('out.m4a'), 'vbr5')
    assert 'aac' in cmd
    assert '-q:a' in cmd
    assert '-b:a' not in cmd
    assert float(_flag(cmd, '-q:a')) >= 1.0


def test_aac_retired_cbr160_rounds_up_to_192() -> None:
    cmd = aac_encode_argv(WAV, Path('out.m4a'), 'cbr160')
    assert _flag(cmd, '-b:a') == '192k'
    assert '-aac_coder' not in cmd and '-aac_rc' not in cmd


def test_aac_vbr_q_uses_legacy_scale_before_nmr(monkeypatch) -> None:
    monkeypatch.setattr(encode_mod, 'native_aac_uses_nmr_vbr', lambda: False)
    # Modes 1/2/4 are mapped away (same as normalize_aac_quality); only 3 and 5 remain.
    assert [aac_vbr_qscale(n, nmr=False) for n in range(1, 6)] == [
        '1.3',
        '1.3',
        '1.3',
        '2.0',
        '2.0',
    ]
    cmd = aac_encode_argv(WAV, Path('out.m4a'), 'vbr3')
    assert _flag(cmd, '-q:a') == '1.3' and '-b:a' not in cmd
    assert _flag(aac_encode_argv(WAV, Path('out.m4a'), 'vbr5'), '-q:a') == '2.0'


def test_aac_vbr_q_uses_nmr_scale_on_ffmpeg_91(monkeypatch) -> None:
    """FFmpeg 9.1 NMR VBR: panel vbr3/vbr5 map onto the useful q range."""
    monkeypatch.setattr(encode_mod, 'native_aac_uses_nmr_vbr', lambda: True)
    assert [aac_vbr_qscale(n, nmr=True) for n in range(1, 6)] == [
        '3.0',
        '3.0',
        '3.0',
        '6.0',
        '6.0',
    ]
    cmd = aac_encode_argv(WAV, Path('out.m4a'), 'vbr5')
    assert _flag(cmd, '-q:a') == '6.0'
    assert '-b:a' not in cmd
    assert '-aac_coder' not in cmd  # nmr is already the 9.1 default
    cbr = aac_encode_argv(WAV, Path('out.m4a'), 'cbr256')
    assert _flag(cbr, '-b:a') == '256k'
    assert '-q:a' not in cbr and '-aac_rc' not in cbr


def test_nmr_vbr_is_detected_from_encoder_help(monkeypatch) -> None:
    monkeypatch.setattr(encode_mod.shutil, 'which', lambda _name: '/usr/bin/ffmpeg')

    def fake_run(cmd, **_kw):
        help_text = '  -aac_coder  (default nmr)\n  -aac_rc  Rate-control mode (NMR coder)\n'
        return _Proc(help_text if (cmd and cmd[-1] == 'encoder=aac') else '')

    monkeypatch.setattr(encode_mod, 'run_tool', fake_run)
    native_aac_uses_nmr_vbr.cache_clear()
    assert native_aac_uses_nmr_vbr() is True
    native_aac_uses_nmr_vbr.cache_clear()

    def fake_old(cmd, **_kw):
        return _Proc('  -aac_coder  (default twoloop)\n')

    monkeypatch.setattr(encode_mod, 'run_tool', fake_old)
    assert native_aac_uses_nmr_vbr() is False
    native_aac_uses_nmr_vbr.cache_clear()


def test_aiff_and_alac_argv_unchanged() -> None:
    aiff = aiff_encode_argv(WAV, Path('out.aiff'))
    assert aiff[0] == 'ffmpeg' and 'pcm_s16be' in aiff and aiff[-1] == 'out.aiff'
    assert aiff[aiff.index('-f') + 1] == 'aiff'
    assert '-c:a' in aiff and 'pcm_s16be' in aiff
    alac = alac_encode_argv(WAV, Path('out.m4a'))
    assert alac[0] == 'ffmpeg' and 'alac' in alac and alac[-1] == 'out.m4a'
    assert _flag(alac, '-compression_level') == '2'  # the encoder's best (and default) level
    # CDDA stays 16-bit and 44.1 kHz: no sample-format, rate or channel flags.
    for cmd in (
        alac,
        flac_encode_argv(WAV, Path('o.flac'), 5),
        opus_ffmpeg_argv(WAV, Path('o.opus'), 160),
    ):
        assert not {'-ar', '-sample_fmt', '-ac', '-af', '-filter:a'} & set(cmd)


def test_every_ffmpeg_argv_includes_nostdin_before_input() -> None:
    """Every encode / verify command disables stdin before opening the input."""
    cmds = [
        flac_encode_argv(WAV, Path('out.flac'), 5),
        mp3_encode_argv(WAV, Path('out.mp3'), 'v0'),
        aac_encode_argv(WAV, Path('out.m4a'), 'cbr256'),
        opus_ffmpeg_argv(WAV, Path('out.opus'), 160),
        vorbis_encode_argv(WAV, Path('out.ogg'), 'q5'),
        aiff_encode_argv(WAV, Path('out.aiff')),
        wavpack_ffmpeg_argv(WAV, Path('out.wv'), 'high'),
        alac_encode_argv(WAV, Path('out.m4a')),
        pcm_md5_argv(Path('x.flac')),
    ]
    for cmd in cmds:
        assert cmd[0] == 'ffmpeg'
        assert '-nostdin' in cmd
        assert cmd.index('-nostdin') < cmd.index('-i')


def test_pcm_md5_argv_and_parse() -> None:
    cmd = pcm_md5_argv(Path('x.flac'))
    assert cmd[0] == 'ffmpeg'
    assert cmd[-3:] == ['-f', 'md5', '-']
    assert 'pcm_s16le' in cmd
    assert (
        parse_pcm_md5('MD5=0123456789ABCDEF0123456789abcdef\n')
        == '0123456789abcdef0123456789abcdef'
    )
    assert parse_pcm_md5('MD5=short') is None
    assert parse_pcm_md5('') is None


@pytest.fixture
def fake_ffmpeg(monkeypatch):
    monkeypatch.setattr(encode_mod, '_ffmpeg_version_label', lambda: 'ffmpeg 7.0.2')
    encode_mod.encoder_tag_for_format.cache_clear()
    yield
    encode_mod.encoder_tag_for_format.cache_clear()


def test_summaries_report_ffmpeg_version_and_real_flags(fake_ffmpeg) -> None:
    flac = encode_command_summary('flac', flac_compression=8)
    assert flac.startswith('ffmpeg 7.0.2 -c:a flac -compression_level 8')
    assert '--verify' not in flac and 'checked' in flac
    mp3 = encode_command_summary('mp3', mp3_quality='v2')
    assert mp3.startswith('ffmpeg 7.0.2 -c:a libmp3lame -q:a 2 (libmp3lame')
    assert encode_command_summary('mp3', mp3_quality='cbr192').startswith(
        'ffmpeg 7.0.2 -c:a libmp3lame -b:a 192k -compression_level 2'
    )
    opus = encode_command_summary('opus', opus_bitrate=128)
    assert 'ffmpeg 7.0.2 -c:a libopus -b:a 128k -vbr on -application audio' in opus
    assert 'opusenc' not in opus
    vorbis = encode_command_summary('vorbis', vorbis_quality='q6')
    assert vorbis.startswith('ffmpeg 7.0.2 -c:a libvorbis -q:a 6')
    assert '~192 kbps' in vorbis
    wv = encode_command_summary('wavpack', wavpack_compression='veryhigh')
    assert wv.startswith('ffmpeg 7.0.2 -c:a wavpack -compression_level 4')
    assert 'Default' not in encode_command_summary('wavpack')
    assert encode_command_summary('alac').startswith('ffmpeg 7.0.2 -c:a alac -compression_level 2')
    aac = encode_command_summary('aac', aac_quality='vbr5')
    assert aac.startswith('ffmpeg 7.0.2 -c:a aac')
    assert 'libfdk' not in aac and 'FDK' not in aac
    assert encode_command_summary('wav') == 'WAV copy (uncompressed PCM)'
    assert 'aiff' in encode_command_summary('aiff').lower()


def test_encoder_tags_are_ffmpeg_codec(fake_ffmpeg) -> None:
    assert encoder_tag_for_format('wav') == 'WAV (PCM)'
    assert encoder_tag_for_format('flac') == 'ffmpeg 7.0.2 (flac)'
    assert encoder_tag_for_format('mp3') == 'ffmpeg 7.0.2 (libmp3lame)'
    assert encoder_tag_for_format('opus') == 'ffmpeg 7.0.2 (libopus)'
    assert encoder_tag_for_format('vorbis') == 'ffmpeg 7.0.2 (libvorbis)'
    assert encoder_tag_for_format('wavpack') == 'ffmpeg 7.0.2 (wavpack)'
    assert encoder_tag_for_format('alac') == 'ffmpeg 7.0.2 (alac)'
    assert encoder_tag_for_format('aiff') == 'ffmpeg 7.0.2 (pcm_s16be)'
    assert encoder_tag_for_format('aac') == 'ffmpeg 7.0.2 (aac)'


_ENCODERS_TEXT = """Encoders:
 V..... = Video
 A..... = Audio
 ------
 A....D aac                  AAC (Advanced Audio Coding)
 A....D flac                 FLAC (Free Lossless Audio Codec)
 A....D libmp3lame           libmp3lame MP3 (MPEG audio layer 3) (codec mp3)
 V....D libx264              libx264 H.264
"""


class _Proc:
    def __init__(self, out: str) -> None:
        self.stdout = out
        self.stderr = ''
        self.returncode = 0


def _fake_encoders(monkeypatch, text: str | None, *, which: str | None = '/usr/bin/ffmpeg'):
    monkeypatch.setattr(encode_mod.shutil, 'which', lambda _name: which)
    calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        calls.append(cmd)
        return _Proc(text or '')

    monkeypatch.setattr(encode_mod, 'run_tool', fake_run)
    ffmpeg_encoders.cache_clear()
    native_aac_uses_nmr_vbr.cache_clear()
    return calls


@pytest.fixture(autouse=True)
def _reset_caches():
    yield
    ffmpeg_encoders.cache_clear()
    native_aac_uses_nmr_vbr.cache_clear()


def test_ffmpeg_encoders_parses_audio_names_and_is_cached(monkeypatch) -> None:
    calls = _fake_encoders(monkeypatch, _ENCODERS_TEXT)
    names = ffmpeg_encoders()
    assert names == frozenset({'aac', 'flac', 'libmp3lame'})  # video encoders ignored
    assert ffmpeg_encoders() is names
    assert len(calls) == 1  # one probe shared by every check
    assert '-nostdin' in calls[0]


def test_native_aac_is_used_even_when_libfdk_is_present(monkeypatch) -> None:
    """libfdk_aac in the ffmpeg build must not change argv, tags, or summaries."""
    _fake_encoders(monkeypatch, _ENCODERS_TEXT + ' A....D libfdk_aac  Fraunhofer FDK AAC\n')
    assert 'libfdk_aac' in (ffmpeg_encoders() or ())
    cmd = aac_encode_argv(WAV, Path('out.m4a'), 'vbr3')
    assert _flag(cmd, '-c:a') == 'aac'
    assert 'libfdk_aac' not in cmd and '-afterburner' not in cmd
    monkeypatch.setattr(encode_mod, '_ffmpeg_version_label', lambda: 'ffmpeg 7.0.2')
    encode_mod.encoder_tag_for_format.cache_clear()
    assert encoder_tag_for_format('aac') == 'ffmpeg 7.0.2 (aac)'
    assert 'libfdk' not in encode_command_summary('aac')
    encode_mod.encoder_tag_for_format.cache_clear()


def test_missing_ffmpeg_is_reported_for_every_encoded_format(monkeypatch) -> None:
    _fake_encoders(monkeypatch, None, which=None)
    assert ffmpeg_encoders() is None
    for fmt in ('flac', 'mp3', 'aac', 'opus', 'vorbis', 'wavpack', 'alac', 'aiff'):
        assert missing_encoder_message(fmt) == 'ffmpeg not found (install ffmpeg)'
    assert missing_encoder_message('wav') is None  # no encoder needed


def test_missing_encoder_names_the_codec(monkeypatch) -> None:
    _fake_encoders(monkeypatch, _ENCODERS_TEXT)
    assert missing_encoder_message('flac') is None
    assert missing_encoder_message('mp3') is None
    for fmt, codec in (
        ('opus', 'libopus'),
        ('vorbis', 'libvorbis'),
        ('wavpack', 'wavpack'),
        ('alac', 'alac'),
    ):
        msg = missing_encoder_message(fmt)
        assert msg is not None and codec in msg and 'ffmpeg' in msg


def test_unrunnable_ffmpeg_counts_as_missing(monkeypatch) -> None:
    _fake_encoders(monkeypatch, 'garbage without encoders')
    assert ffmpeg_encoders() is None
    assert missing_encoder_message('flac') == 'ffmpeg not found (install ffmpeg)'


@pytest.mark.parametrize(
    ('banner', 'label'),
    [
        ('ffmpeg version n9.1-7-gb19b76de55-20261130 Copyright (c) 2000-2026', 'ffmpeg 9.1'),
        ('ffmpeg version 8.0.1-3ubuntu2 Copyright (c) 2000-2025', 'ffmpeg 8.0.1'),
        ('ffmpeg version 7.1.5-0+deb13u1 Copyright (c) 2000-2026', 'ffmpeg 7.1.5'),
        ('ffmpeg version N-118000-gabcdef Copyright (c) 2000-2026', 'ffmpeg'),
        ('something else entirely', 'ffmpeg'),
    ],
)
def test_ffmpeg_version_label_strips_git_n_prefix(monkeypatch, banner: str, label: str) -> None:
    monkeypatch.setattr(encode_mod.shutil, 'which', lambda _name: '/usr/bin/ffmpeg')
    monkeypatch.setattr(encode_mod, '_run_version_text', lambda *_a, **_k: banner + '\n')
    encode_mod._ffmpeg_version_label.cache_clear()
    encode_mod.encoder_tag_for_format.cache_clear()
    try:
        assert encode_mod._ffmpeg_version_label() == label
        assert encoder_tag_for_format('aac') == f'{label} (aac)'
    finally:
        encode_mod._ffmpeg_version_label.cache_clear()
        encode_mod.encoder_tag_for_format.cache_clear()
