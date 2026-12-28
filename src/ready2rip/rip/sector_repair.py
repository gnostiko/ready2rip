# SPDX-License-Identifier: GPL-3.0-or-later
"""Targeted sector-range re-reads after a Secure test & copy CRC mismatch."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ready2rip.rip.paranoia_stats import ParanoiaStats
from ready2rip.rip.pcm_io import _find_wav_data_offset
from ready2rip.rip.riplog import wav_pcm_crc

SECTOR_BYTES = 2352
SAMPLES_PER_SECTOR = 588
PAD_SECTORS = 2
MERGE_GAP_SECTORS = 2
MAX_REPAIR_RANGES = 25
MAX_DIFF_RATIO = 0.05
MAX_RANGE_ATTEMPTS = 6

ReadSpanFn = Callable[[int, int, Path, int | None], object]
FlushFn = Callable[[], None]
RangeFlushFn = Callable[[int, int], None]


@dataclass
class SectorRepairResult:
    """Outcome of one targeted repair attempt."""

    repaired: bool = False
    attempted: bool = False
    declined: bool = False
    crc: str = ''
    error: str = ''
    log_lines: list[str] = field(default_factory=list)
    recovered_ranges: list[tuple[int, int]] = field(default_factory=list)
    failed_ranges: list[tuple[int, int]] = field(default_factory=list)


def pcm_offset(wav_path: Path) -> int:
    """Byte offset of PCM samples in *wav_path*."""
    with wav_path.open('rb') as handle:
        header = handle.read(12)
    if len(header) >= 12 and header[:4] == b'RIFF' and header[8:12] == b'WAVE':
        return _find_wav_data_offset(wav_path)
    return 0


def pcm_payload(wav_path: Path) -> bytes:
    """Return CDDA PCM bytes from *wav_path*."""
    offset = pcm_offset(wav_path)
    with wav_path.open('rb') as handle:
        handle.seek(offset)
        return handle.read()


def wav_matches_length(wav_path: Path, length_sectors: int) -> bool:
    """True when *wav_path* holds exactly *length_sectors* of CDDA PCM."""
    if length_sectors <= 0 or not wav_path.is_file():
        return False
    try:
        return len(pcm_payload(wav_path)) == int(length_sectors) * SECTOR_BYTES
    except (OSError, ValueError):
        return False


def differing_sectors(test_pcm: bytes, copy_pcm: bytes) -> list[int]:
    """Track-relative sector indexes whose 2,352-byte payloads differ."""
    sectors = min(len(test_pcm), len(copy_pcm)) // SECTOR_BYTES
    found: list[int] = []
    for index in range(sectors):
        start = index * SECTOR_BYTES
        end = start + SECTOR_BYTES
        if test_pcm[start:end] != copy_pcm[start:end]:
            found.append(index)
    if len(test_pcm) != len(copy_pcm):
        longer = max(len(test_pcm), len(copy_pcm)) // SECTOR_BYTES
        found.extend(range(sectors, longer))
    return found


def coalesce_sector_ranges(
    sectors: list[int],
    *,
    merge_gap: int = MERGE_GAP_SECTORS,
) -> list[tuple[int, int]]:
    """Coalesce sector indexes into ``[start, end)`` ranges.

    Ranges separated by at most *merge_gap* matching sectors are merged.
    """
    if not sectors:
        return []
    ordered = sorted(set(int(n) for n in sectors))
    ranges: list[tuple[int, int]] = []
    start = ordered[0]
    end = start + 1
    for sector in ordered[1:]:
        if sector <= end + max(0, int(merge_gap)):
            end = sector + 1
            continue
        ranges.append((start, end))
        start = sector
        end = sector + 1
    ranges.append((start, end))
    return ranges


def targeted_repair_allowed(
    *,
    differing: int,
    range_count: int,
    track_sectors: int,
) -> bool:
    """False when the mismatch is too widespread for a targeted re-read."""
    if track_sectors <= 0 or differing <= 0 or range_count <= 0:
        return False
    if range_count > MAX_REPAIR_RANGES:
        return False
    return differing <= (MAX_DIFF_RATIO * float(track_sectors))


def offset_sectors_for(sample_offset: int) -> int:
    """Whole sectors needed to cover *sample_offset* samples."""
    off = abs(int(sample_offset))
    if off <= 0:
        return 0
    return math.ceil(off / SAMPLES_PER_SECTOR)


def repair_pad_sectors(sample_offset: int) -> int:
    """Interior pad so ``cdparanoia -O`` still sees neighboring samples."""
    return max(PAD_SECTORS, offset_sectors_for(sample_offset) + 1)


def range_touches_offset_boundary(
    start: int,
    end: int,
    length_sectors: int,
    sample_offset: int,
) -> bool:
    """True when clamping the repair window would drop offset neighbor samples."""
    offset_sectors = offset_sectors_for(sample_offset)
    if int(sample_offset) == 0 or offset_sectors <= 0:
        return False
    length = max(0, int(length_sectors))
    return int(start) < offset_sectors or int(end) > length - offset_sectors


def padded_span(
    start: int,
    end: int,
    length_sectors: int,
    sample_offset: int = 0,
) -> tuple[int, int]:
    """Pad ``[start, end)`` for a repair read, clamped to the track."""
    length = max(0, int(length_sectors))
    pad = repair_pad_sectors(sample_offset)
    pad_start = max(0, int(start) - pad)
    pad_end = min(length, int(end) + pad)
    return pad_start, pad_end


def slice_inner_pcm(
    padded_pcm: bytes,
    *,
    pad_start: int,
    start: int,
    end: int,
) -> bytes:
    """Return the exact inner bytes for ``[start, end)`` from a padded read."""
    offset = (int(start) - int(pad_start)) * SECTOR_BYTES
    size = (int(end) - int(start)) * SECTOR_BYTES
    if offset < 0 or size <= 0 or offset + size > len(padded_pcm):
        raise ValueError('padded read does not cover the requested sector range')
    return padded_pcm[offset : offset + size]


def padding_aligned(
    padded_pcm: bytes,
    *,
    pad_start: int,
    pad_end: int,
    start: int,
    end: int,
    test_pcm: bytes,
    copy_pcm: bytes,
) -> bool:
    """True when the sectors bordering ``[start, end)`` match the original passes.

    A shifted re-read would otherwise splice neighboring audio into the track.
    """
    for neighbor in (int(start) - 1, int(end)):
        if neighbor < int(pad_start) or neighbor >= int(pad_end):
            continue
        lo = neighbor * SECTOR_BYTES
        hi = lo + SECTOR_BYTES
        original = copy_pcm[lo:hi]
        if original != test_pcm[lo:hi]:
            continue
        rel = (neighbor - int(pad_start)) * SECTOR_BYTES
        if padded_pcm[rel : rel + SECTOR_BYTES] != original:
            return False
    return True


def patch_wav_sectors(wav_path: Path, start_sector: int, payload: bytes) -> None:
    """Overwrite PCM sectors in *wav_path* in place."""
    if len(payload) % SECTOR_BYTES:
        raise ValueError('repair payload is not a whole number of sectors')
    offset = pcm_offset(wav_path) + int(start_sector) * SECTOR_BYTES
    with wav_path.open('r+b') as handle:
        handle.seek(offset)
        written = handle.write(payload)
    if written != len(payload):
        raise OSError('short write while patching repaired sectors')


def sector_mmss(sector: int) -> str:
    """Track-relative ``MM:SS`` for a sector index."""
    seconds = max(0, int(sector)) // 75
    minutes, secs = divmod(seconds, 60)
    return f'{minutes:02d}:{secs:02d}'


def range_mmss(start: int, end: int) -> str:
    """Track-relative ``MM:SS`` span for ``[start, end)``."""
    first = sector_mmss(start)
    last = sector_mmss(max(int(start), int(end) - 1))
    if first == last:
        return first
    return f'{first}-{last}'


def _repair_read_accepted(stats: object) -> bool:
    """Reject a repair re-read that paranoia marked with hard errors or a failed exit."""
    if not isinstance(stats, ParanoiaStats):
        return True
    return stats.hard_errors <= 0 and stats.exit_code in (None, 0)


def repair_read_speed(attempt: int) -> int:
    """First range re-read uses 8x; later attempts step down to 4x."""
    return 8 if int(attempt) <= 0 else 4


def consensus_payload(
    fresh_reads: list[bytes],
    initial_reads: list[bytes] | None = None,
) -> bytes | None:
    """Return agreed bytes once cache-flushed reads reach consensus.

    Accept a range when at least two fresh cache-flushed reads agree on a
    unique winning payload. A tied top count such as 2–2 or 3–3 returns
    ``None``. A fresh read that matches an initial pass still needs a second
    fresh read, so the accepted payload always has at least two reads taken
    after a cache flush (three agreeing reads when that fresh pair also
    matches an initial pass).
    """
    del initial_reads
    ranked = Counter(fresh_reads).most_common(2)
    if not ranked:
        return None
    top_payload, top_count = ranked[0]
    if top_count < 2:
        return None
    if len(ranked) > 1 and top_count <= ranked[1][1]:
        return None
    return top_payload


def repair_mismatched_wavs(
    *,
    test_wav: Path,
    copy_wav: Path,
    length_sectors: int,
    track_start_sector: int,
    read_span: ReadSpanFn,
    flush: FlushFn,
    scratch_dir: Path,
    is_cancelled: Callable[[], bool] | None = None,
    sample_offset: int = 0,
    flush_range: RangeFlushFn | None = None,
) -> SectorRepairResult:
    """Re-read differing ranges and patch *copy_wav* when every range agrees."""
    result = SectorRepairResult()
    cancelled = is_cancelled or (lambda: False)
    length = int(length_sectors)
    offset = int(sample_offset)
    if not wav_matches_length(test_wav, length) or not wav_matches_length(copy_wav, length):
        result.declined = True
        result.log_lines.append('Sector repair skipped: WAV length does not match the track')
        return result

    test_pcm = pcm_payload(test_wav)
    copy_pcm = pcm_payload(copy_wav)
    diffs = differing_sectors(test_pcm, copy_pcm)
    ranges = coalesce_sector_ranges(diffs)
    if not targeted_repair_allowed(
        differing=len(diffs),
        range_count=len(ranges),
        track_sectors=length,
    ):
        result.declined = True
        result.log_lines.append(
            'Sector repair skipped: mismatch is too widespread for a targeted re-read'
        )
        return result

    if any(range_touches_offset_boundary(start, end, length, offset) for start, end in ranges):
        result.declined = True
        result.log_lines.append(
            f'Sector repair skipped: sample offset {offset} needs lead-in, '
            'lead-out, or adjacent-track samples at the track edge'
        )
        return result

    result.attempted = True
    patches: list[tuple[int, bytes]] = []
    for start, end in ranges:
        if cancelled():
            result.error = 'Cancelled'
            result.failed_ranges.append((start, end))
            return result
        agreed, attempts = _repair_one_range(
            start=start,
            end=end,
            length_sectors=length,
            track_start_sector=int(track_start_sector),
            test_pcm=test_pcm,
            copy_pcm=copy_pcm,
            read_span=read_span,
            flush=flush,
            scratch_dir=scratch_dir,
            cancelled=cancelled,
            sample_offset=offset,
            flush_range=flush_range,
        )
        stamp = range_mmss(start, end)
        if cancelled():
            result.error = 'Cancelled'
            result.failed_ranges.append((start, end))
            return result
        if agreed is None:
            result.failed_ranges.append((start, end))
            result.log_lines.append(
                f'Sector repair could not recover {stamp} after {attempts} reads'
            )
            result.error = f'Sector repair failed at {stamp}'
            return result
        patches.append((start, agreed))
        result.recovered_ranges.append((start, end))
        result.log_lines.append(f'Sector repair recovered {stamp} after {attempts} reads')

    for start, payload in patches:
        patch_wav_sectors(copy_wav, start, payload)
    result.crc = wav_pcm_crc(copy_wav)
    result.repaired = True
    result.log_lines.append(f'Sector repair CRC={result.crc.upper()}')
    return result


def _repair_one_range(
    *,
    start: int,
    end: int,
    length_sectors: int,
    track_start_sector: int,
    test_pcm: bytes,
    copy_pcm: bytes,
    read_span: ReadSpanFn,
    flush: FlushFn,
    scratch_dir: Path,
    cancelled: Callable[[], bool],
    sample_offset: int = 0,
    flush_range: RangeFlushFn | None = None,
) -> tuple[bytes | None, int]:
    pad_start, pad_end = padded_span(start, end, length_sectors, sample_offset)
    fresh: list[bytes] = []
    initial = [
        test_pcm[start * SECTOR_BYTES : end * SECTOR_BYTES],
        copy_pcm[start * SECTOR_BYTES : end * SECTOR_BYTES],
    ]
    attempts = 0
    for attempt in range(MAX_RANGE_ATTEMPTS):
        if cancelled():
            break
        attempts = attempt + 1
        if flush_range is not None:
            flush_range(track_start_sector + pad_start, track_start_sector + pad_end)
        else:
            flush()
        dest = scratch_dir / f'repair_{start}_{end}_{attempt}.wav'
        try:
            stats = read_span(
                track_start_sector + pad_start,
                track_start_sector + pad_end,
                dest,
                repair_read_speed(attempt),
            )
            if not _repair_read_accepted(stats):
                continue
            padded = pcm_payload(dest)
            if not padding_aligned(
                padded,
                pad_start=pad_start,
                pad_end=pad_end,
                start=start,
                end=end,
                test_pcm=test_pcm,
                copy_pcm=copy_pcm,
            ):
                continue
            inner = slice_inner_pcm(
                padded,
                pad_start=pad_start,
                start=start,
                end=end,
            )
        except Exception:
            continue
        finally:
            try:
                dest.unlink(missing_ok=True)
            except OSError:
                pass
        fresh.append(inner)
        agreed = consensus_payload(fresh, initial)
        if agreed is not None:
            return agreed, attempts
    return None, attempts
