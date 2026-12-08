# SPDX-License-Identifier: GPL-3.0-or-later
"""iTunes-style gapless tag (``iTunSMPB``) for AAC in MP4/M4A.

ffmpeg's native AAC encoder signals priming (encoder delay) and end padding
with the ISO edit list (``elst``) plus per-sample discard side data. Apple
players, ExoPlayer and others also read the legacy iTunes freeform item
``----:com.apple.iTunes:iTunSMPB``. This module derives that tag from the
encoded file itself:

* priming = edit-list ``media_time`` (1024 for ffmpeg's native AAC; whatever
  the file says for other encoders),
* valid samples = edit-list segment duration, converted from the movie
  timescale to the media (sample-rate) timescale,
* total decoded samples = AAC access units (``stsz`` sample count) × the AAC
  frame length (the largest ``stts`` sample delta),
* padding = total − priming − valid.

Nothing is hardcoded per encoder version: ffmpeg < 9.1 shortens the last
``stts`` entry by the end padding while 9.1 keeps it at 1024 and stores the
padding as packet side data, but both write one access unit per 1024-sample
frame, so the access-unit count gives the full decoded length either way.
"""

from __future__ import annotations

import logging
import struct
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

ITUNSMPB_KEY = '----:com.apple.iTunes:iTunSMPB'


class Mp4GaplessError(ValueError):
    """The MP4 structure needed for gapless info is missing or inconsistent."""


@dataclass(frozen=True)
class Mp4GaplessInfo:
    """Gapless facts read from one MP4 audio track."""

    codec: str  # sample-entry fourcc, e.g. 'mp4a' (AAC) or 'alac'
    priming: int  # samples to drop at the start (edit-list media_time)
    valid: int  # playable samples (edit-list segment duration)
    total: int  # decoded samples including priming and padding
    movie_timescale: int
    media_timescale: int

    @property
    def padding(self) -> int:
        return self.total - self.priming - self.valid

    @property
    def is_aac(self) -> bool:
        return self.codec == 'mp4a'

    def itunsmpb(self) -> str:
        """Standard 12-field iTunSMPB text (leading space, Apple/qaac layout)."""
        return (
            f' 00000000 {self.priming:08X} {self.padding:08X} {self.valid:016X}' + ' 00000000' * 8
        )


def _boxes(data: bytes, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        size, typ = struct.unpack_from('>I4s', data, pos)
        header = 8
        if size == 1:
            if pos + 16 > end:
                raise Mp4GaplessError('truncated 64-bit box header')
            size = struct.unpack_from('>Q', data, pos + 8)[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            raise Mp4GaplessError(f'bad box size for {typ!r}')
        yield typ, pos + header, pos + size
        pos += size


def _children(data: bytes, start: int, end: int, typ: bytes) -> list[tuple[int, int]]:
    return [(b0, b1) for t, b0, b1 in _boxes(data, start, end) if t == typ]


def _top_level_moov(path: Path) -> bytes:
    """Read only the ``moov`` box (seek past ``mdat``; handles moov at either end)."""
    with path.open('rb') as fh:
        fh.seek(0, 2)
        file_size = fh.tell()
        pos = 0
        while pos + 8 <= file_size:
            fh.seek(pos)
            head = fh.read(16)
            if len(head) < 8:
                break
            size, typ = struct.unpack_from('>I4s', head, 0)
            header = 8
            if size == 1:
                if len(head) < 16:
                    break
                size = struct.unpack_from('>Q', head, 8)[0]
                header = 16
            elif size == 0:
                size = file_size - pos
            if size < header:
                raise Mp4GaplessError('bad top-level box size')
            if typ == b'moov':
                fh.seek(pos + header)
                return fh.read(size - header)
            pos += size
    raise Mp4GaplessError('no moov box')


def _fullbox_version(data: bytes, start: int) -> int:
    return data[start]


def _parse_mvhd(data: bytes, start: int) -> int:
    if _fullbox_version(data, start) == 1:
        return struct.unpack_from('>I', data, start + 4 + 16)[0]
    return struct.unpack_from('>I', data, start + 4 + 8)[0]


def _parse_mdhd(data: bytes, start: int) -> tuple[int, int]:
    if _fullbox_version(data, start) == 1:
        return struct.unpack_from('>IQ', data, start + 4 + 16)
    return struct.unpack_from('>II', data, start + 4 + 8)


def _parse_elst(data: bytes, start: int) -> list[tuple[int, int, int]]:
    version = _fullbox_version(data, start)
    count = struct.unpack_from('>I', data, start + 4)[0]
    pos = start + 8
    entries = []
    for _ in range(count):
        if version == 1:
            seg, media_time = struct.unpack_from('>Qq', data, pos)
            pos += 16
        else:
            seg, media_time = struct.unpack_from('>Ii', data, pos)
            pos += 8
        rate_int, rate_frac = struct.unpack_from('>hh', data, pos)
        pos += 4
        entries.append((seg, media_time, (rate_int << 16) | (rate_frac & 0xFFFF)))
    return entries


def _parse_stts(data: bytes, start: int) -> list[tuple[int, int]]:
    count = struct.unpack_from('>I', data, start + 4)[0]
    return [struct.unpack_from('>II', data, start + 8 + 8 * i) for i in range(count)]


def _parse_stsz_count(data: bytes, start: int) -> int:
    return struct.unpack_from('>I', data, start + 8)[0]


def _is_sound_track(data: bytes, trak: tuple[int, int]) -> bool:
    for mdia0, mdia1 in _children(data, *trak, b'mdia'):
        for h0, _h1 in _children(data, mdia0, mdia1, b'hdlr'):
            # fullbox(4) + pre_defined(4) + handler_type(4)
            if data[h0 + 8 : h0 + 12] == b'soun':
                return True
    return False


def read_mp4_gapless_info(path: Path) -> Mp4GaplessInfo:
    """Read priming / valid / total sample counts from an MP4/M4A audio track.

    Raises :class:`Mp4GaplessError` when the file lacks a usable edit list or
    sample tables, or when the numbers are inconsistent.
    """
    moov = _top_level_moov(Path(path))
    try:
        return _read_from_moov(moov)
    except (struct.error, IndexError) as exc:
        raise Mp4GaplessError(f'truncated MP4 metadata: {exc}') from exc


def _read_from_moov(moov: bytes) -> Mp4GaplessInfo:
    mvhds = _children(moov, 0, len(moov), b'mvhd')
    if not mvhds:
        raise Mp4GaplessError('no mvhd box')
    movie_ts = _parse_mvhd(moov, mvhds[0][0])
    if movie_ts <= 0:
        raise Mp4GaplessError('invalid movie timescale')

    tracks = [t for t in _children(moov, 0, len(moov), b'trak') if _is_sound_track(moov, t)]
    if len(tracks) != 1:
        raise Mp4GaplessError(f'expected one audio track, found {len(tracks)}')
    trak = tracks[0]

    mdia = _children(moov, *trak, b'mdia')
    if not mdia:
        raise Mp4GaplessError('no mdia box')
    mdhds = _children(moov, *mdia[0], b'mdhd')
    if not mdhds:
        raise Mp4GaplessError('no mdhd box')
    media_ts, _media_dur = _parse_mdhd(moov, mdhds[0][0])
    if media_ts <= 0:
        raise Mp4GaplessError('invalid media timescale')

    minf = _children(moov, *mdia[0], b'minf')
    stbl = _children(moov, *minf[0], b'stbl') if minf else []
    if not stbl:
        raise Mp4GaplessError('no stbl box')
    stbl0 = stbl[0]

    stsd = _children(moov, *stbl0, b'stsd')
    if not stsd:
        raise Mp4GaplessError('no stsd box')
    entries = list(_boxes(moov, stsd[0][0] + 8, stsd[0][1]))
    if not entries:
        raise Mp4GaplessError('empty stsd box')
    codec = entries[0][0].decode('latin1')

    # Edit list: exactly one media edit (media_time >= 0) at normal rate.
    edts = _children(moov, *trak, b'edts')
    elst = _children(moov, *edts[0], b'elst') if edts else []
    if not elst:
        raise Mp4GaplessError('no edit list')
    edits = _parse_elst(moov, elst[0][0])
    media_edits = [e for e in edits if e[1] >= 0]
    if len(media_edits) != 1 or len(edits) != 1:
        raise Mp4GaplessError(f'unsupported edit list with {len(edits)} entries')
    seg, media_time, rate = media_edits[0]
    if rate != 0x00010000:
        raise Mp4GaplessError('edit list media rate is not 1.0')
    scaled = seg * media_ts
    if scaled % movie_ts != 0:
        raise Mp4GaplessError(
            f'edit-list duration {seg}/{movie_ts}s is not a whole number of samples'
        )
    valid = scaled // movie_ts
    priming = media_time

    stts = _children(moov, *stbl0, b'stts')
    stsz = _children(moov, *stbl0, b'stsz')
    if not stts or not stsz:
        raise Mp4GaplessError('missing stts/stsz sample tables')
    stts_entries = _parse_stts(moov, stts[0][0])
    sample_count = _parse_stsz_count(moov, stsz[0][0])
    if not stts_entries or sample_count <= 0:
        raise Mp4GaplessError('empty sample tables')
    if sum(c for c, _d in stts_entries) != sample_count:
        raise Mp4GaplessError('stts and stsz sample counts differ')
    frame_len = max(d for _c, d in stts_entries)
    total = sample_count * frame_len

    if valid <= 0:
        raise Mp4GaplessError('edit list has zero playable samples')
    if priming + valid > total:
        raise Mp4GaplessError(f'priming {priming} + valid {valid} exceeds decoded total {total}')
    return Mp4GaplessInfo(
        codec=codec,
        priming=priming,
        valid=valid,
        total=total,
        movie_timescale=movie_ts,
        media_timescale=media_ts,
    )


def write_aac_itunsmpb(path: Path) -> str | None:
    """Write ``iTunSMPB`` on an AAC ``.m4a`` from its own edit list / sample tables.

    Returns the tag text written, or ``None`` when the file is not AAC or the
    gapless info cannot be read reliably (a warning is logged in that case).
    Idempotent: the freeform item is replaced, never duplicated.
    """
    path = Path(path)
    try:
        info = read_mp4_gapless_info(path)
    except (Mp4GaplessError, OSError) as exc:
        log.warning('Skipping iTunSMPB for %s: %s', path.name, exc)
        return None
    if not info.is_aac:
        return None
    value = info.itunsmpb()
    try:
        from mutagen.mp4 import MP4, MP4FreeForm

        audio = MP4(path)
        codec = str(getattr(audio.info, 'codec', '') or '')
        if not codec.startswith('mp4a.40.2'):
            # HE-AAC / xHE-AAC carry extra SBR delay; only AAC-LC is handled.
            log.debug('Skipping iTunSMPB for %s: codec %s', path.name, codec)
            return None
        current = audio.get(ITUNSMPB_KEY)
        if current is not None and len(current) == 1 and bytes(current[0]) == value.encode():
            return value
        audio[ITUNSMPB_KEY] = [MP4FreeForm(value.encode('ascii'))]
        audio.save()
    except Exception as exc:  # mutagen raises its own error hierarchy
        log.warning('Could not write iTunSMPB for %s: %s', path.name, exc)
        return None
    return value
