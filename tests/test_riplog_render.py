# SPDX-License-Identifier: GPL-3.0-or-later
"""Rip log header / multi-output / hygiene render coverage."""

from __future__ import annotations

from pathlib import Path

from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult
from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.metadata.models import AlbumMetadata
from ready2rip.rip.riplog import RipLog, TrackLogEntry


def _disc() -> DiscInfo:
    return DiscInfo(
        device='/dev/sr0',
        freedb_id='aabbccdd',
        tracks=[
            TrackInfo(number=1, start_sector=0, length_sectors=1000, pregap_sectors=150),
            TrackInfo(number=2, start_sector=1000, length_sectors=2000, pregap_sectors=0),
        ],
        pregap_source='read-toc',
    )


def test_riplog_header_ids_gaps_and_timezone() -> None:
    log = RipLog()
    log.device = '/dev/sr0'
    log.drive_model = 'HL-DT-ST BD-RE'
    log.freedb_id = 'aabbccdd'
    log.musicbrainz_discid = 'Xx.discId.example'
    log.accuraterip_disc_id = '002-00112233-44556677-aabbccdd'
    log.disc = _disc()
    log.album = AlbumMetadata(title='Demo', artist='Artist', date='2020')
    log.finish()
    text = log.render()
    assert 'Drive: /dev/sr0 (HL-DT-ST BD-RE)' in text
    assert 'FreeDB aabbccdd' in text
    assert 'MB disc Xx.discId.example' in text
    assert 'AccurateRip 002-00112233-44556677-aabbccdd' in text
    assert 'Gaps: read-toc · 1 track(s) with INDEX 00' in text
    # Timezone offset present on the banner line.
    first = text.splitlines()[0]
    assert '+' in first or first.rstrip().endswith('00') or ' -' in first
    assert 'End of status report' in text
    assert '==== Log checksum ' in text


def test_riplog_also_encode_and_copy_status() -> None:
    log = RipLog()
    entry = TrackLogEntry(number=1, title='Song')
    entry.output_path = Path('/music/Album/01 - Song.flac')
    entry.filename = '01 - Song.flac'
    entry.extra_outputs = [Path('/music/Album/mp3/01 - Song.mp3')]
    entry.copy_crc = 'deadbeef'
    entry.status = 'OK'
    entry.had_errors = False
    log.tracks.append(entry)
    log.set_outcome(secure_ok=True, db_verified=True, archival_ok=True)
    log.finish()
    text = log.render()
    assert 'Filename /music/Album/01 - Song.flac' in text
    assert 'Also     /music/Album/mp3/01 - Song.mp3' in text
    assert 'Audio CRC DEADBEEF (single-pass)' in text
    assert 'Copy OK' in text
    assert 'Encoded by (ripper)' in text
    assert 'Encoder (codec) yes' in text


def test_riplog_image_block_and_track_source() -> None:
    log = RipLog()
    log.image_path = Path('/music/Album/Album.flac')
    log.image_extract_mode = 'secure (test & copy)'
    log.image_test_crc = '11111111'
    log.image_copy_crc = '11111111'
    log.image_crc_matched = True
    entry = TrackLogEntry(number=1, title='One')
    entry.extract_mode = 'secure (copy image)'
    entry.accuraterip = AccurateRipResult(
        1,
        AccurateRipConfidence.MATCH,
        confidence_count=3,
        message='AccurateRip v2 match',
    )
    log.tracks.append(entry)
    log.verify_accuraterip = True
    log.finish()
    text = log.render()
    assert 'Disc image' in text
    assert 'Filename /music/Album/Album.flac' in text
    assert 'Extract  secure (test & copy)' in text
    assert 'Test CRC 11111111' in text
    assert 'CRCs matched' in text
    assert 'Source   disc image (Album.flac)' in text
    assert 'AccurateRip' in text or 'accurately' in text.lower()


def test_riplog_suppresses_ar_missing_on_skip_and_wires_history() -> None:
    log = RipLog()
    log.verify_accuraterip = True
    skipped = TrackLogEntry(number=1)
    skipped.status = 'skipped (exists, unverified)'
    skipped.extract_mode = 'secure'
    log.tracks.append(skipped)
    raw = TrackLogEntry(number=2)
    raw.extract_mode = 'raw (data)'
    raw.status = 'OK'
    log.tracks.append(raw)
    log.history.append('Track 3: secure pass superseded by burst (-Z) recovery')
    log.finish()
    text = log.render()
    assert 'AccurateRip result missing' not in text
    assert 'Session history:' in text
    assert 'superseded by burst' in text


def test_riplog_finished_with_errors_normalized() -> None:
    log = RipLog()
    entry = TrackLogEntry(number=1)
    entry.status = 'OK'
    entry.had_errors = True
    log.tracks.append(entry)
    log.finish()
    text = log.render()
    assert 'Copy finished with errors' in text
