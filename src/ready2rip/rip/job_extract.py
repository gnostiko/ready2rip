# SPDX-License-Identifier: GPL-3.0-or-later
"""Extract-mode helpers: rip-mode normalization and job flag alignment."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ready2rip.rip.secure import RECOVERY_MIN_WAV_RATIO, SECURE_MIN_WAV_RATIO, SECURE_RETRY_SPEEDS
from ready2rip.settings_defs import derive_extract_flags, normalize_rip_mode

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ready2rip.rip.engine_types import RipJob


def job_extract_mode(job: RipJob) -> str:
    """paranoia mode token: ``burst``, ``recovery``, or ``secure``."""
    mode = normalize_rip_mode(job.rip_mode)
    if job.burst_mode or mode == 'burst':
        return 'burst'
    if mode == 'recovery':
        return 'recovery'
    return 'secure'


def fast_first_pass_ready(job: RipJob, *, disc_in_database: bool) -> bool:
    """True when a track-by-track Secure rip may try a fast first pass.

    The fast read is skipped for the whole disc unless AccurateRip is on,
    the drive offset is calibrated, the disc is in the fetched response,
    and Always Test & Copy is off. Copy Image stays on Secure test & copy.
    """
    return (
        normalize_rip_mode(job.rip_mode) == 'archival'
        and not bool(getattr(job, 'always_test_and_copy', False))
        and bool(job.verify_accuraterip)
        and bool(job.offset_configured)
        and bool(disc_in_database)
        and not bool(job.copy_image)
        and not bool(job.burst_mode)
    )


def recovery_timeout_seconds(job: RipJob) -> int | None:
    """Per-track Recovery deadline, or None when the limit is No Limit."""
    minutes = int(getattr(job, 'recovery_timeout_minutes', 20) or 0)
    if minutes <= 0:
        return None
    return minutes * 60


def secure_retry_read_speed(attempt: int) -> int | None:
    """Read speed for Secure attempt *attempt*.

    Attempt 0 stays at the drive default. Retry 1 uses the first stepped
    speed and later retries use the last one.
    """
    index = int(attempt)
    if index <= 0:
        return None
    slot = min(index, len(SECURE_RETRY_SPEEDS)) - 1
    return int(SECURE_RETRY_SPEEDS[slot])


def record_secure_retry_speed(attempt: int, label: str, sink: list[str]) -> int | None:
    """Return the stepped-down Secure retry speed and record it when one applies."""
    speed = secure_retry_read_speed(attempt)
    if speed is None:
        return None
    note = f'{label}: Secure retry {attempt} at read speed {speed}x'
    log.debug('%s', note)
    sink.append(note)
    return speed


def sync_job_extract_flags(job: RipJob) -> None:
    """Align ``burst_mode`` / ``test_and_copy`` with ``rip_mode`` on *job*."""
    mode, burst, tac = derive_extract_flags(job.rip_mode)
    job.rip_mode = mode
    job.burst_mode = burst
    job.test_and_copy = tac
    if mode == 'recovery':
        job.min_wav_size_ratio = RECOVERY_MIN_WAV_RATIO
    else:
        job.min_wav_size_ratio = SECURE_MIN_WAV_RATIO
