# SPDX-License-Identifier: GPL-3.0-or-later
"""ffmpeg encoder command lines for CDDA WAV → FLAC / MP3 / AAC / Opus / Vorbis / ….

Every format is encoded by ffmpeg; no standalone ``flac``, ``lame``,
``opusenc`` or ``wavpack`` binaries are used. The ripped PCM is passed through
unchanged: no gain, EQ, fade, channel remix, or forced resample flags.
Compression uses stock quality presets only.

  * FLAC — ``-c:a flac -compression_level 0..8`` (lossless).
  * MP3  — ``libmp3lame``: ``-q:a n`` (LAME ``-V n``) or ``-b:a nk`` (CBR).
    ffmpeg never writes ReplayGain tags (we tag after encode).
  * AAC  — native ``aac`` with ``-q:a`` VBR (or ``-b:a`` for CBR presets).
    AAC-LC only; no HE-AAC, no custom filters.
  * Opus — ``libopus`` VBR, audio application. (Opus packets are always
    48 kHz internally; that is the codec, not a Ready2Rip pre-process.)
  * Vorbis — ``libvorbis`` ``-q:a 4..10`` in an ``.ogg`` container.
  * AIFF — ``pcm_s16be`` classic AIFF (bit-identical CDDA PCM).
  * WavPack — ``wavpack`` with ``-compression_level`` presets (lossless).
  * ALAC — ``alac`` in an ``.m4a`` container (bit-identical PCM).

Lossless encodes (FLAC / WavPack / ALAC) are verified after encoding by
decoding the output with ffmpeg and comparing an MD5 of the PCM with the
source WAV's (see :func:`pcm_md5_argv`).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

from ready2rip.settings_defs import (
    ffmpeg_args_for_mp3_quality,
    ffmpeg_args_for_vorbis_quality,
    normalize_aac_quality,
    normalize_mp3_quality,
    normalize_vorbis_quality,
    normalize_wavpack_level,
)
from ready2rip.util import subprocess_env_for

# WavPack preset → ffmpeg ``-compression_level``. ffmpeg's levels line up with
# the wavpack CLI as 0 = -f, 1 = default, 2 = -h, 3 = -hh and 4-8 = -hh plus
# -x extra processing. Measured on 40 s of stereo music, level 3 is 0.85 %
# smaller than 2 at ~0.04x real time, while each step past 4 costs several
# times more encode time for under 0.1 % — 'high' is level 3, 'veryhigh' 4.
_WAVPACK_LEVELS: dict[str, int] = {
    'fast': 0,
    'normal': 1,
    'high': 3,
    'veryhigh': 4,
}

# Encoding-panel VBR 1–5 → ffmpeg native ``aac`` ``-q:a`` (pre-9.1 twoloop/fast).
# Higher values ≈ higher bitrate / quality on that older scale.
_AAC_VBR_TO_NATIVE_Q = {
    1: 0.5,
    2: 0.9,
    3: 1.3,
    4: 1.7,
    5: 2.0,
}

# FFmpeg 9.1+ NMR coder (doc/encoders.texi, release/9.1): ``-q:a 1`` lands near
# 128 kbps for typical stereo music; each doubling raises the rate by roughly
# a third; values above about 6 make no further difference. VBR 1–5 span that
# documented useful range so the same panel labels stay meaningful. Pre-9.1
# builds keep the table above.
_AAC_VBR_TO_NMR_Q = {
    1: 1.0,
    2: 2.0,
    3: 3.0,
    4: 4.0,
    5: 6.0,
}

# Format id → (ffmpeg encoder that must exist, name shown in errors).
REQUIRED_ENCODERS: dict[str, tuple[str, str]] = {
    'flac': ('flac', 'FLAC'),
    'mp3': ('libmp3lame', 'MP3'),
    'aac': ('aac', 'AAC'),
    'opus': ('libopus', 'Opus'),
    'vorbis': ('libvorbis', 'Ogg Vorbis'),
    'wavpack': ('wavpack', 'WavPack'),
    'alac': ('alac', 'ALAC'),
    'aiff': ('pcm_s16be', 'AIFF'),
}

# Lossless formats whose output is decoded and compared with the source PCM.
VERIFIED_LOSSLESS_FORMATS = frozenset({'flac', 'wavpack', 'alac'})

_ENCODER_LINE = re.compile(r'^\s*A[.\w]{5}\s+(\w+)')


def _ffmpeg_prefix(wav_path: Path) -> list[str]:
    return ['ffmpeg', '-y', '-loglevel', 'error', '-nostdin', '-i', str(wav_path)]


# MP4/M4A edit list (elst) precision. ffmpeg < 9.1 defaults to a movie
# timescale of 1000, so the edit-list segment duration is rounded to whole
# milliseconds. At 44.1 kHz one millisecond is 44.1 samples, so an AAC track
# whose length is not a whole number of milliseconds loses up to 44 samples at
# its end when a player honours the edit list (gap between consecutive tracks).
# A movie timescale equal to the sample rate makes the edit list sample-exact.
# FFmpeg 9.1+ already picks the sample rate for audio-only MP4; setting it
# explicitly keeps older ffmpeg (e.g. distro 7.x/8.x) gapless too.
_MP4_GAPLESS_TIMESCALE = ['-movie_timescale', '44100']

# Drop the container's own "Lavf" encoder tag: tags are written after encode.
_CLEAN_METADATA = ['-map_metadata', '-1', '-fflags', '+bitexact']


def flac_codec_flags(compression: int) -> list[str]:
    level = max(0, min(8, int(compression)))
    return ['-c:a', 'flac', '-compression_level', str(level)]


def mp3_codec_flags(quality: str) -> list[str]:
    return ['-c:a', 'libmp3lame', *ffmpeg_args_for_mp3_quality(normalize_mp3_quality(quality))]


def opus_codec_flags(bitrate_kbps: int) -> list[str]:
    bitrate = max(6, min(512, int(bitrate_kbps)))
    return [
        '-c:a',
        'libopus',
        '-b:a',
        f'{bitrate}k',
        '-vbr',
        'on',
        '-application',
        'audio',
        '-compression_level',
        '10',
    ]


def vorbis_codec_flags(quality: str) -> list[str]:
    return ['-c:a', 'libvorbis', *ffmpeg_args_for_vorbis_quality(normalize_vorbis_quality(quality))]


def wavpack_codec_flags(level: str = 'high') -> list[str]:
    preset = normalize_wavpack_level(level)
    compression = _WAVPACK_LEVELS.get(preset, _WAVPACK_LEVELS['high'])
    return ['-c:a', 'wavpack', '-compression_level', str(compression)]


def alac_codec_flags() -> list[str]:
    return ['-c:a', 'alac', '-compression_level', '2']


def flac_encode_argv(wav_path: Path, out_path: Path, compression: int) -> list[str]:
    """ffmpeg ``flac`` ``-compression_level 0..8`` — bit-identical PCM.

    The engine decodes the result and compares PCM hashes afterwards (the
    replacement for ``flac --verify``).
    """
    return [
        *_ffmpeg_prefix(wav_path),
        *flac_codec_flags(compression),
        *_CLEAN_METADATA,
        str(out_path),
    ]


def mp3_encode_argv(wav_path: Path, out_path: Path, quality: str) -> list[str]:
    """Stock LAME via ffmpeg: VBR ``-q:a`` (= ``-V``) or CBR ``-b:a``."""
    return [
        *_ffmpeg_prefix(wav_path),
        *mp3_codec_flags(quality),
        *_CLEAN_METADATA,
        str(out_path),
    ]


def vorbis_encode_argv(wav_path: Path, out_path: Path, quality: str) -> list[str]:
    """Ogg Vorbis via ffmpeg ``libvorbis`` VBR quality (``-q:a 4..10``)."""
    return [
        *_ffmpeg_prefix(wav_path),
        *vorbis_codec_flags(quality),
        '-f',
        'ogg',
        str(out_path),
    ]


@lru_cache(maxsize=1)
def ffmpeg_encoders() -> frozenset[str] | None:
    """Names of ffmpeg's audio encoders (cached per process).

    ``None`` when ffmpeg is missing or could not be run.
    """
    ffmpeg = shutil.which('ffmpeg')
    if ffmpeg is None:
        return None
    encoders_cmd = [ffmpeg, '-hide_banner', '-nostdin', '-encoders']
    try:
        proc = subprocess.run(
            encoders_cmd,
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=15,
            env=subprocess_env_for(encoders_cmd),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    names = {
        m.group(1) for line in (proc.stdout or '').splitlines() if (m := _ENCODER_LINE.match(line))
    }
    return frozenset(names) if names else None


def missing_encoder_message(fmt: str) -> str | None:
    """Why ffmpeg cannot encode *fmt*, or ``None`` when it can (or needs no encoder)."""
    spec = REQUIRED_ENCODERS.get((fmt or '').strip().lower())
    if spec is None:
        return None
    encoders = ffmpeg_encoders()
    if encoders is None:
        return 'ffmpeg not found (install ffmpeg)'
    codec, label = spec
    if codec not in encoders:
        return (
            f'ffmpeg has no {codec} encoder, which {label} needs '
            f'(install an ffmpeg build with {codec})'
        )
    return None


@lru_cache(maxsize=1)
def native_aac_uses_nmr_vbr() -> bool:
    """True when ffmpeg's native ``aac`` encoder uses the 9.1+ NMR VBR scale.

    Detected by the presence of ``aac_rc`` (added with the NMR coder), not by
    parsing a version string, so custom or backported builds are handled.
    Older ffmpeg (and a missing binary) keep the pre-9.1 quality map.
    """
    ffmpeg = shutil.which('ffmpeg')
    if ffmpeg is None:
        return False
    help_cmd = [ffmpeg, '-hide_banner', '-nostdin', '-h', 'encoder=aac']
    try:
        proc = subprocess.run(
            help_cmd,
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=15,
            env=subprocess_env_for(help_cmd),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    text = f'{proc.stdout or ""}\n{proc.stderr or ""}'
    return 'aac_rc' in text


def aac_vbr_qscale(mode: int, *, nmr: bool | None = None) -> str:
    """``-q:a`` value for Encoding-panel VBR *mode* (1–5)."""
    mode = max(1, min(5, int(mode)))
    if nmr is None:
        nmr = native_aac_uses_nmr_vbr()
    table = _AAC_VBR_TO_NMR_Q if nmr else _AAC_VBR_TO_NATIVE_Q
    return str(table.get(mode, table[3]))


def aac_encode_argv(wav_path: Path, out_path: Path, quality: str) -> list[str]:
    """Stock AAC-LC → ``.m4a`` via ffmpeg's native ``aac`` encoder.

    Presets match the Encoding panel (VBR 1–5 / CBR). No resample, profile
    override, or psychoacoustic tweaks beyond encoder defaults. VBR ``-q:a``
    values follow the 9.1 NMR scale when that encoder is present, otherwise
    the pre-9.1 map.
    """
    q = normalize_aac_quality(quality)
    cmd = [*_ffmpeg_prefix(wav_path), '-c:a', 'aac']

    if q.startswith('vbr') and q[3:].isdigit():
        mode = max(1, min(5, int(q[3:])))
        # Native aac VBR via quality scale (not a CBR bitrate stand-in).
        cmd.extend(['-q:a', aac_vbr_qscale(mode)])
    elif q.startswith('cbr') and q[3:].isdigit():
        cmd.extend(['-b:a', f'{int(q[3:])}k'])
    else:
        cmd.extend(['-b:a', '256k'])

    # Container hint only (moov at start); does not alter audio samples.
    cmd.extend(['-movflags', '+faststart', *_MP4_GAPLESS_TIMESCALE, str(out_path)])
    return cmd


def opus_ffmpeg_argv(wav_path: Path, out_path: Path, bitrate_kbps: int) -> list[str]:
    """ffmpeg ``libopus`` VBR, audio application (the Opus music preset)."""
    return [
        *_ffmpeg_prefix(wav_path),
        *opus_codec_flags(bitrate_kbps),
        str(out_path),
    ]


def aiff_encode_argv(wav_path: Path, out_path: Path) -> list[str]:
    """Classic AIFF (big-endian 16-bit PCM) via ffmpeg — no resample/dither."""
    return [
        *_ffmpeg_prefix(wav_path),
        '-c:a',
        'pcm_s16be',
        '-f',
        'aiff',
        str(out_path),
    ]


def wavpack_ffmpeg_argv(
    wav_path: Path,
    out_path: Path,
    level: str = 'high',
) -> list[str]:
    """Lossless WavPack via ffmpeg ``wavpack`` ``-compression_level`` presets."""
    return [
        *_ffmpeg_prefix(wav_path),
        *wavpack_codec_flags(level),
        *_CLEAN_METADATA,
        str(out_path),
    ]


def alac_encode_argv(wav_path: Path, out_path: Path) -> list[str]:
    """Apple Lossless in ``.m4a`` via ffmpeg — no resample/dither.

    ``-compression_level 2`` is the encoder's best (and default) level; it is
    spelled out so the rip log and a future ffmpeg default change agree.
    """
    return [
        *_ffmpeg_prefix(wav_path),
        *alac_codec_flags(),
        '-movflags',
        '+faststart',
        *_MP4_GAPLESS_TIMESCALE,
        str(out_path),
    ]


def pcm_md5_argv(path: Path) -> list[str]:
    """Decode the first audio stream of *path* to s16le and print its MD5."""
    return [
        'ffmpeg',
        '-nostdin',
        '-v',
        'error',
        '-i',
        str(path),
        '-map',
        '0:a:0',
        '-c:a',
        'pcm_s16le',
        '-f',
        'md5',
        '-',
    ]


def parse_pcm_md5(stdout: str) -> str | None:
    """Extract the hex digest from ffmpeg's ``MD5=…`` line."""
    for line in (stdout or '').splitlines():
        key, _sep, value = line.strip().partition('=')
        if key.upper() == 'MD5' and re.fullmatch(r'[0-9a-fA-F]{32}', value):
            return value.lower()
    return None


def encode_command_summary(
    fmt: str,
    *,
    flac_compression: int = 5,
    wavpack_compression: str = 'high',
    mp3_quality: str = 'v0',
    aac_quality: str = 'cbr256',
    opus_bitrate: int = 160,
    vorbis_quality: str = 'q5',
) -> str:
    """One-line description for the rip log (the real ffmpeg flags)."""
    from ready2rip.settings_defs import (
        rip_log_aac_quality,
        rip_log_vorbis_quality,
        rip_log_wavpack_level,
    )

    fmt = (fmt or '').strip().lower()
    ff = _ffmpeg_version_label()
    verified = 'PCM unaltered; decoded output checked against the source PCM'
    if fmt == 'flac':
        return f'{ff} {" ".join(flac_codec_flags(flac_compression))} (lossless; {verified})'
    if fmt == 'wavpack':
        label = rip_log_wavpack_level(normalize_wavpack_level(wavpack_compression))
        flags = ' '.join(wavpack_codec_flags(wavpack_compression))
        return f'{ff} {flags} ({label}; lossless; {verified})'
    if fmt == 'alac':
        return f'{ff} {" ".join(alac_codec_flags())} (Apple Lossless .m4a; {verified})'
    if fmt == 'mp3':
        return f'{ff} {" ".join(mp3_codec_flags(mp3_quality))} (stock LAME; no resample/scale)'
    if fmt == 'aac':
        q = normalize_aac_quality(aac_quality)
        return f'{ff} -c:a aac ({rip_log_aac_quality(q)}; stock AAC-LC)'
    if fmt == 'opus':
        flags = ' '.join(opus_codec_flags(opus_bitrate))
        return f'{ff} {flags} (stock Opus; no pre-process)'
    if fmt == 'vorbis':
        flags = ' '.join(vorbis_codec_flags(vorbis_quality))
        return f'{ff} {flags} ({rip_log_vorbis_quality(vorbis_quality)}; stock Vorbis)'
    if fmt == 'wav':
        return 'WAV copy (uncompressed PCM)'
    if fmt == 'aiff':
        return f'{ff} -c:a pcm_s16be -f aiff (classic AIFF; PCM unaltered)'
    return fmt or 'unknown'


def _run_version_text(argv: list[str], *, timeout: float = 20.0) -> str:
    try:
        proc = subprocess.run(
            argv,
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            env=subprocess_env_for(argv),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ''
    return ((proc.stdout or '') + '\n' + (proc.stderr or '')).strip()


def _first_nonempty_line(text: str) -> str:
    for line in (text or '').splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ''


@lru_cache(maxsize=1)
def _ffmpeg_version_label() -> str:
    """``ffmpeg X.Y`` (``ffmpeg`` when the version cannot be read)."""
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        return 'ffmpeg'
    parts = _first_nonempty_line(_run_version_text([ffmpeg, '-nostdin', '-version'])).split()
    if len(parts) >= 3 and parts[0].lower() == 'ffmpeg' and parts[1] == 'version':
        # Static builds report ``n9.1-7-g…``; drop the git ``n`` prefix.
        ver = parts[2].split('-', 1)[0].lstrip('nN')
        return f'ffmpeg {ver}' if ver else 'ffmpeg'
    return 'ffmpeg'


# Encoder tag codec name per format (``ffmpeg X.Y (codec)``).
_TAG_CODEC = {
    'flac': 'flac',
    'wavpack': 'wavpack',
    'alac': 'alac',
    'mp3': 'libmp3lame',
    'aac': 'aac',
    'opus': 'libopus',
    'vorbis': 'libvorbis',
    'aiff': 'pcm_s16be',
}


@lru_cache(maxsize=16)
def encoder_tag_for_format(fmt: str) -> str:
    """Encoder tag string: ``ffmpeg X.Y (codec)`` for *fmt* (always written)."""
    key = (fmt or '').strip().lower()
    if key in _TAG_CODEC:
        return f'{_ffmpeg_version_label()} ({_TAG_CODEC[key]})'
    if key == 'wav':
        return 'WAV (PCM)'
    return key or 'unknown'
