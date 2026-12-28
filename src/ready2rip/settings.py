# SPDX-License-Identifier: GPL-3.0-or-later
"""Application settings (GSettings with in-memory fallback)."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

from gi.repository import Gio, GLib

from ready2rip.i18n import _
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
    normalize_recovery_timeout_minutes,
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
    'sync_gsettings',
    'with_default_marker',
]

log = logging.getLogger(__name__)


def sync_gsettings() -> None:
    """Flush pending GSettings writes when a backend is available."""
    try:
        Gio.Settings.sync()
    except Exception:
        log.debug('Could not sync GSettings', exc_info=True)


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
    'drive_profiles': ('drive-profiles', 'string'),
    'drive_sample_offset': ('drive-sample-offset', 'int'),
    'drive_offset_configured': ('drive-offset-configured', 'bool'),
    'drive_offset_device': ('drive-offset-device', 'string'),
    'drive_overread_lead_in': ('drive-overread-lead-in', 'bool'),
    'drive_overread_lead_out': ('drive-overread-lead-out', 'bool'),
    'drive_overread_probed': ('drive-overread-probed', 'bool'),
    'drive_overread_device': ('drive-overread-device', 'string'),
    'rip_mode': ('rip-mode', 'string'),
    'burst_mode': ('burst-mode', 'bool'),
    'always_test_and_copy': ('always-test-and-copy', 'bool'),
    'stop_on_failed_track': ('stop-on-failed-track', 'bool'),
    'recovery_track_timeout_minutes': ('recovery-track-timeout-minutes', 'int'),
    'write_rip_log': ('write-rip-log', 'bool'),
    'write_cue_file': ('write-cue-file', 'bool'),
    'test_and_copy': ('test-and-copy', 'bool'),
    'rip_htoa': ('rip-htoa', 'bool'),
    'rip_data_tracks': ('rip-data-tracks', 'bool'),
    'copy_image': ('copy-image', 'bool'),
    'existing_files': ('existing-files', 'string'),
    'auto_rip': ('auto-rip', 'bool'),
    'auto_eject': ('auto-eject', 'bool'),
    'show_post_rip_summary': ('show-post-rip-summary', 'bool'),
}

# attr → normalizer applied after a raw GSettings read (special loaders skip this).
SETTINGS_NORMALIZERS: dict[str, Callable[[Any], Any]] = {
    'encode_format': normalize_encode_format,
    'flac_compression': normalize_flac_compression,
    'wavpack_compression': normalize_wavpack_level,
    'mp3_quality': normalize_mp3_quality,
    'aac_quality': normalize_aac_quality,
    'opus_bitrate': normalize_opus_bitrate,
    'vorbis_quality': normalize_vorbis_quality,
    'also_encode_format': normalize_also_encode_format,
    'also_encode_folder': normalize_also_encode_folder,
    'lyrics_save_mode': normalize_lyrics_save_mode,
    'tag_detail': normalize_tag_detail,
    'artwork_max_size': normalize_artwork_max_size,
    'filename_template': migrate_filename_template,
    'album_folder_template': migrate_album_folder_template,
    'artist_style': normalize_artist_style,
    'existing_files': normalize_existing_files_policy,
    'rip_mode': normalize_rip_mode,
    'recovery_track_timeout_minutes': normalize_recovery_timeout_minutes,
}

# Template migrators run on read / migrate persist; writes keep the caller value.
_STRING_WRITE_SKIP_NORMALIZERS = frozenset({'filename_template', 'album_folder_template'})


def _get_bool(settings: Gio.Settings, key: str, default: bool) -> bool:
    """Read a boolean key; fall back if the installed schema is older."""
    try:
        return settings.get_boolean(key)
    except Exception as exc:
        log.debug('Falling back for boolean key %s: %s', key, exc)
        return default


def _get_string(settings: Gio.Settings, key: str, default: str) -> str:
    try:
        return settings.get_string(key) or default
    except Exception as exc:
        log.debug('Falling back for string key %s: %s', key, exc)
        return default


def _get_int(settings: Gio.Settings, key: str, default: int) -> int:
    try:
        return int(settings.get_int(key))
    except Exception as exc:
        log.debug('Falling back for integer key %s: %s', key, exc)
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
        except Exception as exc:
            log.debug('Could not read user value for %s: %s', key, exc)
            continue
    # Legacy Detailed Credits may be set without appearing in the active map path.
    try:
        if settings.get_user_value('rich-credits') is not None:
            return True
    except Exception as exc:
        log.debug('Could not read user value for rich-credits: %s', exc)
    return False


def _load_tag_detail(settings: Gio.Settings) -> str:
    """Read tag-detail; migrate once from rich-credits / install age when unset."""
    try:
        user = settings.get_user_value('tag-detail')
        if user is not None:
            return normalize_tag_detail(user.get_string())
    except Exception as exc:
        log.debug('Could not read tag-detail user value: %s', exc)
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
    except Exception as exc:
        log.debug('Could not infer tag-detail from legacy settings: %s', exc)
        value = DEFAULT_TAG_DETAIL
    try:
        settings.set_string('tag-detail', value)
    except Exception as exc:
        log.debug('Could not persist tag-detail %r: %s', value, exc)
    return value


def _load_artwork_max_size_lossless(settings: Gio.Settings) -> int:
    """Lossless embed size; seed once from legacy shared size, then stay independent."""
    try:
        user = settings.get_user_value('artwork-max-size-lossless')
        if user is not None:
            return normalize_artwork_max_size_lossless(int(user.get_int32()))
    except Exception as exc:
        log.debug('Could not read artwork-max-size-lossless user value: %s', exc)
    # First run after the split: pin a copy of the old shared size so later
    # lossy changes do not drag lossless along.
    seeded = normalize_artwork_max_size_lossless(
        _get_int(settings, 'artwork-max-size', DEFAULT_ARTWORK_MAX_SIZE)
    )
    try:
        settings.set_int('artwork-max-size-lossless', int(seeded))
    except Exception as exc:
        log.debug('Could not persist artwork-max-size-lossless %s: %s', seeded, exc)
    return seeded


def _load_mp3_quality(settings: Gio.Settings) -> str:
    """Read mp3-quality; migrate legacy mp3-bitrate only when explicitly set."""
    try:
        user_q = settings.get_user_value('mp3-quality')
        if user_q is not None:
            return normalize_mp3_quality(user_q.get_string())
    except Exception as exc:
        log.debug('Could not read mp3-quality user value: %s', exc)
    try:
        user_br = settings.get_user_value('mp3-bitrate')
        if user_br is not None:
            return mp3_quality_from_bitrate(int(user_br.get_int32()))
    except Exception as exc:
        log.debug('Could not read mp3-bitrate user value: %s', exc)
    # Nothing stored: the schema default (V0). The legacy bitrate key's own
    # default is 320, so reading it here would turn a fresh install into CBR.
    return DEFAULT_MP3_QUALITY


def _load_aac_quality(settings: Gio.Settings) -> str:
    """Read aac-quality; migrate legacy aac-bitrate when needed."""
    try:
        user_q = settings.get_user_value('aac-quality')
        if user_q is not None:
            return normalize_aac_quality(user_q.get_string())
    except Exception as exc:
        log.debug('Could not read aac-quality user value: %s', exc)
    try:
        user_br = settings.get_user_value('aac-bitrate')
        if user_br is not None:
            return aac_quality_from_bitrate(int(user_br.get_int32()))
    except Exception as exc:
        log.debug('Could not read aac-bitrate user value: %s', exc)
    try:
        return aac_quality_from_bitrate(settings.get_int('aac-bitrate'))
    except Exception as exc:
        log.debug('Falling back for aac-bitrate: %s', exc)
        return DEFAULT_AAC_QUALITY


def _load_rip_mode(settings: Gio.Settings) -> str:
    """Read rip-mode; fall back to legacy burst/test-and-copy bools."""
    return migrate_rip_mode_from_legacy(
        burst_mode=_get_bool(settings, 'burst-mode', False),
        test_and_copy=_get_bool(settings, 'test-and-copy', True),
        stored=_get_string(settings, 'rip-mode', ''),
    )


# Keys that need a custom reader (legacy migration or multi-key logic).
_SPECIAL_LOADERS: dict[str, Callable[[Gio.Settings], Any]] = {
    'mp3_quality': _load_mp3_quality,
    'aac_quality': _load_aac_quality,
    'tag_detail': _load_tag_detail,
    'artwork_max_size_lossless': _load_artwork_max_size_lossless,
    'rip_mode': _load_rip_mode,
}


def _read_setting(settings: Gio.Settings, gkey: str, kind: str, default: Any) -> Any:
    """Read one GSettings key by kind with a safe fallback."""
    if kind == 'string':
        return _get_string(settings, gkey, str(default) if default is not None else '')
    if kind == 'int':
        return _get_int(settings, gkey, int(default) if default is not None else 0)
    if kind == 'bool':
        return _get_bool(settings, gkey, bool(default))
    raise ValueError(f'Unknown settings kind {kind!r} for {gkey}')


def _snapshot_from_gsettings(settings: Gio.Settings) -> AppSettings:
    """Build an AppSettings snapshot from SETTINGS_KEY_MAP + normalizers."""
    defaults = AppSettings()
    values: dict[str, Any] = {}
    for attr, (gkey, kind) in SETTINGS_KEY_MAP.items():
        loader = _SPECIAL_LOADERS.get(attr)
        if loader is not None:
            values[attr] = loader(settings)
            continue
        raw = _read_setting(settings, gkey, kind, getattr(defaults, attr))
        if attr == 'device' and not str(raw or '').strip():
            raw = '/dev/sr0'
        normalizer = SETTINGS_NORMALIZERS.get(attr)
        values[attr] = normalizer(raw) if normalizer is not None else raw
    aq = str(values.get('aac_quality') or '')
    if aq.startswith('cbr') and aq[3:].isdigit():
        values['aac_bitrate'] = int(aq[3:])
    return AppSettings(**values)


def _persist_setting(
    settings: Gio.Settings,
    key: str,
    value: str | int | bool,
    *,
    kind: str,
    debug: str,
) -> None:
    """Write one GSettings key, logging failures at debug level."""
    try:
        if kind == 'string':
            settings.set_string(key, str(value))
        elif kind == 'int':
            settings.set_int(key, int(value))
        elif kind == 'bool':
            settings.set_boolean(key, bool(value))
        else:
            raise ValueError(f'Unknown settings kind {kind!r} for {key}')
    except Exception as exc:
        log.debug('%s: %s', debug, exc)


def _persist_if_changed(
    settings: Gio.Settings,
    key: str,
    value: str | int | bool,
    *,
    kind: str,
    debug: str,
    current: str | int | bool | None = None,
    normalize_stored: Callable[[Any], Any] | None = None,
    read_fallback: str | int | bool | None = None,
    force: bool = False,
) -> None:
    """Persist *value* when the stored GSettings key differs."""
    try:
        if current is None:
            try:
                if kind == 'string':
                    current = settings.get_string(key)
                elif kind == 'int':
                    current = settings.get_int(key)
                elif kind == 'bool':
                    current = settings.get_boolean(key)
                else:
                    raise ValueError(f'Unknown settings kind {kind!r} for {key}')
            except Exception as exc:
                if read_fallback is None:
                    raise
                log.debug('Could not read %s for migration: %s', key, exc)
                current = read_fallback
        stored = normalize_stored(current) if normalize_stored is not None else current
        if not force and stored == value:
            return
    except Exception as exc:
        log.debug('%s: %s', debug, exc)
        return
    _persist_setting(settings, key, value, kind=kind, debug=debug)


def _migrate(settings: Gio.Settings | None, snap: AppSettings) -> AppSettings:
    """Repair legacy values, align derived flags, and persist migrations."""
    if settings is not None:
        raw_out = snap.output_directory
        fixed_out = repair_doubled_output_directory(raw_out)
        if fixed_out != raw_out.strip():
            if fixed_out == default_output_directory():
                fixed_out = ''  # empty → follow the Music folder
            log.warning('Repaired doubled output-directory %r → %r', raw_out, fixed_out)
            _persist_setting(
                settings,
                'output-directory',
                fixed_out,
                kind='string',
                debug='Could not persist repaired output-directory',
            )
            snap.output_directory = fixed_out
        raw_also = snap.also_encode_directory
        fixed_also = repair_doubled_output_directory(raw_also)
        if fixed_also != raw_also.strip():
            log.warning('Repaired doubled also-encode-directory %r → %r', raw_also, fixed_also)
            _persist_setting(
                settings,
                'also-encode-directory',
                fixed_also,
                kind='string',
                debug='Could not persist repaired also-encode-directory',
            )
            snap.also_encode_directory = fixed_also

    # Keep derived extract flags aligned with rip_mode.
    snap.rip_mode, snap.burst_mode, snap.test_and_copy = derive_extract_flags(snap.rip_mode)

    if settings is not None:
        _persist_if_changed(
            settings,
            'rip-mode',
            snap.rip_mode,
            kind='string',
            debug='Could not persist migrated rip-mode',
            normalize_stored=lambda raw: (raw or '').strip().lower(),
            read_fallback='',
        )
        _persist_if_changed(
            settings,
            'burst-mode',
            snap.burst_mode,
            kind='bool',
            debug='Could not persist derived extract flags',
        )
        _persist_if_changed(
            settings,
            'test-and-copy',
            snap.test_and_copy,
            kind='bool',
            debug='Could not persist derived extract flags',
        )
        _persist_if_changed(
            settings,
            'album-folder-template',
            snap.album_folder_template,
            kind='string',
            debug='Could not persist migrated naming templates',
            normalize_stored=lambda raw: (raw or '').strip(),
        )
        _persist_if_changed(
            settings,
            'filename-template',
            snap.filename_template,
            kind='string',
            debug='Could not persist migrated naming templates',
            normalize_stored=lambda raw: (raw or '').strip(),
        )
        _persist_if_changed(
            settings,
            'encode-format',
            snap.encode_format,
            kind='string',
            debug='Could not persist migrated encode-format',
            normalize_stored=lambda raw: (raw or '').strip().lower(),
            read_fallback='',
        )
        stored_also = ''
        try:
            stored_also = (settings.get_string('also-encode-format') or '').strip().lower()
        except Exception as exc:
            log.debug('Could not read also-encode-format for migration: %s', exc)
        _persist_if_changed(
            settings,
            'also-encode-format',
            snap.also_encode_format,
            kind='string',
            debug='Could not persist migrated also-encode-format',
            current=stored_also,
            force=stored_also == 'qaac',
        )

    # Migrate removed / odd artwork presets (lossy still caps at 800).
    prior_lossy = int(snap.artwork_max_size)
    prior_lossless = int(snap.artwork_max_size_lossless)
    snap.artwork_max_size = normalize_artwork_max_size(snap.artwork_max_size)
    snap.artwork_max_size_lossless = normalize_artwork_max_size_lossless(
        snap.artwork_max_size_lossless
    )
    if settings is not None:
        _persist_if_changed(
            settings,
            'artwork-max-size',
            int(snap.artwork_max_size),
            kind='int',
            debug='Could not persist artwork-max-size',
            current=prior_lossy,
        )
        _persist_if_changed(
            settings,
            'artwork-max-size-lossless',
            int(snap.artwork_max_size_lossless),
            kind='int',
            debug='Could not persist artwork-max-size-lossless',
            current=prior_lossless,
        )
    return snap


def _hydrate_drive_profiles(settings: Gio.Settings | None, snap: AppSettings) -> AppSettings:
    """Migrate legacy offset keys and apply the selected drive profile."""
    from ready2rip.drive_profiles import (
        apply_listed_offset,
        dump_drive_profiles,
        ensure_profile_for_drive,
        migrate_legacy_profiles,
        offset_is_ready,
        parse_drive_profiles,
        profile_key_for_drive,
        profiles_need_migration,
        resolved_offset,
    )

    raw = snap.drive_profiles or '{}'
    deferred_migration = False
    try:
        if profiles_need_migration(raw):
            data = migrate_legacy_profiles(
                raw_profiles=raw,
                device=snap.device,
                drive_sample_offset=int(snap.drive_sample_offset),
                drive_offset_configured=bool(snap.drive_offset_configured),
                drive_offset_device=snap.drive_offset_device,
                drive_overread_lead_in=bool(snap.drive_overread_lead_in),
                drive_overread_lead_out=bool(snap.drive_overread_lead_out),
                drive_overread_probed=bool(snap.drive_overread_probed),
                drive_overread_device=snap.drive_overread_device,
            )
            # The calibrated drive is absent. Leave legacy keys and an empty
            # profile document so migration can run when that drive returns.
            deferred_migration = profiles_need_migration(dump_drive_profiles(data)) and (
                bool(snap.drive_offset_configured)
                or int(snap.drive_sample_offset or 0) != 0
                or bool(snap.drive_overread_probed)
            )
        else:
            data = parse_drive_profiles(raw)
    except Exception as exc:
        log.debug('Drive profile migration failed: %s', exc)
        return snap

    if deferred_migration:
        return snap

    try:
        from ready2rip.disc.enumerate import enumerate_optical_drives, profile_lookup_keys
        from ready2rip.drive_offsets import lookup_listed_offset

        drives = enumerate_optical_drives(allow_sgio=False)
    except Exception as exc:
        log.debug('Drive enumeration during settings hydrate failed: %s', exc)
        drives = []
        lookup_listed_offset = None  # type: ignore[assignment]

    selected_drive = None
    if drives:
        for drive in drives:
            if drive.device == snap.device:
                selected_drive = drive
                break
        if selected_drive is None:
            selected_key = data.get('selected') or ''
            for drive in drives:
                keys = profile_lookup_keys(
                    key=drive.key,
                    vendor=drive.vendor,
                    model=drive.model,
                    serial=drive.serial,
                )
                if selected_key and selected_key in keys:
                    selected_drive = drive
                    break
        if selected_drive is None and len(drives) == 1:
            selected_drive = drives[0]
        if selected_drive is None:
            selected_drive = drives[0]

    if selected_drive is not None:
        profile = ensure_profile_for_drive(data, selected_drive)
        if lookup_listed_offset is not None:
            listed = lookup_listed_offset(
                selected_drive.vendor,
                selected_drive.model,
                download=False,
            )
            apply_listed_offset(profile, listed)
        data['selected'] = profile_key_for_drive(data, selected_drive)
        snap.device = selected_drive.device
        offset, _source, state = resolved_offset(profile)
        snap.drive_sample_offset = int(offset)
        snap.drive_offset_configured = offset_is_ready(profile)
        snap.drive_offset_device = selected_drive.device
        snap.drive_overread_lead_in = bool(profile.get('overread_lead_in'))
        snap.drive_overread_lead_out = bool(profile.get('overread_lead_out'))
        snap.drive_overread_probed = bool(profile.get('overread_probed'))
        snap.drive_overread_device = selected_drive.device if profile.get('overread_probed') else ''
        _ = state

    dumped = dump_drive_profiles(data)
    snap.drive_profiles = dumped
    if settings is not None and dumped != (raw or '{}'):
        try:
            settings.set_string('drive-profiles', dumped)
        except Exception as exc:
            log.debug('Could not persist drive-profiles: %s', exc)
        try:
            if snap.device:
                settings.set_string('device', snap.device)
            settings.set_int('drive-sample-offset', int(snap.drive_sample_offset))
            settings.set_boolean('drive-offset-configured', bool(snap.drive_offset_configured))
        except Exception as exc:
            log.debug('Could not mirror hydrated drive settings: %s', exc)
    return snap


def _mirror_legacy_drive_fields_into_profiles(current: AppSettings, clean: dict) -> AppSettings:
    """Keep the selected profile aligned when legacy offset keys are written."""
    from ready2rip.drive_profiles import (
        SOURCE_MANUAL,
        dump_drive_profiles,
        parse_drive_profiles,
    )

    data = parse_drive_profiles(current.drive_profiles)
    key = data.get('selected') or ''
    profile = (data.get('profiles') or {}).get(key)
    if not isinstance(profile, dict):
        return current
    if 'drive_sample_offset' in clean:
        profile['sample_offset'] = int(current.drive_sample_offset)
        # Spin-row edits are a manual override.
        profile['source'] = SOURCE_MANUAL
        profile['state'] = 'confirmed'
    if 'drive_overread_probed' in clean or 'drive_overread_lead_in' in clean:
        profile['overread_lead_in'] = bool(current.drive_overread_lead_in)
        profile['overread_lead_out'] = bool(current.drive_overread_lead_out)
        profile['overread_probed'] = bool(current.drive_overread_probed)
    data['profiles'][key] = profile
    current.drive_profiles = dump_drive_profiles(data)
    return current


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
    """Subtitle for the Portable Copy folder row and whether a folder is pinned.

    Empty *raw* follows the Archive Format output folder
    (``resolved_also_encode_directory``). The subtitle names that role and the
    path, with no parentheses.
    """
    value = (raw or '').strip()
    if value:
        return display_output_directory(value, home=home, host_path=host_path), True
    shown = display_output_directory(output_path, home=home, host_path=host_path)
    if shown:
        # Translators: {path} is the Archive Format output folder.
        return _('Same as the output folder · {path}').format(path=shown), False
    return _('Same as the output folder'), False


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
    drive_profiles: str = '{}'
    drive_sample_offset: int = 0
    drive_offset_configured: bool = False
    drive_offset_device: str = ''
    # Cached MMC overread probe (filled at offset calibration / rip).
    drive_overread_lead_in: bool = False
    drive_overread_lead_out: bool = False
    drive_overread_probed: bool = False
    drive_overread_device: str = ''
    # archival | burst — derived flags below stay for engine/compat.
    rip_mode: str = DEFAULT_RIP_MODE
    # Full-disc -Z extract (no secure paranoia / test & copy). Legacy/derived.
    burst_mode: bool = False
    always_test_and_copy: bool = False
    stop_on_failed_track: bool = False
    recovery_track_timeout_minutes: int = 20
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
    show_post_rip_summary: bool = True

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
    if attr in _STRING_WRITE_SKIP_NORMALIZERS:
        return value, current
    normalizer = SETTINGS_NORMALIZERS.get(attr)
    if normalizer is None:
        return value, current
    value = str(normalizer(value))
    current = replace(current, **{attr: value})
    if attr == 'aac_quality' and value.startswith('cbr') and value[3:].isdigit():
        current = replace(current, aac_bitrate=int(value[3:]))
    return value, current


def _batch_settings(settings: Gio.Settings) -> Gio.Settings:
    """Return a delayed writer for *settings*' backend.

    ``delay()`` cannot be undone, so batching uses a separate instance and
    leaves the store's own settings object writing immediately.
    """
    try:
        props = settings.props
        batch = Gio.Settings.new_full(props.settings_schema, props.backend, props.path)
        batch.delay()
    except Exception as exc:
        log.debug('GSettings batching unavailable: %s', exc)
        return settings
    return batch


def _apply_batch(settings: Gio.Settings, batch: Gio.Settings) -> None:
    if batch is not settings:
        batch.apply()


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
            snap = _hydrate_drive_profiles(None, snap)
            self._memory = replace(snap)
        else:
            snap = _snapshot_from_gsettings(s)

        snap = _migrate(s, snap)
        snap = _hydrate_drive_profiles(s, snap)
        return self._cache_snapshot(snap)

    def output_directory_is_default(self) -> bool:
        """True when no custom folder is stored (rips go to the Music folder)."""
        stored = self.get().output_directory.strip()
        if self._settings is not None:
            try:
                stored = (self._settings.get_string('output-directory') or '').strip()
            except Exception as exc:
                log.debug('Could not read output-directory: %s', exc)
        return not stored or stored == default_output_directory()

    def _has_key(self, key: str) -> bool:
        s = self._settings
        if s is None:
            return False
        try:
            return bool(s.props.settings_schema.has_key(key))
        except Exception as exc:
            log.debug('Could not check schema key %s: %s', key, exc)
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
        batch = _batch_settings(s)
        try:
            if width > 0 and height > 0:
                batch.set_int('window-width', int(width))
                batch.set_int('window-height', int(height))
            batch.set_boolean('window-maximized', bool(maximized))
        finally:
            _apply_batch(s, batch)

    def invalidate(self) -> None:
        """Drop the cached snapshot so the next ``get()`` re-reads GSettings."""
        self._snapshot = None

    def update(self, **kwargs) -> AppSettings:
        known = {f.name for f in fields(AppSettings)}
        clean = {k: v for k, v in kwargs.items() if k in known}
        # Legacy extract bools are mirrors of rip_mode — never accept them alone.
        legacy_burst = clean.pop('burst_mode', None)
        legacy_tac = clean.pop('test_and_copy', None)
        if 'rip_mode' not in clean:
            if legacy_burst is True:
                clean['rip_mode'] = 'burst'
            elif legacy_tac is False or legacy_tac is True:
                clean['rip_mode'] = 'archival'
        extract_changed = 'rip_mode' in clean or legacy_burst is not None or legacy_tac is not None

        before = self.get()
        current, attrs = self._prepare_update(before, clean, extract_changed)
        if current == before:
            return before

        # Force a fresh read before applying changes (migrations / external edits).
        self._snapshot = None
        before = self.get()
        current, attrs = self._prepare_update(before, clean, extract_changed)
        if current == before:
            return before

        s = self._settings
        if s is None:
            self._memory = current
            return self._cache_snapshot(current)

        writes: list[tuple[str, str, Any]] = []
        for attr in attrs:
            if attr not in SETTINGS_KEY_MAP:
                continue
            gkey, kind = SETTINGS_KEY_MAP[attr]
            value = getattr(current, attr)
            if kind == 'string':
                value = str(value)
                if attr == 'aac_quality' and value.startswith('cbr') and value[3:].isdigit():
                    writes.append(('aac-bitrate', 'aac-bitrate', int(value[3:])))
            writes.append((gkey, kind, value))

        batch = _batch_settings(s) if len(writes) > 1 else s
        try:
            for gkey, kind, value in writes:
                if kind == 'aac-bitrate':
                    try:
                        batch.set_int(gkey, value)
                    except Exception as exc:
                        log.debug('Could not persist aac-bitrate %r: %s', value, exc)
                elif kind == 'string':
                    batch.set_string(gkey, value)
                elif kind == 'int':
                    batch.set_int(gkey, int(value))
                elif kind == 'bool':
                    batch.set_boolean(gkey, bool(value))
        finally:
            _apply_batch(s, batch)
        return self._cache_snapshot(current)

    def _prepare_update(
        self, before: AppSettings, requested: dict, extract_changed: bool
    ) -> tuple[AppSettings, list[str]]:
        """Return the normalized result of an update and the keys it writes."""
        clean = dict(requested)
        current = replace(before, **clean)
        if 'drive_profiles' not in clean and (
            'drive_sample_offset' in clean
            or 'drive_offset_configured' in clean
            or 'drive_overread_probed' in clean
        ):
            current = _mirror_legacy_drive_fields_into_profiles(current, clean)
            clean = {**clean, 'drive_profiles': current.drive_profiles}
        current = replace(
            current,
            flac_compression=normalize_flac_compression(current.flac_compression),
            opus_bitrate=normalize_opus_bitrate(current.opus_bitrate),
        )
        mode, burst, tac = derive_extract_flags(current.rip_mode)
        current = replace(current, rip_mode=mode, burst_mode=burst, test_and_copy=tac)
        # Always persist the triad together when any extract setting changes.
        if extract_changed:
            clean = {
                **clean,
                'rip_mode': mode,
                'burst_mode': burst,
                'test_and_copy': tac,
            }

        # Device or profile changes must reload the active drive's offset and
        # overread flags before the snapshot is cached. Otherwise a switch
        # keeps the previous drive's hydrated values.
        if 'device' in clean or 'drive_profiles' in clean:
            # The caller persists these keys together in one batch.
            current = _hydrate_drive_profiles(None, current)
            clean = {
                **clean,
                'device': current.device,
                'drive_profiles': current.drive_profiles,
                'drive_sample_offset': current.drive_sample_offset,
                'drive_offset_configured': current.drive_offset_configured,
                'drive_offset_device': current.drive_offset_device,
                'drive_overread_lead_in': current.drive_overread_lead_in,
                'drive_overread_lead_out': current.drive_overread_lead_out,
                'drive_overread_probed': current.drive_overread_probed,
                'drive_overread_device': current.drive_overread_device,
            }

        # Only write keys that were actually changed.
        attrs = list(clean) if clean else list(SETTINGS_KEY_MAP)
        if self._settings is not None:
            for attr in attrs:
                if attr not in SETTINGS_KEY_MAP:
                    continue
                _gkey, kind = SETTINGS_KEY_MAP[attr]
                value = getattr(current, attr)
                if kind == 'string':
                    text, current = _normalize_string_setting(attr, str(value), current)
                    setattr(current, attr, text)
                elif kind == 'int':
                    setattr(current, attr, int(value))
                elif kind == 'bool':
                    setattr(current, attr, bool(value))
        return current, attrs
