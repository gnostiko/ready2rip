# SPDX-License-Identifier: GPL-3.0-or-later
"""Preference constants and pure helpers (no PyGObject — safe for CI unit tests)."""

from __future__ import annotations

# Primary rip formats — lossless / PCM only.
ENCODERS = (
    ('wav', 'WAV (Uncompressed)'),
    ('aiff', 'AIFF (Uncompressed)'),
    ('flac', 'FLAC (Lossless)'),
    ('wavpack', 'WavPack (Lossless)'),
    ('alac', 'ALAC (Lossless)'),
)

ENCODER_IDS = frozenset(e[0] for e in ENCODERS)

# Secondary “Also encode lossy” codecs (lossy companions to a primary encode).
ALSO_ENCODERS = (
    ('mp3', 'LAME MP3'),
    ('aac', 'FDK AAC'),
    ('qaac', 'QAAC'),
    ('opus', 'Opus'),
)

ALSO_ENCODER_IDS = frozenset(e[0] for e in ALSO_ENCODERS)

# Where secondary encodes are written relative to the album folder.
ALSO_FOLDER_LAYOUTS = (
    ('format_subdir', 'Subfolder by format'),
    ('same_folder', 'Same album folder'),
    ('custom_folder', 'Custom folder'),
)

ALSO_FOLDER_LAYOUT_IDS = frozenset(e[0] for e in ALSO_FOLDER_LAYOUTS)

# How lyrics are stored when “Save lyrics (lossless)” is on.
LYRICS_SAVE_MODES = (
    ('both', 'Embed and sidecar'),
    ('embed', 'Embed in tags'),
    ('sidecar', 'Sidecar files only'),
)
LYRICS_SAVE_MODE_IDS = frozenset(m[0] for m in LYRICS_SAVE_MODES)
DEFAULT_LYRICS_SAVE_MODE = 'both'


def normalize_lyrics_save_mode(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in LYRICS_SAVE_MODE_IDS:
        return raw
    return DEFAULT_LYRICS_SAVE_MODE


# Rip banner fill: Adwaita success green vs album-art accent wash.
PROGRESS_FILL_MODES: tuple[tuple[str, str], ...] = (
    ('theme', 'Theme green'),
    ('album-art', 'Album art'),
)
PROGRESS_FILL_MODE_IDS = frozenset(m[0] for m in PROGRESS_FILL_MODES)
DEFAULT_PROGRESS_FILL = 'theme'


def normalize_progress_fill(value: str | None) -> str:
    raw = (value or '').strip().lower().replace('_', '-')
    if raw in PROGRESS_FILL_MODE_IDS:
        return raw
    return DEFAULT_PROGRESS_FILL


def lyrics_mode_writes_tags(mode: str | None) -> bool:
    return normalize_lyrics_save_mode(mode) in ('embed', 'both')


def lyrics_mode_writes_sidecar(mode: str | None) -> bool:
    return normalize_lyrics_save_mode(mode) in ('sidecar', 'both')


def normalize_also_encode_format(value: str | None) -> str:
    """Secondary encode is always a lossy companion codec."""
    raw = (value or '').strip().lower()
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
    ('veryhigh', 'Very high'),
    ('extra', 'High + extra'),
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


# LAME presets: VBR (-V n) and CBR (-b n) — lowest quality → highest.
# (LAME V5 is the lowest VBR quality here; V0 is the highest.)
MP3_QUALITIES = (
    ('v5', 'V5 (VBR)'),
    ('v4', 'V4 (VBR)'),
    ('v3', 'V3 (VBR)'),
    ('v2', 'V2 (VBR)'),
    ('v1', 'V1 (VBR)'),
    ('v0', 'V0 (VBR)'),
    ('cbr128', '128 kbps CBR'),
    ('cbr192', '192 kbps CBR'),
    ('cbr256', '256 kbps CBR'),
    ('cbr320', '320 kbps CBR'),
)

MP3_QUALITY_IDS = frozenset(q[0] for q in MP3_QUALITIES)

# Opus VBR target bitrates (kbps) — lowest → highest.
OPUS_BITRATES = (96, 128, 160, 192, 256)

# Fraunhofer FDK AAC presets (VBR 1–5) + CBR — lowest quality → highest.
# Native ffmpeg ``aac`` uses ``-q:a`` for VBR presets when FDK is absent.
AAC_QUALITIES = (
    ('vbr1', 'VBR 1'),
    ('vbr2', 'VBR 2'),
    ('vbr3', 'VBR 3'),
    ('vbr4', 'VBR 4'),
    ('vbr5', 'VBR 5 (highest)'),
    ('cbr128', '128 kbps CBR'),
    ('cbr192', '192 kbps CBR'),
    ('cbr256', '256 kbps CBR'),
    ('cbr320', '320 kbps CBR'),
)

AAC_QUALITY_IDS = frozenset(q[0] for q in AAC_QUALITIES)

# Popular qaac presets (Apple AAC via Wine) — lowest → highest within each mode.
QAAC_QUALITIES = (
    ('tvbr82', 'TVBR 82 (~192 kbps)'),
    ('tvbr91', 'TVBR 91 (~224 kbps)'),
    ('tvbr100', 'TVBR 100 (~256 kbps)'),
    ('cvbr256', 'CVBR 256 kbps'),
    ('cbr256', 'CBR 256 kbps'),
)

QAAC_QUALITY_IDS = frozenset(q[0] for q in QAAC_QUALITIES)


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


def lame_args_for_mp3_quality(quality: str) -> list[str]:
    """LAME flags for a stored mp3-quality id (without input/output paths)."""
    q = normalize_mp3_quality(quality)
    if q.startswith('v') and q[1:].isdigit():
        return ['-V', q[1:]]
    if q.startswith('cbr'):
        br = q[3:]
        if br.isdigit():
            return ['-b', br]
    return ['-V', '0']


def rip_log_mp3_quality(quality: str) -> str:
    """Human-readable MP3 setting for the rip log."""
    q = normalize_mp3_quality(quality)
    if q.startswith('v') and q[1:].isdigit():
        return f'LAME -V{q[1:]} (VBR)'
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
        return f'FDK AAC VBR {q[3:]}'
    if q.startswith('cbr') and q[3:].isdigit():
        return f'{q[3:]} kBit/s CBR AAC'
    return q.upper()


def normalize_qaac_quality(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in QAAC_QUALITY_IDS:
        return raw
    return 'cvbr256'


def rip_log_qaac_quality(quality: str) -> str:
    """Human-readable QAAC setting for the rip log."""
    q = normalize_qaac_quality(quality)
    if q.startswith('tvbr') and q[4:].isdigit():
        return f'qaac TVBR {q[4:]}'
    if q.startswith('cvbr') and q[4:].isdigit():
        return f'qaac CVBR {q[4:]} kBit/s'
    if q.startswith('cbr') and q[3:].isdigit():
        return f'qaac CBR {q[3:]} kBit/s'
    return f'qaac {q.upper()}'


def opus_bitrate_label(bitrate: int) -> str:
    return f'{int(bitrate)} kbps VBR'


# When an output path already exists (re-rip / same templates).
EXISTING_FILE_POLICIES = (
    ('overwrite', 'Overwrite'),
    ('ask', 'Ask'),
    ('skip', 'Skip existing'),
    ('version', 'Keep both'),
)
EXISTING_FILE_POLICY_IDS = frozenset(p[0] for p in EXISTING_FILE_POLICIES)
DEFAULT_EXISTING_FILES_POLICY = 'overwrite'


def normalize_existing_files_policy(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in EXISTING_FILE_POLICY_IDS:
        return raw
    return DEFAULT_EXISTING_FILES_POLICY


# Extraction profile: archival (secure+test&copy), normal (paranoia+repair), burst (-Z).
# Combo labels stay short; subtitles/tooltips explain that “Secure OK” is an
# Archival outcome, not the Normal mode name.
RIP_MODES = (
    ('archival', 'Archival'),
    ('normal', 'Normal'),
    ('burst', 'Burst'),
)
RIP_MODE_SUBTITLES = {
    'archival': 'Secure dual-pass → can report Secure OK',
    'normal': 'Single-pass with repair (not Secure OK)',
    'burst': 'Fast -Z; paranoia off (not Secure OK)',
}
RIP_MODE_TOOLTIP = (
    'Three extract profiles (not verification outcomes).\n'
    'Archival: secure paranoia (-X) + test & copy; a clean rip can be Secure OK.\n'
    'Normal: single-pass paranoia with repair/interpolation; never Secure OK.\n'
    'Burst: single-pass -Z (paranoia disabled); never Secure OK.\n'
    'AccurateRip “DB verified” is separate from Secure OK.'
)
RIP_MODE_IDS = frozenset(m[0] for m in RIP_MODES)
DEFAULT_RIP_MODE = 'archival'


def normalize_rip_mode(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in RIP_MODE_IDS:
        return raw
    return DEFAULT_RIP_MODE


def rip_mode_subtitle(value: str | None) -> str:
    """Short ComboRow subtitle for the selected rip mode."""
    return RIP_MODE_SUBTITLES.get(normalize_rip_mode(value), RIP_MODE_SUBTITLES[DEFAULT_RIP_MODE])


def rip_mode_tooltip(_value: str | None = None) -> str:
    """Full tooltip explaining modes vs Secure OK / DB verified."""
    return RIP_MODE_TOOLTIP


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


# Embed sizes. Lossy caps at 800 px; lossless allows up to 1200 (Roon-friendly).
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
