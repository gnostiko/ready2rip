# SPDX-License-Identifier: GPL-3.0-or-later
"""Runtime AccurateRip DriveOffsets.bin download, cache, and lookup."""

from __future__ import annotations

import logging
import os
import struct
import tempfile
from pathlib import Path

from ready2rip.disc.enumerate import normalize_identity_part
from ready2rip.http_util import HttpFetchError, http_get_bytes

log = logging.getLogger(__name__)

DRIVE_OFFSETS_URL = 'http://accuraterip.com/accuraterip/DriveOffsets.bin'
# First-launch fetch budget. Offline starts must not wait on the default HTTP timeout.
DRIVE_OFFSETS_FETCH_TIMEOUT_SEC = 8.0
_BLOCK_SIZE = 69
_OFFSET_MIN = -2940
_OFFSET_MAX = 2940

# In-process cache of parsed (vendor, model) → offset.
_PARSED: dict[tuple[str, str], int] | None = None


def cache_path() -> Path:
    cache = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'ready2rip'
    return cache / 'DriveOffsets.bin'


def parse_drive_offsets(raw: bytes) -> dict[tuple[str, str], int]:
    """Parse AccurateRip DriveOffsets.bin into ``{(vendor, model): offset}``.

    Each record is 69 bytes: little-endian int16 offset, 32-byte vendor/model
    string (``VENDOR - MODEL`` or ``- MODEL``), then unused padding.
    """
    out: dict[tuple[str, str], int] = {}
    if not raw:
        return out
    n = len(raw) // _BLOCK_SIZE
    for i in range(n):
        chunk = raw[i * _BLOCK_SIZE : (i + 1) * _BLOCK_SIZE]
        offset = struct.unpack_from('<h', chunk, 0)[0]
        try:
            text = chunk[2:34].decode('ascii', errors='replace')
        except Exception:
            continue
        text = text.replace('\x00', ' ').strip()
        if not text:
            continue
        vendor, model = _split_vendor_model(text)
        vendor_n = normalize_identity_part(vendor)
        model_n = normalize_identity_part(model)
        if not model_n:
            continue
        if offset < _OFFSET_MIN or offset > _OFFSET_MAX:
            continue
        out[(vendor_n, model_n)] = int(offset)
    return out


def _split_vendor_model(text: str) -> tuple[str, str]:
    value = text.strip()
    if value.startswith('- '):
        return '', value[2:].strip()
    if ' - ' in value:
        vendor, model = value.split(' - ', 1)
        return vendor.strip(), model.strip()
    parts = value.split(None, 1)
    if len(parts) == 2:
        return parts[0], parts[1]
    return '', value


def lookup_listed_offset(
    vendor: str,
    model: str,
    table: dict[tuple[str, str], int] | None = None,
    *,
    download: bool = True,
) -> int | None:
    """Match a drive by normalized vendor + model."""
    data = table if table is not None else load_drive_offsets(download=download)
    if not data:
        return None
    v = normalize_identity_part(vendor)
    m = normalize_identity_part(model)
    if (v, m) in data:
        return data[(v, m)]
    # Some listings omit vendor or glue it into the model.
    if m and ('', m) in data:
        return data[('', m)]
    glued = normalize_identity_part(f'{vendor} {model}')
    if glued:
        for (lv, lm), offset in data.items():
            listed = normalize_identity_part(f'{lv} {lm}')
            if listed == glued or lm == glued:
                return offset
    return None


def drive_offsets_cache_ready() -> bool:
    """True when the on-disk cache parses to at least one drive offset."""
    path = cache_path()
    if not path.is_file():
        return False
    try:
        raw = path.read_bytes()
    except OSError as exc:
        log.debug('Could not read cached DriveOffsets.bin: %s', exc)
        return False
    return bool(parse_drive_offsets(raw))


def reset_drive_offsets_cache() -> None:
    """Drop the in-process parsed table (tests)."""
    global _PARSED
    _PARSED = None


def load_drive_offsets(
    *,
    download: bool = True,
    timeout: float = 20.0,
) -> dict[tuple[str, str], int]:
    """Return the cached offset table, downloading DriveOffsets.bin if needed."""
    global _PARSED
    if _PARSED is not None:
        return _PARSED
    path = cache_path()
    raw = b''
    if path.is_file():
        try:
            raw = path.read_bytes()
        except OSError as exc:
            log.debug('Could not read cached DriveOffsets.bin: %s', exc)
    parsed = parse_drive_offsets(raw) if raw else {}
    # A non-empty file can still be HTML or a truncated download. Re-fetch
    # when the cache does not parse to any offsets.
    if not parsed and download:
        raw = _download_drive_offsets(path, timeout=timeout)
        parsed = parse_drive_offsets(raw) if raw else {}
    if parsed:
        _PARSED = parsed
    return parsed


def _download_drive_offsets(path: Path, *, timeout: float = 20.0) -> bytes:
    try:
        resp = http_get_bytes(DRIVE_OFFSETS_URL, timeout=timeout, max_bytes=2 * 1024 * 1024)
    except HttpFetchError as exc:
        log.info('DriveOffsets.bin download failed: %s', exc)
        return b''
    except Exception as exc:
        log.info('DriveOffsets.bin download failed: %s', exc)
        return b''
    raw = resp.body or b''
    if not parse_drive_offsets(raw):
        log.info('DriveOffsets.bin download was not a usable offset table')
        return b''
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix='.DriveOffsets.', suffix='.tmp', dir=path.parent)
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OSError as exc:
        log.debug('Could not cache DriveOffsets.bin: %s', exc)
    return raw
