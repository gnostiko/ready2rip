# SPDX-License-Identifier: GPL-3.0-or-later
"""Preference constants and pure helpers (no PyGObject — safe for CI unit tests)."""

from __future__ import annotations

# Primary rip formats — lossless / PCM only.
ENCODERS = (
    ('wav', 'WAV'),
    ('aiff', 'AIFF'),
    ('flac', 'FLAC'),
    ('wavpack', 'WavPack'),
    ('alac', 'ALAC'),
)

ENCODER_IDS = frozenset(e[0] for e in ENCODERS)

# Secondary “Additional Format” codecs.
ALSO_ENCODERS = (
    ('mp3', 'MP3'),
    ('aac', 'AAC'),
    ('opus', 'Opus'),
    ('vorbis', 'Ogg Vorbis'),
)

ALSO_ENCODER_IDS = frozenset(e[0] for e in ALSO_ENCODERS)

# Where secondary encodes are written relative to the album folder.
ALSO_FOLDER_LAYOUTS = (
    ('format_subdir', 'Subfolder by Format'),
    ('same_folder', 'Same Album Folder'),
    ('custom_folder', 'Custom Folder'),
)

ALSO_FOLDER_LAYOUT_IDS = frozenset(e[0] for e in ALSO_FOLDER_LAYOUTS)

# Where fetched lyrics are saved for lossless rips (Metadata › Lyrics › Save In).
LYRICS_SAVE_MODES = (
    ('both', 'Tags and Sidecar Files'),
    ('embed', 'Tags'),
    ('sidecar', 'Sidecar Files'),
)
LYRICS_SAVE_MODE_IDS = frozenset(m[0] for m in LYRICS_SAVE_MODES)
DEFAULT_LYRICS_SAVE_MODE = 'both'


def normalize_lyrics_save_mode(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in LYRICS_SAVE_MODE_IDS:
        return raw
    return DEFAULT_LYRICS_SAVE_MODE


def lyrics_mode_writes_tags(mode: str | None) -> bool:
    return normalize_lyrics_save_mode(mode) in ('embed', 'both')


def lyrics_mode_writes_sidecar(mode: str | None) -> bool:
    return normalize_lyrics_save_mode(mode) in ('sidecar', 'both')


def quality_row_title(fmt: str) -> str:
    """Preferences row title for a codec's compression, quality, or bitrate."""
    key = (fmt or '').strip().lower()
    if key in ('flac', 'wavpack'):
        return 'Compression'
    if key == 'opus':
        return 'Bitrate'
    return 'Quality'


def normalize_also_encode_format(value: str | None) -> str:
    """Secondary encode is always a lossy companion codec."""
    raw = (value or '').strip().lower()
    # Legacy qaac preference → AAC.
    if raw == 'qaac':
        return 'aac'
    if raw in ALSO_ENCODER_IDS:
        return raw
    return 'mp3'


def normalize_also_encode_folder(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in ALSO_FOLDER_LAYOUT_IDS:
        return raw
    return 'format_subdir'


# FLAC compression levels shown in the Encoding panel.
FLAC_LEVELS = (
    (0, '0 (Fastest)'),
    (1, '1'),
    (2, '2'),
    (3, '3'),
    (4, '4'),
    (5, '5 (Default)'),
    (6, '6'),
    (7, '7'),
    (8, '8 (Smallest)'),
)

# WavPack encode presets (CLI flags / ffmpeg compression_level).
WAVPACK_LEVELS = (
    ('fast', 'Fast'),
    ('normal', 'Normal'),
    ('high', 'High (Default)'),
    ('veryhigh', 'Very High'),
    ('extra', 'High + Extra'),
)
WAVPACK_LEVEL_IDS = frozenset(level for level, _label in WAVPACK_LEVELS)
DEFAULT_WAVPACK_LEVEL = 'high'


def normalize_wavpack_level(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in WAVPACK_LEVEL_IDS:
        return raw
    return DEFAULT_WAVPACK_LEVEL


def rip_log_wavpack_level(level: str) -> str:
    key = normalize_wavpack_level(level)
    for lid, label in WAVPACK_LEVELS:
        if lid == key:
            return label
    return key


# MP3 presets: VBR (LAME -V n) and CBR — lowest quality → highest.
# The kbps in a VBR label is LAME's documented average for 44.1 kHz stereo.
MP3_QUALITIES = (
    ('v9', 'V9 (~65 kbps)'),
    ('v8', 'V8 (~85 kbps)'),
    ('v7', 'V7 (~100 kbps)'),
    ('v6', 'V6 (~115 kbps)'),
    ('v5', 'V5 (~130 kbps)'),
    ('v4', 'V4 (~165 kbps)'),
    ('v3', 'V3 (~175 kbps)'),
    ('v2', 'V2 (~190 kbps)'),
    ('v1', 'V1 (~225 kbps)'),
    ('v0', 'V0 (~245 kbps)'),
    ('cbr128', '128 kbps CBR'),
    ('cbr160', '160 kbps CBR'),
    ('cbr192', '192 kbps CBR'),
    ('cbr256', '256 kbps CBR'),
    ('cbr320', '320 kbps CBR'),
)

MP3_QUALITY_IDS = frozenset(q[0] for q in MP3_QUALITIES)

# Opus VBR target bitrates (kbps) — lowest → highest.
OPUS_BITRATES = (64, 96, 128, 160, 192, 256, 320)

# AAC presets (VBR 1–5) + CBR — lowest quality → highest.
AAC_QUALITIES = (
    ('vbr1', 'VBR 1'),
    ('vbr2', 'VBR 2'),
    ('vbr3', 'VBR 3'),
    ('vbr4', 'VBR 4'),
    ('vbr5', 'VBR 5 (highest)'),
    ('cbr128', '128 kbps CBR'),
    ('cbr160', '160 kbps CBR'),
    ('cbr192', '192 kbps CBR'),
    ('cbr256', '256 kbps CBR'),
    ('cbr320', '320 kbps CBR'),
)

AAC_QUALITY_IDS = frozenset(q[0] for q in AAC_QUALITIES)

# Ogg Vorbis (libvorbis ``-q:a``) — lowest quality → highest. The kbps is the
# usual average for 44.1 kHz stereo; actual VBR rates vary with the music.
VORBIS_QUALITIES = (
    ('q3', 'Q3 (~112 kbps)'),
    ('q4', 'Q4 (~128 kbps)'),
    ('q5', 'Q5 (~160 kbps)'),
    ('q6', 'Q6 (~192 kbps)'),
    ('q7', 'Q7 (~224 kbps)'),
    ('q8', 'Q8 (~256 kbps)'),
    ('q9', 'Q9 (~320 kbps)'),
    ('q10', 'Q10 (~500 kbps)'),
)

VORBIS_QUALITY_IDS = frozenset(q[0] for q in VORBIS_QUALITIES)
DEFAULT_VORBIS_QUALITY = 'q5'


def normalize_mp3_quality(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in MP3_QUALITY_IDS:
        return raw
    return 'v0'


def mp3_quality_from_bitrate(bitrate: int) -> str:
    """Map a legacy CBR bitrate setting to an mp3-quality id."""
    mapping = {
        320: 'cbr320',
        256: 'cbr256',
        192: 'cbr192',
        128: 'cbr128',
    }
    return mapping.get(int(bitrate), 'cbr320')


def ffmpeg_args_for_mp3_quality(quality: str) -> list[str]:
    """ffmpeg ``libmp3lame`` flags for a stored mp3-quality id.

    ``-q:a n`` is LAME's ``-V n``; CBR presets use ``-b:a``.
    """
    q = normalize_mp3_quality(quality)
    if q.startswith('v') and q[1:].isdigit():
        return ['-q:a', q[1:]]
    if q.startswith('cbr'):
        br = q[3:]
        if br.isdigit():
            return ['-b:a', f'{br}k']
    return ['-q:a', '0']


def rip_log_mp3_quality(quality: str) -> str:
    """Human-readable MP3 setting for the rip log."""
    q = normalize_mp3_quality(quality)
    if q.startswith('v') and q[1:].isdigit():
        return f'-V{q[1:]} (VBR)'
    if q.startswith('cbr') and q[3:].isdigit():
        return f'{q[3:]} kBit/s CBR'
    return q.upper()


def normalize_aac_quality(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in AAC_QUALITY_IDS:
        return raw
    return 'cbr256'


def aac_quality_from_bitrate(bitrate: int) -> str:
    """Map a legacy AAC CBR bitrate to an aac-quality id."""
    mapping = {
        320: 'cbr320',
        256: 'cbr256',
        192: 'cbr192',
        128: 'cbr128',
        160: 'cbr192',
        96: 'cbr128',
    }
    return mapping.get(int(bitrate), 'cbr256')


def rip_log_aac_quality(quality: str) -> str:
    """Human-readable AAC setting for the rip log."""
    q = normalize_aac_quality(quality)
    if q.startswith('vbr') and q[3:].isdigit():
        return f'VBR {q[3:]}'
    if q.startswith('cbr') and q[3:].isdigit():
        return f'{q[3:]} kBit/s CBR'
    return q.upper()


def opus_bitrate_label(bitrate: int) -> str:
    return f'{int(bitrate)} kbps VBR'


def normalize_vorbis_quality(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in VORBIS_QUALITY_IDS:
        return raw
    return DEFAULT_VORBIS_QUALITY


def ffmpeg_args_for_vorbis_quality(quality: str) -> list[str]:
    """ffmpeg ``libvorbis`` flags for a stored vorbis-quality id."""
    return ['-q:a', normalize_vorbis_quality(quality)[1:]]


def rip_log_vorbis_quality(quality: str) -> str:
    """Human-readable Vorbis setting for the rip log."""
    q = normalize_vorbis_quality(quality)
    for qid, label in VORBIS_QUALITIES:
        if qid == q:
            return f'{label} VBR'
    return q


# When an output path already exists (re-rip / same templates).
EXISTING_FILE_POLICIES = (
    ('overwrite', 'Overwrite'),
    ('ask', 'Ask'),
    ('skip', 'Skip Existing'),
    ('version', 'Keep Both'),
)
EXISTING_FILE_POLICY_IDS = frozenset(p[0] for p in EXISTING_FILE_POLICIES)
DEFAULT_EXISTING_FILES_POLICY = 'overwrite'


def normalize_existing_files_policy(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in EXISTING_FILE_POLICY_IDS:
        return raw
    return DEFAULT_EXISTING_FILES_POLICY


RIP_MODES = (
    ('archival', 'Secure'),
    ('normal', 'Normal'),
    ('burst', 'Burst'),
)
RIP_MODE_IDS = frozenset(m[0] for m in RIP_MODES)
DEFAULT_RIP_MODE = 'archival'


def normalize_rip_mode(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in RIP_MODE_IDS:
        return raw
    return DEFAULT_RIP_MODE


def migrate_rip_mode_from_legacy(
    *,
    burst_mode: bool,
    test_and_copy: bool,
    stored: str | None = None,
) -> str:
    """Resolve rip-mode from gschema, falling back to legacy bools once."""
    raw = (stored or '').strip().lower()
    if raw in RIP_MODE_IDS:
        return raw
    if burst_mode:
        return 'burst'
    if test_and_copy:
        return 'archival'
    return 'normal'


def derive_extract_flags(rip_mode: str | None) -> tuple[str, bool, bool]:
    """Return ``(rip_mode, burst_mode, test_and_copy)`` for a normalized mode."""
    mode = normalize_rip_mode(rip_mode)
    return mode, mode == 'burst', mode == 'archival'


# Embed sizes. Lossy caps at 800 px; lossless allows up to 1200.
DEFAULT_ARTWORK_MAX_SIZE = 600
ARTWORK_SIZES = (
    (300, '300 px'),
    (500, '500 px'),
    (600, '600 px'),
    (800, '800 px'),
)
ARTWORK_SIZES_LOSSLESS = (
    (300, '300 px'),
    (500, '500 px'),
    (600, '600 px'),
    (800, '800 px'),
    (1000, '1000 px'),
    (1200, '1200 px'),
)
ARTWORK_SIZE_IDS = frozenset(px for px, _label in ARTWORK_SIZES)
ARTWORK_SIZE_LOSSLESS_IDS = frozenset(px for px, _label in ARTWORK_SIZES_LOSSLESS)

# Legacy / odd values → nearest allowed preset (lossy ceiling 800).
_ARTWORK_SIZE_ALIASES_LOSSY = {
    720: 800,
    1000: 800,
    1200: 800,
    0: 800,
}
# Lossless keeps 1000/1200; only map odd legacy values.
_ARTWORK_SIZE_ALIASES_LOSSLESS = {
    720: 800,
    0: 1200,
}


def normalize_artwork_max_size(value: int | None) -> int:
    """Clamp / migrate a *lossy* embed-size preference to a known preset."""
    try:
        raw = int(value) if value is not None else DEFAULT_ARTWORK_MAX_SIZE
    except (TypeError, ValueError):
        return DEFAULT_ARTWORK_MAX_SIZE
    if raw in _ARTWORK_SIZE_ALIASES_LOSSY:
        return _ARTWORK_SIZE_ALIASES_LOSSY[raw]
    if raw in ARTWORK_SIZE_IDS:
        return raw
    return DEFAULT_ARTWORK_MAX_SIZE


def normalize_artwork_max_size_lossless(value: int | None) -> int:
    """Clamp / migrate a *lossless* embed-size preference (up to 1200 px)."""
    try:
        raw = int(value) if value is not None else DEFAULT_ARTWORK_MAX_SIZE
    except (TypeError, ValueError):
        return DEFAULT_ARTWORK_MAX_SIZE
    if raw in _ARTWORK_SIZE_ALIASES_LOSSLESS:
        return _ARTWORK_SIZE_ALIASES_LOSSLESS[raw]
    if raw in ARTWORK_SIZE_LOSSLESS_IDS:
        return raw
    return DEFAULT_ARTWORK_MAX_SIZE
