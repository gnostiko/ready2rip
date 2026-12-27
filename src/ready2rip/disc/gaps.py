# SPDX-License-Identifier: GPL-3.0-or-later
"""INDEX 00 pregap detection by Q-subchannel binary search."""

from __future__ import annotations

import logging

from ready2rip.disc.mmc import MmcDevice
from ready2rip.disc.probe import (
    DataTrackInfo,
    DiscInfo,
    TrackInfo,
    apply_track1_toc_pregap,
)

log = logging.getLogger(__name__)

_Q_RETRIES = 3
# Some drives report the previous track's Q index for 1–2 frames after a boundary.
_BOUNDARY_LAG_SECTORS = 3


def enrich_pregaps(device: str, disc: DiscInfo) -> str:
    """Fill INDEX 00 lengths on *disc* tracks. Returns a short source label.

    Binary-searches the Q subchannel. Track 1 always keeps the TOC pause
    (``start_sector``). Data tracks that follow the last audio track get a
    Q-subchannel pregap, or the TOC session-boundary gap when Q is unusable.
    Detection failure is non-fatal: existing TOC track-1 pregap is kept.
    """
    if not disc.tracks:
        disc.pregap_source = 'none'
        return disc.pregap_source

    apply_track1_toc_pregap(disc)

    scanned = _pregaps_from_q(device, disc)
    _apply_data_toc_pregaps(disc)
    if scanned or any(d.pregap_sectors for d in disc.data_tracks):
        disc.pregap_source = 'q-subchannel' if scanned else 'toc-session'
        log.info('Pregaps from %s (%d audio tracks)', disc.pregap_source, len(disc.tracks))
        return disc.pregap_source

    disc.pregap_source = 'toc-track1' if disc.tracks[0].pregap_sectors else 'none'
    return disc.pregap_source


def _pregaps_from_q(device: str, disc: DiscInfo) -> bool:
    """Binary-search Q INDEX 00 for audio tracks 2+ and a following data track."""
    tracks = list(disc.tracks)
    data_tracks = list(disc.data_tracks)
    if len(tracks) < 2 and not data_tracks:
        return False
    try:
        mmc = MmcDevice(device)
    except OSError as exc:
        log.debug('Q-pregap open %s failed: %s', device, exc)
        return False
    changed = False
    try:
        updated: list[TrackInfo] = [tracks[0]]
        for i in range(1, len(tracks)):
            prev = tracks[i - 1]
            cur = tracks[i]
            pregap = _first_index00_length(mmc, int(prev.start_sector), int(cur.start_sector))
            if pregap != cur.pregap_sectors:
                cur = TrackInfo(
                    number=cur.number,
                    start_sector=cur.start_sector,
                    length_sectors=cur.length_sectors,
                    pregap_sectors=pregap,
                    pre_emphasis=cur.pre_emphasis,
                )
                changed = True
            updated.append(cur)
        disc.tracks = updated

        if data_tracks and tracks:
            last_audio = disc.tracks[-1]
            new_data: list[DataTrackInfo] = []
            for data in data_tracks:
                pregap = data.pregap_sectors
                if data.start_sector > last_audio.start_sector and data.number > last_audio.number:
                    found = _first_index00_length(
                        mmc,
                        int(last_audio.start_sector),
                        int(data.start_sector),
                    )
                    if found:
                        pregap = found
                if pregap != data.pregap_sectors:
                    changed = True
                new_data.append(
                    DataTrackInfo(
                        number=data.number,
                        start_sector=data.start_sector,
                        length_sectors=data.length_sectors,
                        mode=data.mode,
                        session=data.session,
                        pregap_sectors=max(0, pregap),
                    )
                )
            disc.data_tracks = new_data
    finally:
        mmc.close()
    audio_gap = any(t.pregap_sectors for t in disc.tracks[1:])
    data_gap = any(d.pregap_sectors for d in disc.data_tracks)
    return changed or audio_gap or data_gap


def _apply_data_toc_pregaps(disc: DiscInfo) -> None:
    """Fill a missing data-track pregap from the TOC session boundary."""
    if not disc.tracks or not disc.data_tracks:
        return
    last_audio = disc.tracks[-1]
    audio_end = int(last_audio.start_sector) + int(last_audio.length_sectors)
    updated: list[DataTrackInfo] = []
    for data in disc.data_tracks:
        pregap = int(data.pregap_sectors or 0)
        if pregap <= 0 and data.number > last_audio.number and int(data.start_sector) > audio_end:
            pregap = int(data.start_sector) - audio_end
        updated.append(
            DataTrackInfo(
                number=data.number,
                start_sector=data.start_sector,
                length_sectors=data.length_sectors,
                mode=data.mode,
                session=data.session,
                pregap_sectors=max(0, pregap),
            )
        )
    disc.data_tracks = updated


def _first_index00_length(mmc: MmcDevice, lo: int, hi: int) -> int:
    """Sectors of INDEX 00 ending at *hi* (exclusive INDEX 01)."""
    if hi <= lo:
        return 0
    if not _boundary_has_index00(mmc, lo, hi):
        return 0
    left, right = lo, hi - 1
    first0 = hi - 1
    while left <= right:
        mid = (left + right) // 2
        q = _q_index(mmc, mid)
        if q is None:
            # Don't treat a failed Q read as INDEX 01 — nudge past mid.
            left = mid + 1
            continue
        if q == 0:
            first0 = mid
            right = mid - 1
        else:
            left = mid + 1
    return max(0, hi - first0)


def _boundary_has_index00(mmc: MmcDevice, lo: int, hi: int) -> bool:
    """True when Q reports INDEX 00 in the last few sectors before *hi*."""
    for back in range(1, _BOUNDARY_LAG_SECTORS + 1):
        lba = hi - back
        if lba < lo:
            break
        if _q_index(mmc, lba) == 0:
            return True
    return False


def _q_index(mmc: MmcDevice, lba: int) -> int | None:
    last: int | None = None
    for _ in range(_Q_RETRIES):
        last = mmc.read_q_index(lba)
        if last is not None:
            return last
    return last
