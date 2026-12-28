# SPDX-License-Identifier: GPL-3.0-or-later
"""Preference constants and pure helpers (no PyGObject — safe for CI unit tests)."""

from __future__ import annotations

from ready2rip.i18n import N_, _

# Primary rip formats — lossless / PCM only.
ENCODERS = (
    ('flac', 'FLAC'),
    ('alac', 'ALAC'),
    ('wavpack', 'WavPack'),
    ('wav', 'WAV'),
    ('aiff', 'AIFF'),
)

ENCODER_IDS = frozenset(e[0] for e in ENCODERS)

# Secondary “Portable Copy” codecs.
ALSO_ENCODERS = (
    ('mp3', 'MP3'),
    ('aac', 'AAC'),
    ('opus', 'Opus'),
    ('vorbis', 'Ogg Vorbis'),
)

ALSO_ENCODER_IDS = frozenset(e[0] for e in ALSO_ENCODERS)

# Where secondary encodes are written relative to the album folder.
ALSO_FOLDER_LAYOUTS = (
    ('format_subdir', N_('Subfolder by Format')),
    ('same_folder', N_('Same Album Folder')),
    ('custom_folder', N_('Custom Folder')),
)

ALSO_FOLDER_LAYOUT_IDS = frozenset(e[0] for e in ALSO_FOLDER_LAYOUTS)

# Where fetched lyrics are saved for lossless rips (Metadata › Lyrics › Save In).
LYRICS_SAVE_MODES = (
    ('both', N_('Tags and Sidecar Files')),
    ('embed', N_('Tags')),
    ('sidecar', N_('Sidecar Files')),
)
LYRICS_SAVE_MODE_IDS = frozenset(m[0] for m in LYRICS_SAVE_MODES)
DEFAULT_LYRICS_SAVE_MODE = 'both'


def normalize_lyrics_save_mode(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in LYRICS_SAVE_MODE_IDS:
        return raw
    return DEFAULT_LYRICS_SAVE_MODE


# Metadata › Tags › Tag Detail — which tags to write (Sort Names is separate).
TAG_DETAILS = (
    ('standard', N_('Standard')),
    ('complete', N_('Complete')),
)
TAG_DETAIL_IDS = frozenset(t[0] for t in TAG_DETAILS)
DEFAULT_TAG_DETAIL = 'standard'


def normalize_tag_detail(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in TAG_DETAIL_IDS:
        return raw
    return DEFAULT_TAG_DETAIL


def lyrics_mode_writes_tags(mode: str | None) -> bool:
    return normalize_lyrics_save_mode(mode) in ('embed', 'both')


def lyrics_mode_writes_sidecar(mode: str | None) -> bool:
    return normalize_lyrics_save_mode(mode) in ('sidecar', 'both')


def quality_row_title(fmt: str) -> str:
    """Preferences row title for a codec's compression, quality, or bitrate."""
    key = (fmt or '').strip().lower()
    if key in ('flac', 'wavpack'):
        return _('Compression')
    if key == 'opus':
        return _('Bitrate')
    return _('Quality')


def normalize_also_encode_format(value: str | None) -> str:
    """Secondary encode is always a lossy companion codec."""
    raw = (value or '').strip().lower()
    # Legacy also-encode id kept only so old settings migrate to AAC.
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


def _nearest(value: int, choices: tuple[int, ...]) -> int:
    """Closest of *choices* to *value*; a tie goes to the higher one."""
    return min(choices, key=lambda c: (abs(c - value), -c))


def _as_int(value: object, default: int) -> int:
    try:
        return int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return default


def with_default_marker(label: str, is_default: bool) -> str:
    """Append "Default" to a dropdown label, inside its parentheses if it has any."""
    if not is_default:
        return label
    if label.endswith(')'):
        # Translators: {label} is a quality preset; Default marks the factory choice.
        return _('{label}, Default)').format(label=label[:-1])
    # Translators: {label} is a quality preset; Default marks the factory choice.
    return _('{label} (Default)').format(label=label)


# FLAC compression levels shown in the Encoding panel (ffmpeg ``flac``
# ``-compression_level``). ffmpeg's levels 0-2 share one fixed-predictor
# setup, 4/6/7 differ from 5 only in search method, and 9-12 add little (11
# and 12 use LPC order 32, which breaks the FLAC "subset" hardware players
# expect), so only the four distinct steps up to 8 are offered.
DEFAULT_FLAC_COMPRESSION = 5
FLAC_LEVELS = (
    (0, N_('0 (Fastest)')),
    (3, N_('3 (Fast)')),
    (5, N_('5 (Default)')),
    (8, N_('8 (Smallest)')),
)
FLAC_LEVEL_IDS = frozenset(level for level, _label in FLAC_LEVELS)


def normalize_flac_compression(value: object) -> int:
    """Map any stored FLAC level (the schema allows 0-8) to the nearest preset."""
    level = _as_int(value, DEFAULT_FLAC_COMPRESSION)
    return _nearest(level, tuple(sorted(FLAC_LEVEL_IDS)))


# WavPack presets. ffmpeg's ``wavpack`` ``-compression_level`` maps to the
# wavpack CLI as 0 = -f, 1 = default, 2 = -h, 3 = -hh, 4-8 = -hh plus -x
# extra processing (libavcodec/wavpackenc.c). The extra levels cost a lot of
# time for very little size (level 8 is ~14x slower than 3 for ~0.3 %
# smaller), so the presets stop at level 4.
WAVPACK_LEVELS = (
    ('fast', N_('Fast')),
    ('normal', N_('Normal')),
    ('high', N_('High (Default)')),
    ('veryhigh', N_('Very High')),
)
WAVPACK_LEVEL_IDS = frozenset(level for level, _label in WAVPACK_LEVELS)
DEFAULT_WAVPACK_LEVEL = 'high'
# Ids that older versions stored and no longer exist as presets.
_LEGACY_WAVPACK_LEVELS = {'extra': 'veryhigh'}


def normalize_wavpack_level(value: str | None) -> str:
    raw = (value or '').strip().lower()
    raw = _LEGACY_WAVPACK_LEVELS.get(raw, raw)
    if raw in WAVPACK_LEVEL_IDS:
        return raw
    return DEFAULT_WAVPACK_LEVEL


def rip_log_wavpack_level(level: str) -> str:
    key = normalize_wavpack_level(level)
    for lid, label in WAVPACK_LEVELS:
        if lid == key:
            return label.removesuffix(' (Default)')
    return key


# MP3 presets: VBR -V0, -V2, -V4 and -V6, plus the usual CBR steps for players
# that need a fixed rate — lowest quality → highest. The kbps in a VBR label is
# the typical average for 44.1 kHz stereo.
DEFAULT_MP3_QUALITY = 'v0'
MP3_QUALITIES = (
    ('v6', N_('V6 (~115 kbps)')),
    ('v4', N_('V4 (~165 kbps)')),
    ('v2', N_('V2 (~190 kbps)')),
    ('v0', N_('V0 (~245 kbps)')),
    ('cbr128', N_('128 kbps CBR')),
    ('cbr192', N_('192 kbps CBR')),
    ('cbr256', N_('256 kbps CBR')),
    ('cbr320', N_('320 kbps CBR')),
)

MP3_QUALITY_IDS = frozenset(q[0] for q in MP3_QUALITIES)

# Ids older versions offered (and the schema still allows) → nearest preset by
# typical VBR bitrate; CBR 160 rounds up so nothing silently drops in rate.
_LEGACY_MP3_QUALITIES = {
    'v9': 'v6',
    'v8': 'v6',
    'v7': 'v6',
    'v5': 'v6',
    'v3': 'v4',
    'v1': 'v0',
    'cbr160': 'cbr192',
}

# Opus VBR target bitrates (kbps) — lowest → highest. 96–128 kbps stereo is
# enough for music storage; 320 sat past anything libopus can use.
DEFAULT_OPUS_BITRATE = 160
OPUS_BITRATES = (64, 96, 128, 160, 192, 256)


def normalize_opus_bitrate(value: object) -> int:
    """Map any stored Opus bitrate (the schema allows 48-512) to the nearest preset."""
    kbps = _as_int(value, DEFAULT_OPUS_BITRATE)
    return _nearest(kbps, OPUS_BITRATES)


# AAC presets: CBR steps plus two VBR levels — lowest quality → highest. On
# ffmpeg 9.1+ VBR is a real constant-noise-to-mask mode (about 200 kbps at
# VBR 3, up to about 270 kbps at VBR 5 for typical music); on older builds it
# is the experimental twoloop quality scale.
DEFAULT_AAC_QUALITY = 'cbr256'
AAC_QUALITIES = (
    ('cbr128', N_('128 kbps CBR')),
    ('cbr192', N_('192 kbps CBR')),
    ('cbr256', N_('256 kbps CBR')),
    ('cbr320', N_('320 kbps CBR')),
    ('vbr3', N_('VBR 3 (~200 kbps)')),
    ('vbr5', N_('VBR 5 (~270 kbps)')),
)

AAC_QUALITY_IDS = frozenset(q[0] for q in AAC_QUALITIES)

# VBR 1/2 round up to VBR 3 and VBR 4 to VBR 5, CBR 160 up to 192.
_LEGACY_AAC_QUALITIES = {
    'vbr1': 'vbr3',
    'vbr2': 'vbr3',
    'vbr4': 'vbr5',
    'cbr160': 'cbr192',
}

# Ogg Vorbis (libvorbis ``-q:a``) — lowest quality → highest. The kbps is the
# usual average for 44.1 kHz stereo; actual VBR rates vary with the music.
DEFAULT_VORBIS_QUALITY = 'q5'
VORBIS_QUALITIES = (
    ('q4', N_('Q4 (~128 kbps)')),
    ('q5', N_('Q5 (~160 kbps)')),
    ('q6', N_('Q6 (~192 kbps)')),
    ('q8', N_('Q8 (~256 kbps)')),
    ('q10', N_('Q10 (~500 kbps)')),
)

VORBIS_QUALITY_IDS = frozenset(q[0] for q in VORBIS_QUALITIES)

# Q3 rounds up to Q4, Q7 up to Q8; Q9 (~320) is nearer Q8 than Q10 (~500).
_LEGACY_VORBIS_QUALITIES = {'q3': 'q4', 'q7': 'q8', 'q9': 'q8'}


def normalize_mp3_quality(value: str | None) -> str:
    raw = (value or '').strip().lower()
    raw = _LEGACY_MP3_QUALITIES.get(raw, raw)
    if raw in MP3_QUALITY_IDS:
        return raw
    return DEFAULT_MP3_QUALITY


def mp3_quality_from_bitrate(bitrate: int) -> str:
    """Map a legacy CBR bitrate setting to an mp3-quality id."""
    steps = (128, 192, 256, 320)
    return f'cbr{_nearest(_as_int(bitrate, 320), steps)}'


def ffmpeg_args_for_mp3_quality(quality: str) -> list[str]:
    """ffmpeg ``libmp3lame`` flags for a stored mp3-quality id.

    ``-q:a n`` selects VBR quality ``n``. CBR presets use ``-b:a`` plus
    ``-compression_level 2``: ffmpeg otherwise leaves the library default of 3,
    which skips substep shaping. VBR needs no such flag; its output is
    byte-identical with or without it.
    """
    q = normalize_mp3_quality(quality)
    if q.startswith('v') and q[1:].isdigit():
        return ['-q:a', q[1:]]
    if q.startswith('cbr'):
        br = q[3:]
        if br.isdigit():
            return ['-b:a', f'{br}k', '-compression_level', '2']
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
    raw = _LEGACY_AAC_QUALITIES.get(raw, raw)
    if raw in AAC_QUALITY_IDS:
        return raw
    return DEFAULT_AAC_QUALITY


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
    # Translators: {n} is the Opus bitrate in kbps.
    return _('{n} kbps VBR').format(n=int(bitrate))


def normalize_vorbis_quality(value: str | None) -> str:
    raw = (value or '').strip().lower()
    raw = _LEGACY_VORBIS_QUALITIES.get(raw, raw)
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
    ('overwrite', N_('Overwrite')),
    ('ask', N_('Ask')),
    ('skip', N_('Skip Existing')),
    ('version', N_('Keep Both')),
)
EXISTING_FILE_POLICY_IDS = frozenset(p[0] for p in EXISTING_FILE_POLICIES)
DEFAULT_EXISTING_FILES_POLICY = 'overwrite'


def normalize_existing_files_policy(value: str | None) -> str:
    raw = (value or '').strip().lower()
    if raw in EXISTING_FILE_POLICY_IDS:
        return raw
    return DEFAULT_EXISTING_FILES_POLICY


RIP_MODES = (
    ('archival', N_('Secure')),
    ('recovery', N_('Recovery')),
    ('burst', N_('Burst')),
)
RIP_MODE_IDS = frozenset(m[0] for m in RIP_MODES)
DEFAULT_RIP_MODE = 'archival'

RECOVERY_TIMEOUT_MINUTES = (
    (10, N_('10 Minutes')),
    (20, N_('20 Minutes')),
    (30, N_('30 Minutes')),
    (0, N_('No Limit')),
)
RECOVERY_TIMEOUT_MINUTE_IDS = frozenset(minutes for minutes, _label in RECOVERY_TIMEOUT_MINUTES)
DEFAULT_RECOVERY_TIMEOUT_MINUTES = 20


def normalize_recovery_timeout_minutes(value: object) -> int:
    """Clamp a stored Recovery time limit to a supported choice."""
    try:
        minutes = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_RECOVERY_TIMEOUT_MINUTES
    if minutes in RECOVERY_TIMEOUT_MINUTE_IDS:
        return minutes
    if 0 < minutes <= 120:
        # Schema allows 0–120; snap unknown values to the default choice.
        return DEFAULT_RECOVERY_TIMEOUT_MINUTES
    return DEFAULT_RECOVERY_TIMEOUT_MINUTES


def normalize_rip_mode(value: str | None) -> str:
    raw = (value or '').strip().lower()
    # Legacy single-pass Normal upgrades to Secure.
    if raw == 'normal':
        return DEFAULT_RIP_MODE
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
    if raw == 'normal':
        return 'archival'
    if raw in RIP_MODE_IDS:
        return raw
    if burst_mode:
        return 'burst'
    return 'archival'


def derive_extract_flags(rip_mode: str | None) -> tuple[str, bool, bool]:
    """Return ``(rip_mode, burst_mode, test_and_copy)`` for a normalized mode."""
    mode = normalize_rip_mode(rip_mode)
    # Recovery is single-pass paranoia: not burst, and not dual-pass Test & Copy.
    return mode, mode == 'burst', mode == 'archival'


# Embed sizes. Lossy caps at 800 px; lossless allows up to 1200.
DEFAULT_ARTWORK_MAX_SIZE = 600
ARTWORK_SIZES = (
    (300, N_('300 px')),
    (500, N_('500 px')),
    (600, N_('600 px')),
    (800, N_('800 px')),
)
ARTWORK_SIZES_LOSSLESS = (
    (300, N_('300 px')),
    (500, N_('500 px')),
    (600, N_('600 px')),
    (800, N_('800 px')),
    (1000, N_('1000 px')),
    (1200, N_('1200 px')),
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
