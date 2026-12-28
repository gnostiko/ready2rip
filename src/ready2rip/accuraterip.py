# SPDX-License-Identifier: GPL-3.0-or-later
"""AccurateRip disc IDs, CRC v1/v2, and database verification.

Computes disc identifiers and track CRCs, then looks up and compares them
against the AccurateRip database.
"""

from __future__ import annotations

import logging
import os
import shutil
import struct
import subprocess
import sys
import threading
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path

from ready2rip import config
from ready2rip.disc.discid_util import freedb_id_from_offsets
from ready2rip.disc.probe import DiscInfo
from ready2rip.http_util import USER_AGENT, HttpFetchError, http_get_bytes
from ready2rip.i18n import _
from ready2rip.util import subprocess_env_for

log = logging.getLogger(__name__)

AR_BASE = 'http://www.accuraterip.com/accuraterip/'
# Samples (stereo frames) to skip at start of first / end of last track
_SKIP_FRAMES = 5 * 588  # 5 sectors × 588 samples/sector


class AccurateRipConfidence(Enum):
    MISMATCH = auto()
    MATCH = auto()
    NOT_IN_DB = auto()
    ERROR = auto()


@dataclass
class AccurateRipResult:
    track_number: int
    confidence: AccurateRipConfidence
    confidence_count: int = 0
    crc_v1: str = ''
    crc_v2: str = ''
    matched_version: str = ''  # 'v1' | 'v2' | ''
    message: str = ''
    # True for mid-rip local OK/fail icons (not AccurateRip DB); never cache.
    local: bool = False
    # Test & copy: True/False when a dual-pass was performed; None if not tested.
    crc_verified: bool | None = None


def local_verify_ok(track_number: int, message: str = '') -> AccurateRipResult:
    """Synthetic green Verify mark when AccurateRip is off."""
    return AccurateRipResult(
        track_number=track_number,
        confidence=AccurateRipConfidence.MATCH,
        message=message or _('Track ripped OK'),
        local=True,
    )


def local_verify_fail(track_number: int, message: str) -> AccurateRipResult:
    """Synthetic red Verify mark when a track extract fails without AccurateRip."""
    return AccurateRipResult(
        track_number=track_number,
        confidence=AccurateRipConfidence.ERROR,
        message=message or _('Track rip failed'),
        local=True,
    )


def upsert_verify_display(
    display: dict[int, AccurateRipResult],
    result: AccurateRipResult,
) -> None:
    """Replace or insert one track's Verify mark (mid-rip or finish)."""
    display[int(result.track_number)] = result


def non_local_accuraterip(results: list[AccurateRipResult]) -> list[AccurateRipResult]:
    """AccurateRip DB results only — exclude synthetic local Verify icons."""
    return [r for r in results if not r.local]


@dataclass
class AccurateRipDiscIds:
    """AccurateRip + FreeDB identifiers used in the dBAR URL."""

    num_tracks: int
    ar_id1: str
    ar_id2: str
    freedb_id: str

    @property
    def disc_id_string(self) -> str:
        return f'0{self.num_tracks:02d}-{self.ar_id1}-{self.ar_id2}-{self.freedb_id}'


@dataclass
class AccurateRipDatabase:
    """Parsed AccurateRip binary response(s) for one disc."""

    # track_number (1-based) -> list of (checksum, confidence)
    by_track: dict[int, list[tuple[int, int]]] = field(default_factory=dict)
    # track_number -> list of (checksum_450, confidence) for offset finding
    checksum_450: dict[int, list[tuple[int, int]]] = field(default_factory=dict)
    response_count: int = 0

    def frame_450_checksums(self, track_number: int) -> list[tuple[int, int]]:
        """Non-zero frame-450 AccurateRip checksums for *track_number*."""
        return [(crc, conf) for crc, conf in (self.checksum_450.get(track_number) or []) if crc]

    def best_frame_450_confidence(self, track_number: int) -> int:
        entries = self.frame_450_checksums(track_number)
        if not entries:
            return 0
        return max(conf for _crc, conf in entries)

    def best_match(self, track_number: int, crc_v1: int, crc_v2: int) -> AccurateRipResult:
        entries = self.by_track.get(track_number) or []
        if not entries:
            return AccurateRipResult(
                track_number=track_number,
                confidence=AccurateRipConfidence.NOT_IN_DB,
                crc_v1=f'{crc_v1:08x}',
                crc_v2=f'{crc_v2:08x}',
                message='Track not in AccurateRip database',
            )

        best_conf = 0
        matched_ver = ''
        for checksum, conf in entries:
            if checksum == crc_v1 and conf >= best_conf:
                best_conf = conf
                matched_ver = 'v1'
            if checksum == crc_v2 and conf >= best_conf:
                best_conf = conf
                matched_ver = 'v2'

        if matched_ver:
            return AccurateRipResult(
                track_number=track_number,
                confidence=AccurateRipConfidence.MATCH,
                confidence_count=best_conf,
                crc_v1=f'{crc_v1:08x}',
                crc_v2=f'{crc_v2:08x}',
                matched_version=matched_ver,
                message=f'AccurateRip {matched_ver} match (confidence {best_conf})',
            )

        max_conf = max(c for _s, c in entries)
        return AccurateRipResult(
            track_number=track_number,
            confidence=AccurateRipConfidence.MISMATCH,
            confidence_count=max_conf,
            crc_v1=f'{crc_v1:08x}',
            crc_v2=f'{crc_v2:08x}',
            message=f'No AccurateRip match (DB max confidence {max_conf})',
        )


def disc_ids_from_info(info: DiscInfo) -> AccurateRipDiscIds | None:
    """Compute AccurateRip disc IDs from a probed TOC (cdparanoia LBA)."""
    if not info.tracks:
        return None

    # Absolute CD offsets: LBA + 150 pregap frames.
    pregap = 150
    audio_offsets_lba = [t.start_sector + pregap for t in info.tracks]
    last = info.tracks[-1]
    leadout_lba = last.start_sector + last.length_sectors + pregap

    # Convert to LSN (absolute - 150) for AR ID formula.
    lsn_offsets = [o - pregap for o in audio_offsets_lba]
    lsn_leadout = leadout_lba - pregap

    id1 = 0
    id2 = 0
    for track_num, offset in enumerate(lsn_offsets, start=1):
        id1 += offset
        id2 += (offset or 1) * track_num
    id1 += lsn_leadout
    id2 += lsn_leadout * (len(lsn_offsets) + 1)
    id1 &= 0xFFFFFFFF
    id2 &= 0xFFFFFFFF

    freedb = info.freedb_id or _freedb_from_lba(audio_offsets_lba, leadout_lba)
    if not freedb:
        return None

    return AccurateRipDiscIds(
        num_tracks=len(info.tracks),
        ar_id1=f'{id1:08x}',
        ar_id2=f'{id2:08x}',
        freedb_id=freedb.lower(),
    )


def _freedb_from_lba(offsets_lba: list[int], leadout_lba: int) -> str | None:
    # Same CDDB formula as the MusicBrainz-offset path: (leadout, *track starts).
    return freedb_id_from_offsets((leadout_lba, *offsets_lba), len(offsets_lba))


@dataclass
class AccurateRipFetchResult:
    """Outcome of an AccurateRip database download.

    Distinguishes a confirmed miss (HTTP 404) from transport/parse failures so
    callers never treat offline/errors as “disc not in database”.
    """

    database: AccurateRipDatabase | None = None
    not_in_db: bool = False
    error: str | None = None


def fetch_database(ids: AccurateRipDiscIds, timeout: float = 15.0) -> AccurateRipFetchResult:
    """Download and parse AccurateRip binary data for *ids*."""
    dir_ = f'{ids.ar_id1[-1]}/{ids.ar_id1[-2]}/{ids.ar_id1[-3]}/'
    file_ = f'dBAR-0{ids.num_tracks:02d}-{ids.ar_id1}-{ids.ar_id2}-{ids.freedb_id}.bin'
    url = AR_BASE + dir_ + file_
    try:
        resp = http_get_bytes(url, user_agent=USER_AGENT, timeout=timeout)
        raw = resp.body
    except HttpFetchError as exc:
        if 'refused unsafe URL' in str(exc):
            log.warning('Refusing non-http(s) AccurateRip URL: %s', url)
            return AccurateRipFetchResult(error='refused unsafe AccurateRip URL')
        if 'refused unsafe redirect' in str(exc):
            log.warning('Refusing AccurateRip redirect to unsafe URL')
            return AccurateRipFetchResult(error='refused unsafe AccurateRip redirect')
        if exc.status == 404:
            log.info('Disc not in AccurateRip database: %s', ids.disc_id_string)
            return AccurateRipFetchResult(not_in_db=True)
        if exc.status is not None:
            log.warning('AccurateRip HTTP %s: %s', exc.status, url)
            return AccurateRipFetchResult(error=f'HTTP {exc.status}')
        log.warning('AccurateRip fetch failed: %s', exc)
        return AccurateRipFetchResult(error=str(exc) or 'lookup failed')

    try:
        return AccurateRipFetchResult(database=_parse_dbar(raw, ids))
    except (struct.error, ValueError) as exc:
        log.warning('AccurateRip parse failed: %s', exc)
        return AccurateRipFetchResult(error=f'parse failed: {exc}')


def _parse_dbar(raw: bytes, ids: AccurateRipDiscIds) -> AccurateRipDatabase:
    db = AccurateRipDatabase()
    offset = 0
    expected_tracks = ids.num_tracks

    while offset < len(raw):
        if offset + 13 > len(raw):
            raise ValueError('Truncated AccurateRip header')
        num_tracks, ar1, ar2, _freedb = struct.unpack_from('<BLLL', raw, offset)
        offset += 13
        if num_tracks != expected_tracks:
            raise ValueError(
                f'Unexpected track count in AR header: {num_tracks} != {expected_tracks}'
            )
        if f'{ar1:08x}' != ids.ar_id1 or f'{ar2:08x}' != ids.ar_id2:
            raise ValueError('AccurateRip header disc ID mismatch')

        db.response_count += 1
        for track_i in range(num_tracks):
            if offset + 9 > len(raw):
                raise ValueError('Truncated AccurateRip track entry')
            conf, checksum, checksum_450 = struct.unpack_from('<BLL', raw, offset)
            offset += 9
            track_no = track_i + 1
            if checksum_450:
                db.checksum_450.setdefault(track_no, []).append((checksum_450, conf))
            if conf == 0:
                continue
            db.by_track.setdefault(track_no, []).append((checksum, conf))

    return db


def load_cdda_wav_samples(path: Path) -> memoryview:
    """Load a CDDA WAV as a memoryview of interleaved LE uint32 stereo frames."""
    with wave.open(str(path), 'rb') as wf:
        if wf.getnchannels() != 2 or wf.getsampwidth() != 2 or wf.getframerate() != 44100:
            raise ValueError(
                f'AccurateRip requires 16-bit stereo 44.1 kHz WAV, got '
                f'{wf.getnchannels()}ch {wf.getsampwidth() * 8}bit {wf.getframerate()}Hz'
            )
        raw = wf.readframes(wf.getnframes())
    if len(raw) % 4 != 0:
        raw = raw[: len(raw) - (len(raw) % 4)]
    return memoryview(raw).cast('I')  # unsigned 32-bit LE words


def compute_checksums_samples(
    samples: memoryview,
    track_number: int,
    total_tracks: int,
    *,
    sample_offset: int = 0,
) -> tuple[int, int]:
    """Compute AccurateRip v1/v2 over a sequence of uint32 stereo frames.

    *sample_offset* is the drive read offset in samples (stereo frames).
    Positive offset discards samples from the start (typical for many drives).
    """
    n = len(samples)
    if n < _SKIP_FRAMES * 2:
        raise ValueError('Audio too short for AccurateRip')

    # MulBy starts at 1; the skip window uses 0-based bounds then compares to MulBy.
    check_from = 0
    check_to = n
    if track_number == 1:
        check_from += _SKIP_FRAMES
    if track_number == total_tracks:
        check_to -= _SKIP_FRAMES

    csum_hi = 0
    csum_lo = 0

    # Index into samples with offset: logical sample i (0-based) comes from
    # physical index i + sample_offset; out-of-range → silence (0).
    for i in range(n):
        mul = i + 1
        if mul < check_from or mul > check_to:
            continue
        src = i + sample_offset
        word = samples[src] if 0 <= src < n else 0
        product = int(word) * mul
        csum_hi = (csum_hi + (product >> 32)) & 0xFFFFFFFF
        csum_lo = (csum_lo + (product & 0xFFFFFFFF)) & 0xFFFFFFFF

    v1 = csum_lo
    v2 = (csum_lo + csum_hi) & 0xFFFFFFFF
    return v1, v2


_NATIVE_HELPER = 'ar_offset_scan'
_NATIVE_SHORT_AUDIO = 3
_NATIVE_TIMEOUT_S = 120.0
_native_lock = threading.Lock()
_native_checked = False
_native_path: Path | None = None


def _is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _build_cached_helper(src: Path) -> Path | None:
    cc = shutil.which('cc') or shutil.which('gcc')
    if not cc or not src.is_file():
        return None
    cache = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'ready2rip'
    binary = cache / _NATIVE_HELPER
    scratch = cache / f'{_NATIVE_HELPER}.{os.getpid()}.tmp'
    try:
        if binary.is_file() and binary.stat().st_mtime >= src.stat().st_mtime:
            return binary
        cache.mkdir(parents=True, exist_ok=True)
        cmd = [cc, '-O3', '-o', str(scratch), str(src)]
        subprocess.run(
            cmd, check=True, capture_output=True, timeout=60, env=subprocess_env_for(cmd)
        )
        os.replace(scratch, binary)
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug('Could not build %s: %s', _NATIVE_HELPER, exc)
        try:
            scratch.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    return binary


def _find_native_helper() -> Path | None:
    """Locate the C checksum helper: cached source build, bindir, PATH, local build."""
    package = Path(__file__).resolve().parent
    cached = _build_cached_helper(package / 'native' / f'{_NATIVE_HELPER}.c')
    if cached is not None:
        return cached
    if config.PKGDATADIR:
        installed = Path(config.PKGDATADIR).parent.parent / 'bin' / _NATIVE_HELPER
        if _is_executable(installed):
            return installed
    on_path = shutil.which(_NATIVE_HELPER)
    if on_path:
        return Path(on_path)
    local = package.parent.parent / 'build' / 'src' / _NATIVE_HELPER
    if _is_executable(local):
        return local
    return None


def _native_helper() -> Path | None:
    global _native_checked, _native_path
    with _native_lock:
        if not _native_checked:
            _native_path = _find_native_helper() if sys.byteorder == 'little' else None
            _native_checked = True
        return _native_path


def _disable_native_helper() -> None:
    global _native_path
    with _native_lock:
        _native_path = None


def _native_checksums(
    mode: str,
    source: str,
    track_number: int,
    total_tracks: int,
    sample_offset: int,
    *,
    pcm: bytes | None = None,
) -> tuple[int, int] | None:
    """Run the C helper. ``None`` means the caller should use Python."""
    offset = int(sample_offset)
    if track_number < 0 or total_tracks < 0 or not -(2**31) <= offset < 2**31:
        return None
    helper = _native_helper()
    if helper is None:
        return None
    cmd = [str(helper), mode, source, str(int(track_number)), str(int(total_tracks)), str(offset)]
    try:
        completed = subprocess.run(
            cmd,
            input=pcm,
            stdin=subprocess.DEVNULL if pcm is None else None,
            capture_output=True,
            timeout=_NATIVE_TIMEOUT_S,
            check=False,
            env=subprocess_env_for(cmd),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug('Native AccurateRip checksum failed: %s', exc)
        _disable_native_helper()
        return None
    if completed.returncode == _NATIVE_SHORT_AUDIO:
        raise ValueError('Audio too short for AccurateRip')
    if completed.returncode == 2:
        # An older helper without this mode.
        _disable_native_helper()
        return None
    if completed.returncode != 0:
        log.debug('Native AccurateRip checksum exit %s', completed.returncode)
        return None
    parts = completed.stdout.decode('ascii', 'replace').split()
    if len(parts) != 2 or any(len(part) != 8 for part in parts):
        return None
    try:
        return int(parts[0], 16), int(parts[1], 16)
    except ValueError:
        return None


def compute_checksums_from_wav(
    path: Path,
    track_number: int,
    total_tracks: int,
    *,
    sample_offset: int = 0,
) -> tuple[int, int]:
    """AccurateRip v1/v2 for a WAV file, using the C helper when available."""
    with wave.open(str(path), 'rb') as wf:
        cdda = wf.getnchannels() == 2 and wf.getsampwidth() == 2 and wf.getframerate() == 44100
    if cdda:
        native = _native_checksums(
            '--track-crc', str(path), track_number, total_tracks, sample_offset
        )
        if native is not None:
            return native
    return compute_checksums_samples(
        load_cdda_wav_samples(path), track_number, total_tracks, sample_offset=sample_offset
    )


def compute_checksums_from_pcm(
    pcm: bytes,
    track_number: int,
    total_tracks: int,
    *,
    sample_offset: int = 0,
) -> tuple[int, int]:
    """AccurateRip v1/v2 for raw interleaved PCM, using the C helper when available."""
    raw = pcm[: len(pcm) - (len(pcm) % 4)] if len(pcm) % 4 else pcm
    frames = len(raw) // 4
    if frames >= _SKIP_FRAMES * 2:
        native = _native_checksums(
            '--pcm-crc', str(frames), track_number, total_tracks, sample_offset, pcm=raw
        )
        if native is not None:
            return native
    return compute_checksums_samples(
        memoryview(raw).cast('I'), track_number, total_tracks, sample_offset=sample_offset
    )


# AccurateRip offset-find CRC covers one sector at frame 450 of the track.
FRAME_450 = 450
SAMPLES_PER_SECTOR = 588
SECTOR_450_READ_START = 445
SECTOR_450_READ_END = 456  # exclusive; covers ±2940 samples around sector 450
SECTOR_450_SCAN = 2940


def compute_checksum_450(samples, *, sample_offset: int = 0, window_start_sample: int = 0) -> int:
    """AccurateRip v1 CRC of the sector at frame 450, with a sample shift.

    *samples* is a sequence of uint32 stereo frames. *window_start_sample* is
    the track-relative index of ``samples[0]`` (0 when *samples* is the whole
    track). Multipliers match the AccurateRip track CRC at sector 450.
    """
    n = len(samples)
    crc = 0
    base = FRAME_450 * SAMPLES_PER_SECTOR
    off = int(sample_offset)
    origin = int(window_start_sample)
    for i in range(SAMPLES_PER_SECTOR):
        src = base + i + off - origin
        word = int(samples[src]) if 0 <= src < n else 0
        mul = base + i + 1
        crc = (crc + (word * mul)) & 0xFFFFFFFF
    return crc


def scan_checksum_450_offsets(
    samples,
    targets: set[int],
    *,
    window_start_sample: int = 0,
    scan: int = SECTOR_450_SCAN,
) -> list[int]:
    """Return every sample offset in ``±scan`` whose frame-450 CRC is in *targets*."""
    wanted = {int(t) for t in targets if int(t)}
    if not wanted:
        return []
    hits: list[int] = []
    limit = max(0, int(scan))
    for off in range(-limit, limit + 1):
        crc = compute_checksum_450(
            samples,
            sample_offset=off,
            window_start_sample=window_start_sample,
        )
        if crc in wanted:
            hits.append(off)
    return hits


# Most common AccurateRip drive offsets first (samples), ordered by how often
# they appear in the public drive-offset database / real-world rips.
# Calibration tries these before any wider search.
POPULAR_OFFSETS = (
    # Very common consumer / notebook drives
    6,
    48,
    102,
    667,
    0,
    12,
    18,
    30,
    98,
    116,
    594,
    618,
    676,
    679,
    685,
    691,
    704,
    738,
    784,
    103,
    86,
    87,
    91,
    97,
    99,
    100,
    105,
    108,
    112,
    120,
    126,
    129,
    138,
    150,
    182,
    234,
    258,
    294,
    318,
    366,
    390,
    438,
    462,
    564,
    690,
    696,
    702,
    723,
    739,
    740,
    742,
    772,
    810,
    855,
    984,
    1020,
    1035,
    1104,
    1162,
    1176,
    1194,
    1290,
    1332,
    1380,
    1488,
    1506,
    1548,
    1674,
    24,
    54,
    66,
    72,
    84,
    96,
    # Common negative offsets
    -6,
    -12,
    -24,
    -48,
    -54,
    -72,
    -96,
    -116,
    -147,
    -192,
    -270,
    -376,
    -436,
    -488,
    -540,
    -589,
    -647,
    -667,
    -685,
    -697,
    -738,
    -769,
    -784,
    -889,
    -968,
    -984,
    -992,
    -1044,
    -1164,
    -1303,
    -1473,
)


class AccurateRipVerifier:
    """Fetch DB once, then verify tracks as they are ripped."""

    def __init__(self, sample_offset: int = 0) -> None:
        self.sample_offset = sample_offset
        self._ids: AccurateRipDiscIds | None = None
        self._db: AccurateRipDatabase | None = None
        self._total_tracks = 0
        # Transport/parse failure — verify returns ERROR, not NOT_IN_DB.
        self._fetch_error: str | None = None

    def prepare(self, info: DiscInfo) -> str:
        """Compute IDs and fetch the database. Returns a short status string."""
        self._ids = disc_ids_from_info(info)
        self._total_tracks = info.track_count
        self._db = None
        self._fetch_error = None
        if self._ids is None:
            self._fetch_error = 'could not compute disc IDs'
            return 'AccurateRip: could not compute disc IDs'
        fetched = fetch_database(self._ids)
        if fetched.error:
            self._fetch_error = fetched.error
            return f'AccurateRip: lookup failed ({fetched.error}) [{self._ids.disc_id_string}]'
        if fetched.not_in_db or fetched.database is None:
            return f'AccurateRip: disc not in database ({self._ids.disc_id_string})'
        self._db = fetched.database
        return f'AccurateRip: {self._db.response_count} response(s) for {self._ids.disc_id_string}'

    def set_total_tracks(self, total: int) -> None:
        """Override disc track count used for first/last AR sample skip rules."""
        if total > 0:
            self._total_tracks = total

    @property
    def fetch_error(self) -> str | None:
        """Transport/parse failure from :meth:`prepare`, if any."""
        return self._fetch_error

    @property
    def disc_in_database(self) -> bool:
        """True when :meth:`prepare` stored a database for this disc."""
        return self._db is not None and not self._fetch_error

    def verify_wav(self, path: Path, track_number: int) -> AccurateRipResult:
        try:
            with wave.open(str(path), 'rb') as wf:
                cdda = (
                    wf.getnchannels() == 2 and wf.getsampwidth() == 2 and wf.getframerate() == 44100
                )
            if not cdda:
                load_cdda_wav_samples(path)
        except Exception as exc:
            log.warning('AccurateRip CRC failed for track %s: %s', track_number, exc)
            return AccurateRipResult(
                track_number=track_number,
                confidence=AccurateRipConfidence.ERROR,
                message=f'CRC error: {exc}',
            )
        return self._verify(
            track_number,
            lambda: compute_checksums_from_wav(
                path, track_number, self._total_tracks, sample_offset=self.sample_offset
            ),
        )

    def verify_pcm(self, pcm: bytes, track_number: int) -> AccurateRipResult:
        """Verify from raw interleaved LE PCM (same layout as ``load_cdda_pcm``)."""
        return self._verify(
            track_number,
            lambda: compute_checksums_from_pcm(
                pcm, track_number, self._total_tracks, sample_offset=self.sample_offset
            ),
        )

    def verify_samples(self, samples: memoryview, track_number: int) -> AccurateRipResult:
        return self._verify(
            track_number,
            lambda: compute_checksums_samples(
                samples,
                track_number,
                self._total_tracks,
                sample_offset=self.sample_offset,
            ),
        )

    def _verify(
        self, track_number: int, checksums: Callable[[], tuple[int, int]]
    ) -> AccurateRipResult:
        if self._fetch_error:
            return AccurateRipResult(
                track_number=track_number,
                confidence=AccurateRipConfidence.ERROR,
                message=f'AccurateRip lookup failed: {self._fetch_error}',
            )
        if self._db is None:
            return AccurateRipResult(
                track_number=track_number,
                confidence=AccurateRipConfidence.NOT_IN_DB,
                message='Track not in AccurateRip database',
            )
        try:
            v1, v2 = checksums()
        except Exception as exc:
            log.warning('AccurateRip CRC failed for track %s: %s', track_number, exc)
            return AccurateRipResult(
                track_number=track_number,
                confidence=AccurateRipConfidence.ERROR,
                message=f'CRC error: {exc}',
            )
        result = self._db.best_match(track_number, v1, v2)
        if result.confidence == AccurateRipConfidence.MISMATCH and self.sample_offset == 0:
            result.message = (
                f'{result.message} · try Detect sample offset in Preferences → Ripping '
                f'(accuraterip.com/driveoffsets.htm)'
            )
        return result
