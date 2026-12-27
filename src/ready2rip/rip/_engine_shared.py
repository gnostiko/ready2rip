# SPDX-License-Identifier: GPL-3.0-or-later
"""Import namespace for RipEngine mixin modules.

Mixin modules import names explicitly from this hub.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path

from ready2rip.accuraterip import (
    AccurateRipConfidence,
    AccurateRipResult,
    AccurateRipVerifier,
    local_verify_fail,
    local_verify_ok,
)
from ready2rip.disc.cache import flush_drive_cache
from ready2rip.disc.data import extract_data_tracks
from ready2rip.disc.gaps import enrich_pregaps
from ready2rip.disc.htoa import (
    detect_htoa,
    extract_htoa,
    htoa_display_title,
    is_digitally_silent,
)
from ready2rip.disc.overread import (
    OverreadCapability,
    format_overread_progress,
    overread_span,
    per_track_overread_read_span,
    probe_overread,
)
from ready2rip.disc.probe import attach_mmc_toc
from ready2rip.metadata.lyrics import write_lyrics_sidecar
from ready2rip.metadata.models import AlbumMetadata
from ready2rip.paths import (
    build_output_paths,
    claim_output_path,
    track_meta_for,
)
from ready2rip.replaygain import (
    REPLAYGAIN_AUDIO_SUFFIXES,
    apply_replaygain,
)
from ready2rip.rip.artwork_prep import prepare_artwork as _prepare_artwork
from ready2rip.rip.cue import (
    cue_file_type_for_extension,
    image_basename,
    multi_file_cue_basename,
    write_cue_sheet,
    write_multi_file_cue_sheet,
)
from ready2rip.rip.encode import (
    VERIFIED_LOSSLESS_FORMATS,
    aac_encode_argv,
    aiff_encode_argv,
    alac_encode_argv,
    encoder_tag_for_format,
    flac_encode_argv,
    missing_encoder_message,
    mp3_encode_argv,
    opus_ffmpeg_argv,
    parse_pcm_md5,
    pcm_md5_argv,
    vorbis_encode_argv,
    wavpack_ffmpeg_argv,
)
from ready2rip.rip.encode_dest import (
    audio_dir_for_format,
    encode_format_list,
    is_lossless_extension,
    is_lossless_format,
)
from ready2rip.rip.engine_types import (
    RipProgress,
    RipResult,
    RipState,
    _CrcMismatch,
    _PendingEncode,
    _TrackExtract,
)
from ready2rip.rip.job_extract import (
    job_extract_mode,
    record_secure_retry_speed,
    secure_retry_read_speed,
)
from ready2rip.rip.outcome import (
    evaluate_archival,
    format_done_message,
)
from ready2rip.rip.paranoia_run import run_paranoia_streaming, stop_process
from ready2rip.rip.paranoia_stats import FRAMES_PER_SECTOR, ParanoiaStats
from ready2rip.rip.pcm_io import (
    image_track_pcm_from_view,
    load_cdda_pcm,
    open_cdda_wav_mmap,
    wav_pcm_md5,
)
from ready2rip.rip.plan import (
    EncodeDest,
    apply_existing_files_policy,
    place_wav_output,
    unique_album_dirs,
)
from ready2rip.rip.progress_pulse import ProgressPulse
from ready2rip.rip.riplog import (
    RipLog,
    analyze_pcm_for_log,
    analyze_wav_for_log,
    extraction_speed_x,
    title_for_track,
    wav_pcm_crc,
)
from ready2rip.rip.run_context import RipRunContext
from ready2rip.rip.secure import (
    SECURE_MIN_WAV_RATIO,
    wav_size_minimum,
)
from ready2rip.rip.status_text import OverlapStatus
from ready2rip.rip.test_copy import run_secure_test_and_copy
from ready2rip.rip.tmpdir import rip_scratch_dir
from ready2rip.rip.wav_trim import trim_wav_to_expected
from ready2rip.settings_defs import (
    lyrics_mode_writes_sidecar,
    lyrics_mode_writes_tags,
    normalize_existing_files_policy,
)
from ready2rip.tags.artists import artist_style_for_container
from ready2rip.tags.writer import ripper_tag_value
from ready2rip.util import find_cdparanoia, subprocess_env_for

log = logging.getLogger('ready2rip.rip.engine')

from ready2rip.rip.engine_helpers import (
    _extract_timeout,
    _retag_title,
    _track_avoid_span,
)

# Re-export names (including leading-underscore helpers) for mixin imports.
__all__ = [
    'FRAMES_PER_SECTOR',
    'REPLAYGAIN_AUDIO_SUFFIXES',
    'SECURE_MIN_WAV_RATIO',
    'AccurateRipConfidence',
    'AccurateRipResult',
    'AccurateRipVerifier',
    'AlbumMetadata',
    'EncodeDest',
    'OverlapStatus',
    'OverreadCapability',
    'ParanoiaStats',
    'Path',
    'ProgressPulse',
    'RipLog',
    'RipProgress',
    'RipResult',
    'RipRunContext',
    'RipState',
    'ThreadPoolExecutor',
    '_CrcMismatch',
    '_PendingEncode',
    '_TrackExtract',
    '_extract_timeout',
    '_prepare_artwork',
    '_retag_title',
    '_track_avoid_span',
    'aac_encode_argv',
    'aiff_encode_argv',
    'alac_encode_argv',
    'analyze_pcm_for_log',
    'analyze_wav_for_log',
    'apply_existing_files_policy',
    'apply_replaygain',
    'artist_style_for_container',
    'as_completed',
    'attach_mmc_toc',
    'audio_dir_for_format',
    'build_output_paths',
    'claim_output_path',
    'cue_file_type_for_extension',
    'detect_htoa',
    'encode_format_list',
    'encoder_tag_for_format',
    'enrich_pregaps',
    'evaluate_archival',
    'extract_data_tracks',
    'extract_htoa',
    'extraction_speed_x',
    'find_cdparanoia',
    'flac_encode_argv',
    'flush_drive_cache',
    'format_done_message',
    'format_overread_progress',
    'htoa_display_title',
    'image_basename',
    'image_track_pcm_from_view',
    'is_digitally_silent',
    'is_lossless_extension',
    'is_lossless_format',
    'job_extract_mode',
    'load_cdda_pcm',
    'local_verify_fail',
    'local_verify_ok',
    'log',
    'logging',
    'lyrics_mode_writes_sidecar',
    'lyrics_mode_writes_tags',
    'missing_encoder_message',
    'mp3_encode_argv',
    'multi_file_cue_basename',
    'normalize_existing_files_policy',
    'open_cdda_wav_mmap',
    'opus_ffmpeg_argv',
    'os',
    'overread_span',
    'parse_pcm_md5',
    'pcm_md5_argv',
    'per_track_overread_read_span',
    'place_wav_output',
    'probe_overread',
    'record_secure_retry_speed',
    'replace',
    'rip_scratch_dir',
    'ripper_tag_value',
    'run_paranoia_streaming',
    'run_secure_test_and_copy',
    'secure_retry_read_speed',
    'shutil',
    'stop_process',
    'subprocess',
    'subprocess_env_for',
    'tempfile',
    'threading',
    'time',
    'title_for_track',
    'track_meta_for',
    'trim_wav_to_expected',
    'unique_album_dirs',
    'vorbis_encode_argv',
    'wav_pcm_crc',
    'wav_pcm_md5',
    'wav_size_minimum',
    'wavpack_ffmpeg_argv',
    'write_cue_sheet',
    'write_lyrics_sidecar',
    'write_multi_file_cue_sheet',
]
