# SPDX-License-Identifier: GPL-3.0-or-later
"""Application settings (GSettings with in-memory fallback)."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, fields, replace
from pathlib import Path

from gi.repository import Gio, GLib

from ready2rip.paths import (
    DEFAULT_ALBUM_FOLDER_TEMPLATE,
    DEFAULT_FILENAME_TEMPLATE,
    migrate_album_folder_template,
    migrate_filename_template,
)
from ready2rip.rip.encode_dest import normalize_encode_format
from ready2rip.settings_defs import (
    AAC_QUALITIES,
    AAC_QUALITY_IDS,
    ALSO_ENCODER_IDS,
    ALSO_ENCODERS,
    ALSO_FOLDER_LAYOUT_IDS,
    ALSO_FOLDER_LAYOUTS,
    ARTWORK_SIZE_IDS,
    ARTWORK_SIZE_LOSSLESS_IDS,
    ARTWORK_SIZES,
    ARTWORK_SIZES_LOSSLESS,
    DEFAULT_AAC_QUALITY,
    DEFAULT_ARTWORK_MAX_SIZE,
    DEFAULT_EXISTING_FILES_POLICY,
    DEFAULT_FLAC_COMPRESSION,
    DEFAULT_LYRICS_SAVE_MODE,
    DEFAULT_MP3_QUALITY,
    DEFAULT_OPUS_BITRATE,
    DEFAULT_RIP_MODE,
    DEFAULT_TAG_DETAIL,
    DEFAULT_VORBIS_QUALITY,
    DEFAULT_WAVPACK_LEVEL,
    ENCODER_IDS,
    ENCODERS,
    EXISTING_FILE_POLICIES,
    EXISTING_FILE_POLICY_IDS,
    FLAC_LEVELS,
    LYRICS_SAVE_MODE_IDS,
    LYRICS_SAVE_MODES,
    MP3_QUALITIES,
    MP3_QUALITY_IDS,
    OPUS_BITRATES,
    RIP_MODE_IDS,
    RIP_MODES,
    TAG_DETAILS,
    VORBIS_QUALITIES,
    VORBIS_QUALITY_IDS,
    WAVPACK_LEVEL_IDS,
    WAVPACK_LEVELS,
    aac_quality_from_bitrate,
    derive_extract_flags,
    ffmpeg_args_for_mp3_quality,
    ffmpeg_args_for_vorbis_quality,
    lyrics_mode_writes_sidecar,
    lyrics_mode_writes_tags,
    migrate_rip_mode_from_legacy,
    mp3_quality_from_bitrate,
    normalize_aac_quality,
    normalize_also_encode_folder,
    normalize_also_encode_format,
    normalize_artwork_max_size,
    normalize_artwork_max_size_lossless,
    normalize_existing_files_policy,
    normalize_flac_compression,
    normalize_lyrics_save_mode,
    normalize_mp3_quality,
    normalize_opus_bitrate,
    normalize_rip_mode,
    normalize_tag_detail,
    normalize_vorbis_quality,
    normalize_wavpack_level,
    opus_bitrate_label,
    quality_row_title,
    rip_log_aac_quality,
    rip_log_mp3_quality,
    rip_log_vorbis_quality,
    rip_log_wavpack_level,
    with_default_marker,
)
from ready2rip.tags.artists import (
    DEFAULT_ARTIST_STYLE,
    normalize_artist_style,
)
from ready2rip.util import subprocess_env_for

# Re-export defs for callers that import from ready2rip.settings.
__all__ = [
    'AAC_QUALITIES',
    'AAC_QUALITY_IDS',
    'ALSO_ENCODERS',
    'ALSO_ENCODER_IDS',
    'ALSO_FOLDER_LAYOUTS',
    'ALSO_FOLDER_LAYOUT_IDS',
    'ARTWORK_SIZES',
    'ARTWORK_SIZES_LOSSLESS',
    'ARTWORK_SIZE_IDS',
    'ARTWORK_SIZE_LOSSLESS_IDS',
    'DEFAULT_AAC_QUALITY',
    'DEFAULT_ARTWORK_MAX_SIZE',
    'DEFAULT_EXISTING_FILES_POLICY',
    'DEFAULT_FLAC_COMPRESSION',
    'DEFAULT_LYRICS_SAVE_MODE',
    'DEFAULT_MP3_QUALITY',
    'DEFAULT_OPUS_BITRATE',
    'DEFAULT_RIP_MODE',
    'DEFAULT_TAG_DETAIL',
    'DEFAULT_VORBIS_QUALITY',
    'DEFAULT_WAVPACK_LEVEL',
    'ENCODERS',
    'ENCODER_IDS',
    'EXISTING_FILE_POLICIES',
    'EXISTING_FILE_POLICY_IDS',
    'FLAC_LEVELS',
    'LYRICS_SAVE_MODES',
    'LYRICS_SAVE_MODE_IDS',
    'MP3_QUALITIES',
    'MP3_QUALITY_IDS',
    'OPUS_BITRATES',
    'RIP_MODES',
    'RIP_MODE_IDS',
    'SCHEMA_ID',
    'TAG_DETAILS',
    'VORBIS_QUALITIES',
    'VORBIS_QUALITY_IDS',
    'WAVPACK_LEVELS',
    'WAVPACK_LEVEL_IDS',
    'AppSettings',
    'SettingsStore',
    'aac_quality_from_bitrate',
    'also_encode_directory_subtitle',
    'default_music_directory',
    'default_output_directory',
    'derive_extract_flags',
    'display_output_directory',
    'ffmpeg_args_for_mp3_quality',
    'ffmpeg_args_for_vorbis_quality',
    'lyrics_mode_writes_sidecar',
    'lyrics_mode_writes_tags',
    'migrate_rip_mode_from_legacy',
    'mp3_quality_from_bitrate',
    'normalize_aac_quality',
    'normalize_also_encode_folder',
    'normalize_also_encode_format',
    'normalize_artwork_max_size',
    'normalize_artwork_max_size_lossless',
    'normalize_encode_format',
    'normalize_existing_files_policy',
    'normalize_flac_compression',
    'normalize_lyrics_save_mode',
    'normalize_mp3_quality',
    'normalize_opus_bitrate',
    'normalize_rip_mode',
    'normalize_tag_detail',
    'normalize_vorbis_quality',
    'normalize_wavpack_level',
    'opus_bitrate_label',
    'quality_row_title',
    'repair_doubled_output_directory',
    'rip_log_aac_quality',
    'rip_log_mp3_quality',
    'rip_log_vorbis_quality',
    'rip_log_wavpack_level',
    'with_default_marker',
]

log = logging.getLogger(__name__)

SCHEMA_ID = 'io.github.gnostiko.ready2rip'
_SCHEMA_XML = 'io.github.gnostiko.ready2rip.gschema.xml'

# attr → (gschema-key, kind) — single map for SettingsStore.update().
SETTINGS_KEY_MAP: dict[str, tuple[str, str]] = {
    'device': ('device', 'string'),
    'output_directory': ('output-directory', 'string'),
    'encode_format': ('encode-format', 'string'),
    'flac_compression': ('flac-compression', 'int'),
    'wavpack_compression': ('wavpack-compression', 'string'),
    'mp3_quality': ('mp3-quality', 'string'),
    'aac_quality': ('aac-quality', 'string'),
    'aac_bitrate': ('aac-bitrate', 'int'),
    'opus_bitrate': ('opus-bitrate', 'int'),
    'vorbis_quality': ('vorbis-quality', 'string'),
    'also_encode': ('also-encode', 'bool'),
    'also_encode_format': ('also-encode-format', 'string'),
    'also_encode_folder': ('also-encode-folder', 'string'),
    'also_encode_directory': ('also-encode-directory', 'string'),
    'apply_replaygain': ('apply-replaygain', 'bool'),
    'add_ripper_tag': ('add-ripper-tag', 'bool'),
    'write_sort_names': ('write-sort-names', 'bool'),
    'tag_detail': ('tag-detail', 'string'),
    'fetch_lyrics': ('fetch-lyrics', 'bool'),
    'embed_lyrics': ('embed-lyrics', 'bool'),
    'lyrics_save_mode': ('lyrics-save-mode', 'string'),
    'embed_artwork': ('embed-artwork', 'bool'),
    'embed_artwork_lossless': ('embed-artwork-lossless', 'bool'),
    'fetch_artwork': ('fetch-artwork', 'bool'),
    'artwork_source_itunes': ('artwork-source-itunes', 'bool'),
    'artwork_source_caa': ('artwork-source-caa', 'bool'),
    'artwork_max_size': ('artwork-max-size', 'int'),
    'artwork_max_size_lossless': ('artwork-max-size-lossless', 'int'),
    'use_musicbrainz': ('use-musicbrainz', 'bool'),
    'auto_lookup_metadata': ('auto-lookup-metadata', 'bool'),
    'filename_template': ('filename-template', 'string'),
    'album_folder_template': ('album-folder-template', 'string'),
    'artist_style': ('artist-style', 'string'),
    'm4a_feat_artists': ('m4a-feat-artists', 'bool'),
    'verify_accuraterip': ('verify-accuraterip', 'bool'),
    'drive_sample_offset': ('drive-sample-offset', 'int'),
    'drive_offset_configured': ('drive-offset-configured', 'bool'),
    'drive_offset_device': ('drive-offset-device', 'string'),
    'drive_overread_lead_in': ('drive-overread-lead-in', 'bool'),
    'drive_overread_lead_out': ('drive-overread-lead-out', 'bool'),
    'drive_overread_probed': ('drive-overread-probed', 'bool'),
    'drive_overread_device': ('drive-overread-device', 'string'),
    'rip_mode': ('rip-mode', 'string'),
    'burst_mode': ('burst-mode', 'bool'),
    'burst_fallback': ('burst-fallback', 'bool'),
    'write_rip_log': ('write-rip-log', 'bool'),
    'write_cue_file': ('write-cue-file', 'bool'),
    'test_and_copy': ('test-and-copy', 'bool'),
    'rip_htoa': ('rip-htoa', 'bool'),
    'rip_data_tracks': ('rip-data-tracks', 'bool'),
    'copy_image': ('copy-image', 'bool'),
    'existing_files': ('existing-files', 'string'),
    'auto_rip': ('auto-rip', 'bool'),
    'auto_eject': ('auto-eject', 'bool'),
}


def _get_bool(settings: Gio.Settings, key: str, default: bool) -> bool:
    """Read a boolean key; fall back if the installed schema is older."""
    try:
        return settings.get_boolean(key)
    except Exception:
        return default


def _get_string(settings: Gio.Settings, key: str, default: str) -> str:
    try:
        return settings.get_string(key) or default
    except Exception:
        return default


def _get_int(settings: Gio.Settings, key: str, default: int) -> int:
    try:
        return int(settings.get_int(key))
    except Exception:
        return default


_WINDOW_GEOMETRY_KEYS = frozenset({'window-width', 'window-height', 'window-maximized'})


def _settings_has_non_window_user_value(settings: Gio.Settings) -> bool:
    """True when any preference other than window geometry has a user value."""
    for key, _kind in SETTINGS_KEY_MAP.values():
        if key in _WINDOW_GEOMETRY_KEYS:
            continue
        try:
            if settings.get_user_value(key) is not None:
                return True
        except Exception:
            continue
    # Legacy Detailed Credits may be set without appearing in the active map path.
    try:
        if settings.get_user_value('rich-credits') is not None:
            return True
    except Exception:
        pass
    return False


def _load_tag_detail(settings: Gio.Settings) -> str:
    """Read tag-detail; migrate once from rich-credits / install age when unset."""
    try:
        user = settings.get_user_value('tag-detail')
        if user is not None:
            return normalize_tag_detail(user.get_string())
    except Exception:
        pass
    value = DEFAULT_TAG_DETAIL
    try:
        rich_user = settings.get_user_value('rich-credits')
        if rich_user is not None and rich_user.get_boolean() is False:
            value = 'standard'
        elif _settings_has_non_window_user_value(settings):
            # Existing install: keep today's Complete + Sort Names output.
            value = 'complete'
        else:
            value = DEFAULT_TAG_DETAIL
    except Exception:
        value = DEFAULT_TAG_DETAIL
    try:
        settings.set_string('tag-detail', value)
    except Exception:
        pass
    return value


def _load_artwork_max_size_lossless(settings: Gio.Settings) -> int:
    """Lossless embed size; seed once from legacy shared size, then stay independent."""
    try:
        user = settings.get_user_value('artwork-max-size-lossless')
        if user is not None:
            return normalize_artwork_max_size_lossless(int(user.get_int32()))
    except Exception:
        pass
    # First run after the split: pin a copy of the old shared size so later
    # lossy changes do not drag lossless along.
    seeded = normalize_artwork_max_size_lossless(
        _get_int(settings, 'artwork-max-size', DEFAULT_ARTWORK_MAX_SIZE)
    )
    try:
        settings.set_int('artwork-max-size-lossless', int(seeded))
    except Exception:
        pass
    return seeded


def _load_mp3_quality(settings: Gio.Settings) -> str:
    """Read mp3-quality; migrate legacy mp3-bitrate only when explicitly set."""
    try:
        user_q = settings.get_user_value('mp3-quality')
        if user_q is not None:
            return normalize_mp3_quality(user_q.get_string())
    except Exception:
        pass
    try:
        user_br = settings.get_user_value('mp3-bitrate')
        if user_br is not None:
            return mp3_quality_from_bitrate(int(user_br.get_int32()))
    except Exception:
        pass
    # Nothing stored: the schema default (V0). The legacy bitrate key's own
    # default is 320, so reading it here would turn a fresh install into CBR.
    return DEFAULT_MP3_QUALITY


def _load_aac_quality(settings: Gio.Settings) -> str:
    """Read aac-quality; migrate legacy aac-bitrate when needed."""
    try:
        user_q = settings.get_user_value('aac-quality')
        if user_q is not None:
            return normalize_aac_quality(user_q.get_string())
    except Exception:
        pass
    try:
        user_br = settings.get_user_value('aac-bitrate')
        if user_br is not None:
            return aac_quality_from_bitrate(int(user_br.get_int32()))
    except Exception:
        pass
    try:
        return aac_quality_from_bitrate(settings.get_int('aac-bitrate'))
    except Exception:
        return DEFAULT_AAC_QUALITY


def default_music_directory() -> Path:
    """XDG Music folder, or ``~/Music`` if unset."""
    music = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_MUSIC)
    if music:
        return Path(music)
    return Path.home() / 'Music'


def default_output_directory() -> str:
    """Default rip output path as a string (for settings / UI).

    Always the user's Music directory (XDG ``DIRECTORY_MUSIC`` / ``~/Music``).
    """
    return str(default_music_directory())


# Flatpak document-portal mounts (FileChooser grants outside static permissions).
_DOC_PORTAL_RE = re.compile(r'^/run/(?:user/\d+|flatpak)/doc/[^/]+/')


def repair_doubled_output_directory(raw: str, *, home: str | None = None, exists=None) -> str:
    """Undo the 0.5.7 "path + default path" corruption of ``output-directory``.

    Older builds re-inserted the Music folder into the entry whenever it went
    momentarily empty (including inside ``set_text``), so a chosen folder was
    saved as e.g. ``/home/u/Music/Rips/home/u/Music``. When the stored path does
    not exist and the home directory appears a second time, keep the part before
    the repeat. Real paths that exist on disk are never touched.
    """
    value = (raw or '').strip()
    if not value:
        return value
    home = (home if home is not None else str(Path.home())).rstrip('/')
    exists = exists if exists is not None else os.path.exists
    if not home or exists(value):
        return value
    idx = value.find(home, 1)
    if idx <= 0:
        return value
    head = value[:idx].rstrip('/')
    if not head.startswith('/'):
        return value
    return head


def _document_portal_host_path(path: str) -> str | None:
    """Host path for a ``/run/user/<uid>/doc/…`` file, if the portal exposes it."""
    try:
        info = Gio.File.new_for_path(path).query_info(
            'xattr::document-portal.host-path', Gio.FileQueryInfoFlags.NONE, None
        )
    except GLib.Error:
        return None
    value = info.get_attribute_string('xattr::document-portal.host-path')
    return value or None


def display_output_directory(path: str, *, home: str | None = None, host_path=None) -> str:
    """Human-readable folder for UI subtitles (``~`` for home, portal paths resolved).

    *host_path* is a callable used for document-portal paths (injectable for tests).
    """
    value = (path or '').strip()
    if not value:
        return value
    if _DOC_PORTAL_RE.match(value):
        resolver = host_path if host_path is not None else _document_portal_host_path
        resolved = resolver(value)
        value = resolved if resolved else Path(value).name or value
    home = (home if home is not None else str(Path.home())).rstrip('/')
    if home and (value == home or value.startswith(home + '/')):
        value = '~' + value[len(home) :]
    return value


def also_encode_directory_subtitle(
    raw: str, output_path: str, *, home: str | None = None, host_path=None
) -> tuple[str, bool]:
    """Subtitle for the Additional Format folder row and whether a folder is pinned.

    Empty *raw* follows the primary output folder (``resolved_also_encode_directory``).
    The subtitle names that role and the path, with no parentheses.
    """
    value = (raw or '').strip()
    if value:
        return display_output_directory(value, home=home, host_path=host_path), True
    shown = display_output_directory(output_path, home=home, host_path=host_path)
    if shown:
        return f'Same as the output folder · {shown}', False
    return 'Same as the output folder', False


@dataclass
class AppSettings:
    """Snapshot of user preferences used by the UI and rip pipeline."""

    device: str = '/dev/sr0'
    output_directory: str = ''  # empty → default_output_directory() (Music)
    encode_format: str = 'flac'
    flac_compression: int = DEFAULT_FLAC_COMPRESSION
    wavpack_compression: str = DEFAULT_WAVPACK_LEVEL
    mp3_quality: str = DEFAULT_MP3_QUALITY
    aac_quality: str = DEFAULT_AAC_QUALITY
    # Legacy mirror of CBR aac_quality; prefer aac_quality.
    aac_bitrate: int = 256
    opus_bitrate: int = DEFAULT_OPUS_BITRATE
    vorbis_quality: str = DEFAULT_VORBIS_QUALITY
    also_encode: bool = False
    also_encode_format: str = 'mp3'
    also_encode_folder: str = 'format_subdir'
    also_encode_directory: str = ''
    apply_replaygain: bool = True
    add_ripper_tag: bool = True
    write_sort_names: bool = True
    tag_detail: str = DEFAULT_TAG_DETAIL
    fetch_lyrics: bool = False
    embed_lyrics: bool = True
    lyrics_save_mode: str = DEFAULT_LYRICS_SAVE_MODE
    embed_artwork: bool = True
    embed_artwork_lossless: bool = False
    fetch_artwork: bool = True
    artwork_source_itunes: bool = True
    artwork_source_caa: bool = True
    artwork_max_size: int = DEFAULT_ARTWORK_MAX_SIZE
    artwork_max_size_lossless: int = DEFAULT_ARTWORK_MAX_SIZE
    use_musicbrainz: bool = True
    auto_lookup_metadata: bool = True
    filename_template: str = DEFAULT_FILENAME_TEMPLATE
    album_folder_template: str = DEFAULT_ALBUM_FOLDER_TEMPLATE
    artist_style: str = DEFAULT_ARTIST_STYLE
    m4a_feat_artists: bool = False
    verify_accuraterip: bool = True
    drive_sample_offset: int = 0
    drive_offset_configured: bool = False
    drive_offset_device: str = ''
    # Cached MMC overread probe (filled at offset calibration / rip).
    drive_overread_lead_in: bool = False
    drive_overread_lead_out: bool = False
    drive_overread_probed: bool = False
    drive_overread_device: str = ''
    # archival | normal | burst — derived flags below stay for engine/compat.
    rip_mode: str = DEFAULT_RIP_MODE
    # Full-disc -Z extract (no secure paranoia / test & copy). Legacy/derived.
    burst_mode: bool = False
    burst_fallback: bool = False
    write_rip_log: bool = True
    # Multi-file .cue sheet for secure/accurate rips.
    write_cue_file: bool = True
    # Dual-pass CRC. Legacy/derived from rip_mode=archival.
    test_and_copy: bool = True
    rip_htoa: bool = True
    # Raw 2352-byte .bin for mixed-mode / CD-Extra data tracks.
    rip_data_tracks: bool = True
    # Continuous disc image instead of per-track files (CUE is separate).
    copy_image: bool = False
    # overwrite | ask | skip | version — what to do when outputs already exist.
    existing_files: str = DEFAULT_EXISTING_FILES_POLICY
    auto_rip: bool = False
    auto_eject: bool = False

    def wants_embed_artwork(self) -> bool:
        """True when lossy and/or lossless file embeds are enabled."""
        return bool(self.embed_artwork or self.embed_artwork_lossless)

    def resolved_output_directory(self) -> Path:
        """Output folder for rips; empty setting means the Music directory."""
        raw = self.output_directory.strip()
        if raw:
            return Path(raw).expanduser()
        return default_music_directory()

    def resolved_also_encode_directory(self) -> Path:
        """Also-encode custom root; empty falls back to the primary output."""
        raw = (self.also_encode_directory or '').strip()
        if raw:
            return Path(raw).expanduser()
        return self.resolved_output_directory()


def _checkout_schema_xml() -> Path | None:
    """``data/*.gschema.xml`` when running from a source checkout."""
    # src/ready2rip/settings.py → repo root is parents[2]
    data = Path(__file__).resolve().parents[2] / 'data' / _SCHEMA_XML
    return data if data.is_file() else None


def _schema_cache_dirs() -> list[Path]:
    """Writable places to put a compiled checkout schema."""
    dirs = [Path(GLib.get_user_cache_dir()) / 'ready2rip' / 'gschemas']
    repo_cache = Path(__file__).resolve().parents[2] / '.cache' / 'gschemas'
    if repo_cache not in dirs:
        dirs.append(repo_cache)
    return dirs


def _compile_checkout_schemas() -> Path | None:
    """Compile the checkout schema (no Meson required)."""
    xml = _checkout_schema_xml()
    if xml is None:
        return None
    compiler = shutil.which('glib-compile-schemas')
    if compiler is None:
        return None
    last_exc: Exception | None = None
    for cache in _schema_cache_dirs():
        compiled = cache / 'gschemas.compiled'
        dest_xml = cache / _SCHEMA_XML
        try:
            stale = (
                not compiled.is_file()
                or not dest_xml.is_file()
                or dest_xml.stat().st_mtime < xml.stat().st_mtime
                or compiled.stat().st_mtime < xml.stat().st_mtime
            )
            if stale:
                cache.mkdir(parents=True, exist_ok=True)
                dest_xml.write_bytes(xml.read_bytes())
                schema_cmd = [compiler, str(cache)]
                subprocess.run(
                    schema_cmd,
                    check=True,
                    capture_output=True,
                    text=True,
                    env=subprocess_env_for(schema_cmd),
                )
            if compiled.is_file():
                return cache
        except (OSError, subprocess.CalledProcessError) as exc:
            last_exc = exc
            continue
    if last_exc is not None:
        log.debug('Could not compile checkout GSettings schema: %s', last_exc)
    return None


def _schema_source() -> Gio.SettingsSchemaSource | None:
    """Prefer a checkout-compiled schema, then the process default source."""
    default = Gio.SettingsSchemaSource.get_default()
    cache = _compile_checkout_schemas()
    if cache is not None:
        try:
            return Gio.SettingsSchemaSource.new_from_directory(str(cache), default, True)
        except GLib.Error as exc:
            log.debug('Could not load checkout schema source: %s', exc)
    return default


def _normalize_string_setting(
    attr: str, value: str, current: AppSettings
) -> tuple[str, AppSettings]:
    """Normalize a string preference and mirror related fields on *current*."""
    if attr == 'mp3_quality':
        value = normalize_mp3_quality(value)
        current = replace(current, mp3_quality=value)
    elif attr == 'wavpack_compression':
        value = normalize_wavpack_level(value)
        current = replace(current, wavpack_compression=value)
    elif attr == 'aac_quality':
        value = normalize_aac_quality(value)
        current = replace(current, aac_quality=value)
        if value.startswith('cbr') and value[3:].isdigit():
            current = replace(current, aac_bitrate=int(value[3:]))
    elif attr == 'vorbis_quality':
        value = normalize_vorbis_quality(value)
        current = replace(current, vorbis_quality=value)
    elif attr == 'artist_style':
        value = normalize_artist_style(value)
        current = replace(current, artist_style=value)
    elif attr == 'encode_format':
        value = normalize_encode_format(value)
        current = replace(current, encode_format=value)
    elif attr == 'also_encode_format':
        value = normalize_also_encode_format(value)
        current = replace(current, also_encode_format=value)
    elif attr == 'also_encode_folder':
        value = normalize_also_encode_folder(value)
        current = replace(current, also_encode_folder=value)
    elif attr == 'lyrics_save_mode':
        value = normalize_lyrics_save_mode(value)
        current = replace(current, lyrics_save_mode=value)
    elif attr == 'tag_detail':
        value = normalize_tag_detail(value)
        current = replace(current, tag_detail=value)
    elif attr == 'existing_files':
        value = normalize_existing_files_policy(value)
        current = replace(current, existing_files=value)
    elif attr == 'rip_mode':
        value = normalize_rip_mode(value)
        current = replace(current, rip_mode=value)
    return value, current


class SettingsStore:
    """Read/write GSettings when the schema is available; else memory defaults."""

    def __init__(self) -> None:
        self._settings = self._open_settings()
        self._memory = AppSettings()
        self._window_state: tuple[int, int, bool] = (1000, 700, False)
        self._release_details_expanded = False
        # Cached snapshot; invalidated by update() (and rebuilt after migrations).
        self._snapshot: AppSettings | None = None

    @staticmethod
    def _open_settings() -> Gio.Settings | None:
        source = _schema_source()
        if source is None:
            return None
        schema = source.lookup(SCHEMA_ID, True)
        if schema is None:
            return None
        return Gio.Settings.new_full(schema, None, None)

    def _cache_snapshot(self, snap: AppSettings) -> AppSettings:
        """Store an immutable-ish copy and return a caller-owned copy."""
        self._snapshot = replace(snap)
        return replace(self._snapshot)

    def get(self) -> AppSettings:
        if self._snapshot is not None:
            return replace(self._snapshot)

        s = self._settings
        if s is None:
            snap = replace(self._memory)
        else:
            snap = AppSettings(
                device=s.get_string('device') or '/dev/sr0',
                output_directory=s.get_string('output-directory') or '',
                encode_format=normalize_encode_format(_get_string(s, 'encode-format', 'flac')),
                flac_compression=normalize_flac_compression(s.get_int('flac-compression')),
                wavpack_compression=normalize_wavpack_level(
                    _get_string(s, 'wavpack-compression', DEFAULT_WAVPACK_LEVEL)
                ),
                mp3_quality=_load_mp3_quality(s),
                aac_quality=(aq := _load_aac_quality(s)),
                aac_bitrate=(
                    int(aq[3:])
                    if aq.startswith('cbr') and aq[3:].isdigit()
                    else _get_int(s, 'aac-bitrate', 256)
                ),
                opus_bitrate=normalize_opus_bitrate(s.get_int('opus-bitrate')),
                vorbis_quality=normalize_vorbis_quality(
                    _get_string(s, 'vorbis-quality', DEFAULT_VORBIS_QUALITY)
                ),
                also_encode=_get_bool(s, 'also-encode', False),
                also_encode_format=normalize_also_encode_format(
                    _get_string(s, 'also-encode-format', 'mp3')
                ),
                also_encode_folder=normalize_also_encode_folder(
                    _get_string(s, 'also-encode-folder', 'format_subdir')
                ),
                also_encode_directory=_get_string(s, 'also-encode-directory', ''),
                apply_replaygain=s.get_boolean('apply-replaygain'),
                add_ripper_tag=_get_bool(s, 'add-ripper-tag', True),
                write_sort_names=_get_bool(s, 'write-sort-names', True),
                tag_detail=_load_tag_detail(s),
                fetch_lyrics=_get_bool(s, 'fetch-lyrics', False),
                embed_lyrics=_get_bool(s, 'embed-lyrics', True),
                lyrics_save_mode=normalize_lyrics_save_mode(
                    _get_string(s, 'lyrics-save-mode', DEFAULT_LYRICS_SAVE_MODE)
                ),
                embed_artwork=s.get_boolean('embed-artwork'),
                embed_artwork_lossless=_get_bool(s, 'embed-artwork-lossless', False),
                fetch_artwork=s.get_boolean('fetch-artwork'),
                artwork_source_itunes=_get_bool(s, 'artwork-source-itunes', True),
                artwork_source_caa=_get_bool(s, 'artwork-source-caa', True),
                artwork_max_size=normalize_artwork_max_size(
                    _get_int(s, 'artwork-max-size', DEFAULT_ARTWORK_MAX_SIZE)
                ),
                artwork_max_size_lossless=_load_artwork_max_size_lossless(s),
                use_musicbrainz=s.get_boolean('use-musicbrainz'),
                auto_lookup_metadata=s.get_boolean('auto-lookup-metadata'),
                filename_template=migrate_filename_template(s.get_string('filename-template')),
                album_folder_template=migrate_album_folder_template(
                    s.get_string('album-folder-template')
                ),
                artist_style=normalize_artist_style(
                    _get_string(s, 'artist-style', DEFAULT_ARTIST_STYLE)
                ),
                m4a_feat_artists=_get_bool(s, 'm4a-feat-artists', False),
                verify_accuraterip=s.get_boolean('verify-accuraterip'),
                drive_sample_offset=s.get_int('drive-sample-offset'),
                drive_offset_configured=s.get_boolean('drive-offset-configured'),
                drive_offset_device=s.get_string('drive-offset-device'),
                drive_overread_lead_in=_get_bool(s, 'drive-overread-lead-in', False),
                drive_overread_lead_out=_get_bool(s, 'drive-overread-lead-out', False),
                drive_overread_probed=_get_bool(s, 'drive-overread-probed', False),
                drive_overread_device=_get_string(s, 'drive-overread-device', ''),
                rip_mode=migrate_rip_mode_from_legacy(
                    burst_mode=_get_bool(s, 'burst-mode', False),
                    test_and_copy=_get_bool(s, 'test-and-copy', True),
                    stored=_get_string(s, 'rip-mode', ''),
                ),
                burst_mode=_get_bool(s, 'burst-mode', False),
                burst_fallback=s.get_boolean('burst-fallback'),
                write_rip_log=s.get_boolean('write-rip-log'),
                write_cue_file=_get_bool(s, 'write-cue-file', True),
                test_and_copy=_get_bool(s, 'test-and-copy', True),
                rip_htoa=_get_bool(s, 'rip-htoa', True),
                rip_data_tracks=_get_bool(s, 'rip-data-tracks', True),
                copy_image=_get_bool(s, 'copy-image', False),
                existing_files=normalize_existing_files_policy(
                    _get_string(s, 'existing-files', DEFAULT_EXISTING_FILES_POLICY)
                ),
                auto_rip=_get_bool(s, 'auto-rip', False),
                auto_eject=_get_bool(s, 'auto-eject', False),
            )

        if s is not None:
            raw_out = snap.output_directory
            fixed_out = repair_doubled_output_directory(raw_out)
            if fixed_out != raw_out.strip():
                if fixed_out == default_output_directory():
                    fixed_out = ''  # empty → follow the Music folder
                log.warning('Repaired doubled output-directory %r → %r', raw_out, fixed_out)
                try:
                    s.set_string('output-directory', fixed_out)
                except Exception:
                    pass
                snap.output_directory = fixed_out
            # Same corruption hit the Additional Format custom folder entry.
            raw_also = snap.also_encode_directory
            fixed_also = repair_doubled_output_directory(raw_also)
            if fixed_also != raw_also.strip():
                log.warning('Repaired doubled also-encode-directory %r → %r', raw_also, fixed_also)
                try:
                    s.set_string('also-encode-directory', fixed_also)
                except Exception:
                    pass
                snap.also_encode_directory = fixed_also

        # Empty output_directory means Music via resolved_output_directory().

        # Keep derived extract flags aligned with rip_mode.
        snap.rip_mode, snap.burst_mode, snap.test_and_copy = derive_extract_flags(snap.rip_mode)

        # Persist migrated naming defaults / primary format when legacy.
        if s is not None:
            try:
                stored_mode = (s.get_string('rip-mode') or '').strip().lower()
            except Exception:
                stored_mode = ''
            if snap.rip_mode != stored_mode:
                try:
                    s.set_string('rip-mode', snap.rip_mode)
                except Exception:
                    pass
            # Mirror derived legacy keys so older readers stay consistent.
            try:
                if s.get_boolean('burst-mode') != snap.burst_mode:
                    s.set_boolean('burst-mode', snap.burst_mode)
                if s.get_boolean('test-and-copy') != snap.test_and_copy:
                    s.set_boolean('test-and-copy', snap.test_and_copy)
            except Exception:
                pass
            stored_folder = (s.get_string('album-folder-template') or '').strip()
            if snap.album_folder_template != stored_folder:
                s.set_string('album-folder-template', snap.album_folder_template)
            stored_name = (s.get_string('filename-template') or '').strip()
            if snap.filename_template != stored_name:
                s.set_string('filename-template', snap.filename_template)
            try:
                stored_fmt = (s.get_string('encode-format') or '').strip().lower()
            except Exception:
                stored_fmt = ''
            if snap.encode_format != stored_fmt:
                try:
                    s.set_string('encode-format', snap.encode_format)
                except Exception:
                    pass
            try:
                stored_also = (s.get_string('also-encode-format') or '').strip().lower()
            except Exception:
                stored_also = ''
            if stored_also == 'qaac' or snap.also_encode_format != stored_also:
                try:
                    s.set_string('also-encode-format', snap.also_encode_format)
                except Exception:
                    pass

        # Migrate removed / odd artwork presets (lossy still caps at 800).
        prior_lossy = int(snap.artwork_max_size)
        prior_lossless = int(snap.artwork_max_size_lossless)
        snap.artwork_max_size = normalize_artwork_max_size(snap.artwork_max_size)
        snap.artwork_max_size_lossless = normalize_artwork_max_size_lossless(
            snap.artwork_max_size_lossless
        )
        if s is not None and snap.artwork_max_size != prior_lossy:
            try:
                s.set_int('artwork-max-size', int(snap.artwork_max_size))
            except Exception:
                pass
        if s is not None and snap.artwork_max_size_lossless != prior_lossless:
            try:
                s.set_int(
                    'artwork-max-size-lossless',
                    int(snap.artwork_max_size_lossless),
                )
            except Exception:
                pass
        return self._cache_snapshot(snap)

    def output_directory_is_default(self) -> bool:
        """True when no custom folder is stored (rips go to the Music folder)."""
        stored = self.get().output_directory.strip()
        if self._settings is not None:
            try:
                stored = (self._settings.get_string('output-directory') or '').strip()
            except Exception:
                pass
        return not stored or stored == default_output_directory()

    def _has_key(self, key: str) -> bool:
        s = self._settings
        if s is None:
            return False
        try:
            return bool(s.props.settings_schema.has_key(key))
        except Exception:
            return False

    def load_window_state(self) -> tuple[int, int, bool]:
        """``(width, height, maximized)`` from GSettings (memory fallback)."""
        if not all(self._has_key(k) for k in ('window-width', 'window-height', 'window-maximized')):
            return self._window_state
        s = self._settings
        assert s is not None
        return (
            int(s.get_int('window-width')),
            int(s.get_int('window-height')),
            bool(s.get_boolean('window-maximized')),
        )

    def load_release_details_expanded(self) -> bool:
        """Whether Release Details was left open (UI state, not a preference)."""
        if not self._has_key('release-details-expanded'):
            return self._release_details_expanded
        s = self._settings
        assert s is not None
        return bool(s.get_boolean('release-details-expanded'))

    def save_release_details_expanded(self, expanded: bool) -> None:
        if not self._has_key('release-details-expanded'):
            self._release_details_expanded = bool(expanded)
            return
        s = self._settings
        assert s is not None
        s.set_boolean('release-details-expanded', bool(expanded))

    def save_window_state(self, width: int, height: int, maximized: bool) -> None:
        """Persist window geometry (GNOME pattern: save on close, restore on open)."""
        if not all(self._has_key(k) for k in ('window-width', 'window-height', 'window-maximized')):
            self._window_state = (int(width), int(height), bool(maximized))
            return
        s = self._settings
        assert s is not None
        s.delay()
        try:
            if width > 0 and height > 0:
                s.set_int('window-width', int(width))
                s.set_int('window-height', int(height))
            s.set_boolean('window-maximized', bool(maximized))
        finally:
            s.apply()

    def invalidate(self) -> None:
        """Drop the cached snapshot so the next ``get()`` re-reads GSettings."""
        self._snapshot = None

    def update(self, **kwargs) -> AppSettings:
        # Force a fresh read before applying changes (migrations / external edits).
        self._snapshot = None
        known = {f.name for f in fields(AppSettings)}
        clean = {k: v for k, v in kwargs.items() if k in known}
        # Legacy extract bools are mirrors of rip_mode — never accept them alone.
        legacy_burst = clean.pop('burst_mode', None)
        legacy_tac = clean.pop('test_and_copy', None)
        if 'rip_mode' not in clean:
            if legacy_burst is True:
                clean['rip_mode'] = 'burst'
            elif legacy_tac is False:
                clean['rip_mode'] = 'normal'
            elif legacy_tac is True:
                clean['rip_mode'] = 'archival'
        current = replace(self.get(), **clean)
        current = replace(
            current,
            flac_compression=normalize_flac_compression(current.flac_compression),
            opus_bitrate=normalize_opus_bitrate(current.opus_bitrate),
        )
        mode, burst, tac = derive_extract_flags(current.rip_mode)
        current = replace(current, rip_mode=mode, burst_mode=burst, test_and_copy=tac)
        # Always persist the triad together when any extract setting changes.
        if 'rip_mode' in clean or legacy_burst is not None or legacy_tac is not None:
            clean = {
                **clean,
                'rip_mode': mode,
                'burst_mode': burst,
                'test_and_copy': tac,
            }

        s = self._settings
        if s is None:
            self._memory = current
            return self._cache_snapshot(current)

        # Only write keys that were actually changed.
        attrs = clean.keys() if clean else SETTINGS_KEY_MAP.keys()
        for attr in attrs:
            if attr not in SETTINGS_KEY_MAP:
                continue
            gkey, kind = SETTINGS_KEY_MAP[attr]
            value = getattr(current, attr)
            if kind == 'string':
                value, current = _normalize_string_setting(attr, str(value), current)
                if attr == 'aac_quality' and value.startswith('cbr') and value[3:].isdigit():
                    try:
                        s.set_int('aac-bitrate', int(value[3:]))
                    except Exception:
                        pass
                s.set_string(gkey, str(value))
            elif kind == 'int':
                s.set_int(gkey, int(value))
            elif kind == 'bool':
                s.set_boolean(gkey, bool(value))
        return self._cache_snapshot(current)
