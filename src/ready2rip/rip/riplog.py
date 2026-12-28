# SPDX-License-Identifier: GPL-3.0-or-later
"""Detailed rip status log.

Re-exports the model, renderer, merger, and PCM helpers so existing imports
keep working.
"""

from __future__ import annotations

from ready2rip.paths import atomic_write_text
from ready2rip.rip.riplog_merge import find_prior_rip_log, merge_retry_rip_log
from ready2rip.rip.riplog_model import RipLog, TrackLogEntry
from ready2rip.rip.riplog_pcm import (
    _PCM_CHUNK_FRAMES,
    _pcm_crc_from_raw,
    analyze_pcm_for_log,
    analyze_wav_for_log,
    wav_pcm_crc,
)
from ready2rip.rip.riplog_render import (
    _detect_read_backend,
    _format_log_time,
    _parse_read_version,
    extraction_speed_x,
    title_for_track,
)

__all__ = [
    '_PCM_CHUNK_FRAMES',
    'RipLog',
    'TrackLogEntry',
    '_detect_read_backend',
    '_format_log_time',
    '_parse_read_version',
    '_pcm_crc_from_raw',
    'analyze_pcm_for_log',
    'analyze_wav_for_log',
    'atomic_write_text',
    'extraction_speed_x',
    'find_prior_rip_log',
    'merge_retry_rip_log',
    'title_for_track',
    'wav_pcm_crc',
]
