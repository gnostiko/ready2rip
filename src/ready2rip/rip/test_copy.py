# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared secure test-and-copy session (CRC dual-pass + optional sector repair).

Callers supply extract backends (HTOA / per-track / Copy Image). This module
owns retry / flush / CRC-match / sector-repair policy only.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ready2rip.rip.job_extract import record_secure_retry_speed, secure_retry_read_speed
from ready2rip.rip.progress_pulse import ProgressPulse
from ready2rip.rip.riplog import analyze_wav_for_log, wav_pcm_crc
from ready2rip.rip.sector_repair import SectorRepairResult, repair_mismatched_wavs

log = logging.getLogger(__name__)

ExtractFn = Callable[[Path], str]
SessionExtractFn = Callable[[Path, int, int | None], str]
FlushFn = Callable[[], None]
TickFn = Callable[[], None]
UnlinkFn = Callable[..., None]
RepairFn = Callable[[Path, Path], SectorRepairResult | None]
RepairReadFn = Callable[[int, int, Path, int | None], object]


@dataclass
class SecureTestCopyResult:
    """Outcome of a secure dual-pass session."""

    test_crc: str = ''
    copy_crc: str = ''
    matched: bool = False
    # True when a CRC mismatch was accepted after targeted sector-repair consensus.
    sector_repaired: bool = False
    mode: str = 'secure'
    test_mode: str = ''
    copy_mode: str = ''
    attempt_log: list[str] = field(default_factory=list)
    peak: float | None = None
    error: str | None = None


def run_secure_test_and_copy(
    *,
    test_wav: Path,
    copy_wav: Path,
    max_retries: int,
    extract_test: ExtractFn,
    extract_copy: ExtractFn,
    flush: FlushFn | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    unlink: UnlinkFn | None = None,
    reuse_initial_test: bool = False,
    after_test: Callable[[Path], None] | None = None,
    after_copy: Callable[[Path], None] | None = None,
    test_crc_tick: TickFn | None = None,
    copy_crc_tick: TickFn | None = None,
    on_mismatch: Callable[[str, str, int], None] | None = None,
    on_attempt: Callable[[int], None] | None = None,
    unlink_test_after_crc: bool = True,
    compute_peak: bool = False,
    repair_mismatch: RepairFn | None = None,
    label: str = 'track',
) -> SecureTestCopyResult:
    """Run secure test & copy with retries and optional sector repair.

    *reuse_initial_test*: when True, attempt 0 uses an already-filled *test_wav*
    (HTOA / Copy Image first pass) and only re-extracts test on retries.

    *extract_* callables return a short mode label (``secure`` / ``burst`` / …).
    """
    attempts = 1 + max(0, int(max_retries))
    result = SecureTestCopyResult()
    cancelled = is_cancelled or (lambda: False)

    def _unlink(*paths: Path) -> None:
        if unlink is not None:
            unlink(*paths)
            return
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _crc(path: Path, tick: TickFn | None) -> str:
        if tick is None:
            return wav_pcm_crc(path)
        with ProgressPulse(tick):
            return wav_pcm_crc(path)

    def _peak_from(path: Path) -> float | None:
        if not compute_peak:
            return None
        _crc_hex, peak = analyze_wav_for_log(path)
        return peak

    for attempt in range(attempts):
        if cancelled():
            break
        if on_attempt is not None:
            on_attempt(attempt)
        # A pass that fails must not inherit CRCs from an earlier attempt.
        result.test_crc = ''
        result.copy_crc = ''
        result.peak = None
        try:
            need_test_extract = not (reuse_initial_test and attempt == 0)
            if need_test_extract:
                result.test_mode = extract_test(test_wav) or 'secure'
                if after_test is not None:
                    after_test(test_wav)
            elif not result.test_mode:
                result.test_mode = 'secure'

            result.test_crc = _crc(test_wav, test_crc_tick)
            if unlink_test_after_crc:
                _unlink(test_wav)

            if flush is not None:
                flush()

            result.copy_mode = extract_copy(copy_wav) or 'secure'

            if after_copy is not None:
                after_copy(copy_wav)

            result.copy_crc = _crc(copy_wav, copy_crc_tick)
            result.peak = _peak_from(copy_wav)
            result.mode = result.copy_mode
            result.attempt_log.append(
                f'pass {attempt + 1}: test={result.test_mode}/'
                f'{result.test_crc.upper() or "?"} copy={result.copy_mode}/'
                f'{result.copy_crc.upper() or "?"}'
            )

            if result.test_crc and result.copy_crc and result.test_crc == result.copy_crc:
                result.matched = True
                result.attempt_log.append(
                    f'pass {attempt + 1}: CRC match {result.copy_crc.upper()}'
                )
                return result

            result.matched = False
            result.error = (
                f'{label} test/copy CRC mismatch (test={result.test_crc} copy={result.copy_crc})'
            )
            result.attempt_log.append(
                f'pass {attempt + 1}: CRC MISMATCH '
                f'test={result.test_crc.upper()} copy={result.copy_crc.upper()}'
            )
            if on_mismatch is not None:
                on_mismatch(result.test_crc, result.copy_crc, attempt)
            if repair_mismatch is not None and test_wav.is_file() and copy_wav.is_file():
                repaired = repair_mismatch(test_wav, copy_wav)
                if cancelled():
                    result.error = 'Cancelled'
                    result.matched = False
                    if repaired is not None:
                        result.attempt_log.extend(repaired.log_lines)
                    return result
                if repaired is not None and repaired.repaired:
                    result.copy_crc = repaired.crc or _crc(copy_wav, copy_crc_tick)
                    result.matched = True
                    result.sector_repaired = True
                    result.error = None
                    result.peak = _peak_from(copy_wav)
                    result.attempt_log.extend(repaired.log_lines)
                    result.attempt_log.append(
                        f'pass {attempt + 1}: sector repair resolved CRC mismatch '
                        f'by consensus (test={result.test_crc.upper()} '
                        f'copy={result.copy_crc.upper()})'
                    )
                    return result
                if repaired is not None and repaired.attempted and not repaired.declined:
                    result.matched = False
                    result.error = repaired.error or result.error
                    result.attempt_log.extend(repaired.log_lines)
                    _unlink(test_wav, copy_wav)
                    continue
                if repaired is not None:
                    result.attempt_log.extend(repaired.log_lines)
            _unlink(test_wav, copy_wav)
        except Exception as exc:
            _unlink(test_wav, copy_wav)
            if cancelled():
                # Cancel kills the extractor mid-pass; that is not a failed attempt.
                result.error = 'Cancelled'
                result.matched = False
                break
            result.error = str(exc)
            result.matched = False
            result.attempt_log.append(f'pass {attempt + 1}: FAILED — {exc}')
            log.warning('%s attempt %s failed: %s', label, attempt, exc)
            if attempt + 1 >= attempts:
                break

    return result


def run_secure_test_copy_session(
    *,
    test_wav: Path,
    copy_wav: Path,
    max_retries: int,
    label: str,
    extract_test: SessionExtractFn,
    extract_copy: SessionExtractFn,
    flush: FlushFn | None = None,
    defeat_cache: bool = True,
    repair_length: int = 0,
    repair_start_sector: int = 0,
    repair_sample_offset: int = 0,
    repair_read_span: RepairReadFn | None = None,
    repair_flush: FlushFn | None = None,
    repair_flush_range: Callable[[int, int], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    unlink: UnlinkFn | None = None,
    reuse_initial_test: bool = False,
    after_test: Callable[[Path], None] | None = None,
    after_copy: Callable[[Path], None] | None = None,
    test_crc_tick: TickFn | None = None,
    copy_crc_tick: TickFn | None = None,
    on_mismatch: Callable[[str, str, int], None] | None = None,
    compute_peak: bool = False,
    speed_label: str | None = None,
) -> SecureTestCopyResult:
    """Shared Secure Test & Copy orchestration for every extract target.

    Owns the attempt counter, 8x → 4x retry speeds, cache-defeat flush, and
    targeted sector-repair wiring. Callers supply extract, span, flush, and
    log callbacks for the HTOA / per-track / Copy Image backends.
    """
    attempt_n = {'n': 0}
    speed_notes: list[str] = []

    def _on_attempt(attempt: int) -> None:
        attempt_n['n'] = attempt
        record_secure_retry_speed(attempt, speed_label or label, speed_notes)

    def _read_speed() -> int | None:
        return secure_retry_read_speed(attempt_n['n'])

    def _extract_test(dest: Path) -> str:
        return extract_test(dest, attempt_n['n'], _read_speed())

    def _extract_copy(dest: Path) -> str:
        return extract_copy(dest, attempt_n['n'], _read_speed())

    def _flush() -> None:
        if not defeat_cache or flush is None:
            return
        flush()

    def _repair_mismatch(test_path: Path, copy_path: Path) -> SectorRepairResult | None:
        length = int(repair_length)
        if length <= 0 or repair_read_span is None:
            return None

        def _flush_range() -> None:
            if not defeat_cache or repair_flush is None:
                return
            repair_flush()

        return repair_mismatched_wavs(
            test_wav=test_path,
            copy_wav=copy_path,
            length_sectors=length,
            track_start_sector=int(repair_start_sector),
            read_span=repair_read_span,
            flush=_flush_range,
            scratch_dir=copy_path.parent,
            is_cancelled=is_cancelled,
            sample_offset=int(repair_sample_offset),
            flush_range=repair_flush_range if defeat_cache else None,
        )

    session = run_secure_test_and_copy(
        test_wav=test_wav,
        copy_wav=copy_wav,
        max_retries=max_retries,
        extract_test=_extract_test,
        extract_copy=_extract_copy,
        flush=_flush if defeat_cache else None,
        is_cancelled=is_cancelled,
        unlink=unlink,
        reuse_initial_test=reuse_initial_test,
        after_test=after_test,
        after_copy=after_copy,
        test_crc_tick=test_crc_tick,
        copy_crc_tick=copy_crc_tick,
        on_mismatch=on_mismatch,
        on_attempt=_on_attempt,
        unlink_test_after_crc=False,
        compute_peak=compute_peak,
        repair_mismatch=_repair_mismatch,
        label=label,
    )
    if speed_notes:
        session.attempt_log[:0] = speed_notes
    return session
