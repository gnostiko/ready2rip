# SPDX-License-Identifier: GPL-3.0-or-later
"""Hidden Track One Audio (HTOA) / track-1 pregap handling.

Behaviour we follow:

* **Track 1 is never extended** with the pregap. When track 1 is ripped,
  extraction starts at TOC index 01 (the track's listed start sector). The
  INDEX 00 region before that is not appended onto track 1.
* A **standard 2-second** (150 sector) pause before track 1 is normal Red Book
  structure and is **ignored** for HTOA purposes.
* Only when the pregap is **longer than 2 seconds** do we treat sectors
  ``[0, track1_start)`` as a possible hidden track. Digitally silent audio is
  discarded; non-silent audio is saved as track 00 (HTOA).
"""

from __future__ import annotations

import logging
import wave
from dataclasses import dataclass
from pathlib import Path

from ready2rip.disc.probe import DiscInfo, sectors_to_mmss
from ready2rip.rip.paranoia_stats import ParanoiaStats

log = logging.getLogger(__name__)

# Red Book: 2 seconds × 75 sectors/s = 150 sectors — normal track-1 pause.
STANDARD_TRACK1_PREGAP_SECTORS = 150


@dataclass
class HtoaInfo:
    """Pregap before track 1 (possible HTOA). Never part of the track 1 file."""

    length_sectors: int
    message: str = ''

    @property
    def duration_label(self) -> str:
        return sectors_to_mmss(self.length_sectors)


def detect_htoa(disc: DiscInfo | None) -> HtoaInfo | None:
    """Return an HTOA candidate using track-1 pregap rules.

    * ``pregap <= 150`` sectors → ignore (standard pause; not a hidden track).
    * ``pregap > 150`` → candidate for extraction as track 00; silence is
      decided after a trial rip.

    Track 1 itself is always left starting at its TOC start (index 01).
    """
    if disc is None or not disc.tracks:
        return None

    t1 = disc.tracks[0]
    # Mixed-mode: first audio is track 2+; the region before it is data, not HTOA.
    if t1.number != 1:
        log.debug(
            'First audio track is %s — skipping HTOA (mixed-mode / CD-Extra)',
            t1.number,
        )
        return None
    pregap = int(t1.start_sector)
    if pregap <= 0:
        log.debug('Track 1 starts at sector 0 — no INDEX 00 pregap')
        return None

    if pregap <= STANDARD_TRACK1_PREGAP_SECTORS:
        log.info(
            'Track 1 pregap is %s sectors (≤%ss standard) — ignored for HTOA '
            '(track 1 is not extended with the pause)',
            pregap,
            STANDARD_TRACK1_PREGAP_SECTORS // 75,
        )
        return None

    extra = pregap - STANDARD_TRACK1_PREGAP_SECTORS
    info = HtoaInfo(
        length_sectors=pregap,
        message=(
            f'Extended pregap before track 1: {pregap} sectors '
            f'({pregap / 75.0:.2f}s, {extra} sectors past the standard 2s) — '
            f'checking for HTOA (track 1 itself starts at sector {t1.start_sector})'
        ),
    )
    log.info('%s', info.message)
    return info


def is_digitally_silent(wav_path: Path, *, threshold: int = 0) -> bool:
    """True if every PCM sample is within *threshold* of zero."""
    try:
        with wave.open(str(wav_path), 'rb') as wf:
            if wf.getsampwidth() != 2:
                data = wf.readframes(wf.getnframes())
                return not any(data)
            remaining = wf.getnframes()
            while remaining > 0:
                take = min(65536, remaining)
                data = wf.readframes(take)
                remaining -= take
                for i in range(0, len(data) - 1, 2):
                    sample = int.from_bytes(data[i : i + 2], 'little', signed=True)
                    if abs(sample) > threshold:
                        return False
            return True
    except Exception as exc:
        log.warning('HTOA silence check failed for %s: %s', wav_path, exc)
        return False


def extract_htoa(
    device: str,
    htoa: HtoaInfo,
    wav_path: Path,
    *,
    timeout: int = 600,
    mode: str = 'secure',
    sample_offset: int = 0,
    overread=None,
    read_speed: int | None = None,
    is_cancelled=None,
    register_proc=None,
    unregister_proc=None,
) -> ParanoiaStats:
    """Extract the pregap range before track 1 into *wav_path*.

    Uses an absolute sector span so track 1's own rip (by track number) never
    includes this region — same separation as HTOA vs track 01. When
    *sample_offset* ≠ 0 and *overread* allows lead-in, widens into lead-in
    then trims back to the TOC HTOA byte length.
    """
    from ready2rip.disc.overread import OverreadCapability, overread_span
    from ready2rip.rip.paranoia_cmd import (
        absolute_span_arg,
        build_paranoia_argv,
        want_force_overread,
    )
    from ready2rip.rip.paranoia_run import run_paranoia_streaming
    from ready2rip.rip.wav_trim import trim_wav_to_expected
    from ready2rip.util import find_cdparanoia

    binary = find_cdparanoia()
    if not binary:
        raise RuntimeError('cdparanoia not found')

    toc_end = int(htoa.length_sectors)
    if toc_end <= 0:
        raise RuntimeError('HTOA length is zero')

    expected_bytes = 44 + toc_end * 2352
    read_start, read_end = 0, toc_end
    cap = overread if isinstance(overread, OverreadCapability) else OverreadCapability()
    if int(sample_offset) != 0 and cap.any:
        read_start, read_end = overread_span(
            0,
            toc_end,
            sample_offset=int(sample_offset),
            overread=cap,
            at_disc_start=True,
            at_disc_end=False,
        )

    try:
        span = absolute_span_arg(read_start, read_end)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    cmd = build_paranoia_argv(
        binary,
        device,
        mode=mode,
        sample_offset=int(sample_offset),
        force_overread=want_force_overread(int(sample_offset), cap),
        quiet=(mode == 'burst'),
        read_speed=read_speed,
    )
    cmd.extend([span, str(wav_path)])

    stats = run_paranoia_streaming(
        cmd,
        what=f'HTOA {mode} span {span}',
        timeout=timeout,
        allow_nonzero=True,
        expected_frames=max(0, int(read_end) - int(read_start)) * 1176,
        wav_path=wav_path,
        expected_bytes=44 + max(0, int(read_end) - int(read_start)) * 2352,
        is_cancelled=is_cancelled,
        register_proc=register_proc,
        unregister_proc=unregister_proc,
    )
    if is_cancelled is not None and is_cancelled():
        raise RuntimeError('Cancelled')
    if not wav_path.is_file():
        raise RuntimeError(f'HTOA extract failed ({span})')
    trim_wav_to_expected(wav_path, expected_bytes)
    _assert_htoa_wav_ok(wav_path, expected_bytes, mode=mode)
    return stats


def _assert_htoa_wav_ok(wav_path: Path, expected_bytes: int, *, mode: str) -> None:
    """Reject short HTOA WAVs with the same TOC rules as regular tracks."""
    from ready2rip.rip.secure import RECOVERY_MIN_WAV_RATIO, wav_size_minimum

    size = wav_path.stat().st_size
    if size < 1000:
        raise RuntimeError(f'HTOA extract failed: empty data ({size} bytes)')
    min_ratio = RECOVERY_MIN_WAV_RATIO if mode == 'recovery' else 1.0
    minimum = wav_size_minimum(int(expected_bytes), min_ratio)
    if size < minimum:
        got_pct = (100.0 * size / expected_bytes) if expected_bytes else 0.0
        need = 'exact TOC length' if min_ratio >= 1.0 else f'≥{min_ratio:.1%} of TOC length'
        raise RuntimeError(
            f'HTOA {mode} extraction incomplete: {size} bytes < {minimum} required '
            f'(got {got_pct:.1f}% of {expected_bytes} CDDA bytes; need {need})'
        )


def htoa_display_title() -> str:
    return 'Hidden Track One Audio'
