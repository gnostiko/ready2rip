# SPDX-License-Identifier: GPL-3.0-or-later
"""AccurateRip DriveOffsets.bin parsing and vendor/model lookup."""

from __future__ import annotations

import struct

from ready2rip.drive_offsets import (
    lookup_listed_offset,
    parse_drive_offsets,
    reset_drive_offsets_cache,
)
from ready2rip.http_util import HttpResponse


def _record(offset: int, text: str) -> bytes:
    payload = text.encode('ascii')[:32].ljust(32, b'\x00')
    return struct.pack('<h', offset) + payload + (b'\x00' * 35)


def test_parse_drive_offsets_vendor_model_and_missing_vendor() -> None:
    raw = b''.join(
        [
            _record(6, 'ASUS     - BW-16D1HT'),
            _record(-12, '- GENERIC DVD'),
            _record(48, 'PIONEER  - BD-RW BDR-209'),
        ]
    )
    table = parse_drive_offsets(raw)
    assert table[('ASUS', 'BW-16D1HT')] == 6
    assert table[('', 'GENERIC DVD')] == -12
    assert lookup_listed_offset('asus', 'bw-16d1ht', table) == 6
    assert lookup_listed_offset('PIONEER', 'BD-RW  BDR-209', table) == 48
    assert lookup_listed_offset('OTHER', 'MISSING', table) is None


def test_parse_skips_short_and_out_of_range_blocks() -> None:
    raw = _record(6, 'ASUS     - BW-16D1HT') + b'\x00\x01'
    table = parse_drive_offsets(raw)
    assert table[('ASUS', 'BW-16D1HT')] == 6
    wild = parse_drive_offsets(_record(4000, 'ASUS     - BW-16D1HT'))
    assert wild == {}


def test_garbage_download_is_not_cached_and_empty_cache_is_refetched(tmp_path, monkeypatch) -> None:
    from ready2rip import drive_offsets

    cache = tmp_path / 'DriveOffsets.bin'
    monkeypatch.setattr(drive_offsets, 'cache_path', lambda: cache)
    reset_drive_offsets_cache()

    garbage = b'<html>' + (b'x' * 80)
    assert len(garbage) >= 69
    monkeypatch.setattr(
        drive_offsets,
        'http_get_bytes',
        lambda *_args, **_kwargs: HttpResponse(body=garbage, final_url='http://example.test'),
    )
    assert drive_offsets.load_drive_offsets(download=True) == {}
    assert not cache.exists()

    cache.write_bytes(garbage)
    reset_drive_offsets_cache()
    valid = _record(6, 'ASUS     - BW-16D1HT')
    calls = {'n': 0}

    def fake_get(*_args, **_kwargs):
        calls['n'] += 1
        return HttpResponse(body=valid, final_url='http://example.test')

    monkeypatch.setattr(drive_offsets, 'http_get_bytes', fake_get)
    table = drive_offsets.load_drive_offsets(download=True)
    assert calls['n'] == 1
    assert table[('ASUS', 'BW-16D1HT')] == 6
    assert cache.read_bytes() == valid
    reset_drive_offsets_cache()
