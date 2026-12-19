# SPDX-License-Identifier: GPL-3.0-or-later
"""ReplayGain analysis via ffmpeg ebur128 (FLAC/MP3/AAC/Opus/WAV/AIFF)."""

from __future__ import annotations

import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from ready2rip.tags.writer import ReplayGainValues, TagWriter
from ready2rip.util import subprocess_env_for

log = logging.getLogger(__name__)

# ReplayGain 2.0 / EBU R128 measurement with RG2 reference (-18 LUFS).
_REF_LUFS = -18.0

# Integrated loudness: numeric or ±inf (digital silence → -inf).
_I_RE = re.compile(r'I:\s*([+-]?(?:\d+(?:\.\d+)?|inf))\s*LUFS', re.IGNORECASE)
_PEAK_RE = re.compile(
    r'True peak:\s*([+-]?(?:\d+(?:\.\d+)?|inf))\s*dBFP?',
    re.IGNORECASE,
)
_PEAK_RE2 = re.compile(
    r'Peak:\s*([+-]?(?:\d+(?:\.\d+)?|inf))\s*dBFS',
    re.IGNORECASE,
)

# Shared by the rip engine / Copy Image when filtering outputs for RG.
REPLAYGAIN_AUDIO_SUFFIXES = frozenset(
    {
        '.flac',
        '.wv',
        '.mp3',
        '.m4a',
        '.mp4',
        '.aac',
        '.opus',
        '.ogg',
        '.wav',
        '.aiff',
        '.aif',
    }
)

# Prefer lossless/PCM for album loudness when Also-encode companions are present.
# ``.m4a`` is omitted here (ALAC vs AAC); see ``album_reference_paths``.
_PRIMARY_ALBUM_SUFFIXES = frozenset({'.flac', '.wav', '.aiff', '.aif', '.wv'})

RunFfmpegFn = Callable[..., tuple[int, str, str]]


def analyze_file(
    path: Path,
    *,
    run_ffmpeg: RunFfmpegFn | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> ReplayGainValues | None:
    """Return track ReplayGain values for *path*, or None on failure."""
    if is_cancelled is not None and is_cancelled():
        return None
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg and run_ffmpeg is None:
        log.warning('ffmpeg not found; cannot analyze ReplayGain')
        return None

    cmd = [
        ffmpeg or 'ffmpeg',
        '-nostdin',
        '-nostats',
        '-i',
        str(path),
        '-filter_complex',
        'ebur128=peak=true',
        '-f',
        'null',
        '-',
    ]
    return _values_from_ffmpeg(
        cmd,
        label=str(path),
        run_ffmpeg=run_ffmpeg,
        is_cancelled=is_cancelled,
    )


def analyze_album(
    paths: list[Path],
    *,
    run_ffmpeg: RunFfmpegFn | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> ReplayGainValues | None:
    """Whole-album R128 loudness + true peak across *paths* (concat demuxer)."""
    if not paths:
        return None
    if is_cancelled is not None and is_cancelled():
        return None
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg and run_ffmpeg is None:
        return None
    if len(paths) == 1:
        return analyze_file(paths[0], run_ffmpeg=run_ffmpeg, is_cancelled=is_cancelled)

    list_path: Path | None = None
    try:
        # Concat demuxer list — scales past filter_complex's argv / input limits.
        fd, name = tempfile.mkstemp(prefix='r2r-rg-concat-', suffix='.txt')
        list_path = Path(name)
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            write_concat_list(fh, paths)
        cmd = [
            ffmpeg or 'ffmpeg',
            '-nostdin',
            '-nostats',
            '-f',
            'concat',
            '-safe',
            '0',
            '-i',
            str(list_path),
            '-filter_complex',
            'ebur128=peak=true',
            '-f',
            'null',
            '-',
        ]
        return _values_from_ffmpeg(
            cmd,
            label=f'album ({len(paths)} files)',
            run_ffmpeg=run_ffmpeg,
            is_cancelled=is_cancelled,
            timeout=max(600, 120 * len(paths)),
        )
    finally:
        if list_path is not None:
            try:
                list_path.unlink(missing_ok=True)
            except OSError:
                pass


def write_concat_list(fh, paths: list[Path]) -> None:
    """Write an ffmpeg concat-demuxer list for *paths* (single-quoted, escaped)."""
    for path in paths:
        # concat demuxer: escape \ and ' inside single-quoted paths.
        escaped = str(path).replace('\\', '\\\\').replace("'", r"'\''")
        fh.write(f"file '{escaped}'\n")


def album_reference_paths(paths: list[Path]) -> list[Path]:
    """Paths used for album gain (lossless/PCM when present).

    Avoids double-counting Also-encode companions (e.g. FLAC + MP3) in one
    album measurement.
    """
    if not paths:
        return []
    primary = [p for p in paths if p.suffix.lower() in _PRIMARY_ALBUM_SUFFIXES]
    if primary:
        return primary
    # ALAC lives in ``.m4a``; skip the Also-encode ``M4A/`` companion folder.
    alac = [p for p in paths if p.suffix.lower() == '.m4a' and p.parent.name != 'M4A']
    if alac:
        return alac
    # No lossless set — use the largest single-extension group (first-seen tie-break).
    by_suffix: dict[str, list[Path]] = defaultdict(list)
    order: list[str] = []
    for path in paths:
        suf = path.suffix.lower()
        if suf not in by_suffix:
            order.append(suf)
        by_suffix[suf].append(path)
    best_suf = max(order, key=lambda s: len(by_suffix[s]))
    return list(by_suffix[best_suf])


def apply_replaygain(
    files: list[Path],
    *,
    write_rg_tags: bool = True,
    run_ffmpeg: RunFfmpegFn | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    track_values: dict[Path, ReplayGainValues] | None = None,
) -> list[str]:
    """Analyze each file once; write ReplayGain track + album tags.

    *track_values* supplies precomputed per-track loudness (from overlapping
    analysis during the rip). Missing paths are measured here. *run_ffmpeg*
    should register children with the rip engine so cancel stops promptly.
    """
    if not files:
        return []
    if not write_rg_tags:
        return []
    if is_cancelled is not None and is_cancelled():
        return ['Loudness tags skipped: cancelled']

    notes: list[str] = []
    if run_ffmpeg is None and not shutil.which('ffmpeg'):
        notes.append('Loudness tags skipped: ffmpeg not found')
        return notes

    audio_files = [p for p in files if p.suffix.lower() in REPLAYGAIN_AUDIO_SUFFIXES]
    if not audio_files:
        audio_files = list(files)

    writer = TagWriter()
    analyzed: list[tuple[Path, ReplayGainValues]] = []
    pre = track_values or {}
    for path in audio_files:
        if is_cancelled is not None and is_cancelled():
            notes.append('Loudness tags interrupted: cancelled')
            return notes
        values = pre.get(path)
        if values is None:
            values = analyze_file(path, run_ffmpeg=run_ffmpeg, is_cancelled=is_cancelled)
        if values is None:
            notes.append(f'Loudness analysis skipped for {path.name}')
            continue
        analyzed.append((path, values))

    if not analyzed:
        notes.append('Loudness tags: no tracks analyzed')
        return notes

    all_paths = [p for p, _v in analyzed]
    ref_paths = album_reference_paths(all_paths)
    ref_set = set(ref_paths)
    ref_analyzed = [(p, v) for p, v in analyzed if p in ref_set]
    if not ref_analyzed:
        ref_analyzed = analyzed
        ref_paths = all_paths
        ref_set = set(ref_paths)

    album_vals = analyze_album(
        ref_paths,
        run_ffmpeg=run_ffmpeg,
        is_cancelled=is_cancelled,
    )
    if is_cancelled is not None and is_cancelled():
        notes.append('Loudness tags interrupted: cancelled')
        return notes
    if album_vals is not None:
        album_gain = album_vals.track_gain_db
        ref_album_peak = album_vals.track_peak
        album_method = f'whole-album ebur128 on {len(ref_paths)} primary file(s)'
    else:
        album_gain, ref_album_peak, album_method = _album_from_track_mean(ref_analyzed)

    peaks_by_suffix: dict[str, float] = defaultdict(float)
    for path, values in analyzed:
        suf = path.suffix.lower()
        peaks_by_suffix[suf] = max(peaks_by_suffix[suf], values.track_peak)

    for path, values in analyzed:
        if is_cancelled is not None and is_cancelled():
            notes.append('Loudness tags interrupted: cancelled')
            return notes
        values.album_gain_db = album_gain
        suf = path.suffix.lower()
        if path in ref_set:
            values.album_peak = ref_album_peak
        else:
            values.album_peak = peaks_by_suffix.get(suf, values.track_peak)
        writer.write_replaygain(path, values)

    notes.append(
        f'ReplayGain track + album (ffmpeg ebur128 true peak, {album_method}) on '
        f'{len(analyzed)} file(s) '
        f'(album gain {album_gain:+.2f} dB, album peak {ref_album_peak:.6f})'
    )
    return notes


class ReplayGainTracker:
    """Per-track loudness in the background while later tracks still rip.

    Call :meth:`submit` as each encode finishes; :meth:`finish` waits for
    pending jobs, runs the album pass, and writes tags.
    """

    def __init__(
        self,
        *,
        run_ffmpeg: RunFfmpegFn | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> None:
        self._run_ffmpeg = run_ffmpeg
        self._is_cancelled = is_cancelled or (lambda: False)
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='r2r-rg')
        self._futures: dict[Path, Future[ReplayGainValues | None]] = {}
        self._closed = False

    def submit(self, path: Path) -> None:
        """Start (or ignore) loudness analysis for one finished encode."""
        if self._closed or self._is_cancelled():
            return
        if path.suffix.lower() not in REPLAYGAIN_AUDIO_SUFFIXES:
            return
        with self._lock:
            if self._closed or path in self._futures:
                return
            self._futures[path] = self._pool.submit(
                analyze_file,
                path,
                run_ffmpeg=self._run_ffmpeg,
                is_cancelled=self._is_cancelled,
            )

    def finish(self, files: list[Path], *, write_rg_tags: bool = True) -> list[str]:
        """Join track jobs, measure any remaining files, album + tags."""
        track_values: dict[Path, ReplayGainValues] = {}
        with self._lock:
            futures = dict(self._futures)
        for path, fut in futures.items():
            if self._is_cancelled():
                break
            try:
                values = fut.result(timeout=600)
            except Exception as exc:
                log.warning('ReplayGain track job failed for %s: %s', path, exc)
                continue
            if values is not None:
                track_values[path] = values
        notes = apply_replaygain(
            files,
            write_rg_tags=write_rg_tags,
            run_ffmpeg=self._run_ffmpeg,
            is_cancelled=self._is_cancelled,
            track_values=track_values,
        )
        self.close()
        return notes

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._futures.clear()
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            # Python < 3.9 cancel_futures — wait=False still abandons the queue.
            self._pool.shutdown(wait=False)


def _album_from_track_mean(
    ref_analyzed: list[tuple[Path, ReplayGainValues]],
) -> tuple[float, float, str]:
    """Fallback album gain: unweighted mean of non-silent track gains."""
    usable = [(p, v) for p, v in ref_analyzed if not _is_silent_track(v)]
    if not usable:
        # All silence (or empty) — neutral album tags.
        peak = max((v.track_peak for _p, v in ref_analyzed), default=0.0)
        return 0.0, peak, f'mean of {len(ref_analyzed)} primary track gain(s) (all silent)'
    album_gain = sum(v.track_gain_db for _p, v in usable) / len(usable)
    ref_album_peak = max(v.track_peak for _p, v in usable)
    return (
        album_gain,
        ref_album_peak,
        f'mean of {len(usable)} primary track gain(s) (fallback)',
    )


def _is_silent_track(values: ReplayGainValues) -> bool:
    """True when analysis treated the file as digital silence."""
    return values.track_peak <= 0.0 and abs(values.track_gain_db) < 1e-9


def _parse_ebur_number(raw: str) -> float:
    text = (raw or '').strip().lower()
    if text in {'inf', '+inf'}:
        return float('inf')
    if text == '-inf':
        return float('-inf')
    return float(text)


def parse_ebur128_output(text: str) -> ReplayGainValues | None:
    """Parse ffmpeg ebur128 summary text into track gain/peak (RG2 / −18 LUFS).

    Digital silence (``I: -inf LUFS``) yields gain 0 dB and peak 0 so album
    math and tag writers stay finite.
    """
    integrated = None
    peak_db = None
    for match in _I_RE.finditer(text):
        integrated = _parse_ebur_number(match.group(1))
    for match in _PEAK_RE.finditer(text):
        peak_db = _parse_ebur_number(match.group(1))
    if peak_db is None:
        for match in _PEAK_RE2.finditer(text):
            peak_db = _parse_ebur_number(match.group(1))

    if integrated is None:
        return None

    if math.isinf(integrated) and integrated < 0:
        # Digital silence — keep tags finite; exclude from album-mean fallback.
        return ReplayGainValues(track_gain_db=0.0, track_peak=0.0)

    if math.isinf(integrated) and integrated > 0:
        log.warning('Unexpected +inf LUFS from ebur128; skipping')
        return None

    gain = _REF_LUFS - integrated
    if peak_db is None:
        peak_linear = 1.0
    elif math.isinf(peak_db) and peak_db < 0:
        peak_linear = 0.0
    elif math.isinf(peak_db):
        peak_linear = 1.0
    else:
        peak_linear = 10.0 ** (peak_db / 20.0)

    return ReplayGainValues(
        track_gain_db=gain,
        track_peak=peak_linear,
    )


def _values_from_ffmpeg(
    cmd: list[str],
    *,
    label: str,
    run_ffmpeg: RunFfmpegFn | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    timeout: int | None = None,
) -> ReplayGainValues | None:
    if is_cancelled is not None and is_cancelled():
        return None
    limit = timeout if timeout is not None else max(600, 120 * max(1, cmd.count('-i')))
    try:
        if run_ffmpeg is not None:
            code, stdout, stderr = run_ffmpeg(cmd, what=f'ReplayGain {label}', timeout=limit)
            text = (stderr or '') + '\n' + (stdout or '')
            if is_cancelled is not None and is_cancelled():
                return None
            if code not in (0, None) and not text.strip():
                log.warning('ReplayGain analysis failed for %s: exit %s', label, code)
                return None
        else:
            completed = subprocess.run(
                cmd,
                check=False,
                capture_output=True,
                text=True,
                timeout=limit,
                stdin=subprocess.DEVNULL,
                env=subprocess_env_for(cmd),
            )
            text = (completed.stderr or '') + '\n' + (completed.stdout or '')
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning('ReplayGain analysis failed for %s: %s', label, exc)
        return None
    except RuntimeError as exc:
        # Engine raises ``Rip cancelled`` when the child is stopped mid-flight.
        if is_cancelled is not None and is_cancelled():
            return None
        if 'cancel' in str(exc).lower():
            return None
        log.warning('ReplayGain analysis failed for %s: %s', label, exc)
        return None

    values = parse_ebur128_output(text)
    if values is None:
        log.warning('Could not parse LUFS from ffmpeg for %s', label)
    return values
