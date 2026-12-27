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
        pregap_source='q-subchannel',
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
    assert 'Gaps: append to previous track · q-subchannel · 1 track(s) with INDEX 00' in text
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
    log.log_directory = Path('/music/Album')
    log.set_outcome(secure_ok=True, db_verified=True, archival_ok=True)
    log.finish()
    text = log.render()
    assert 'Filename 01 - Song.flac' in text
    assert 'Also     mp3/01 - Song.mp3' in text
    assert '/music/Album/01 - Song.flac' not in text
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
    log.log_directory = Path('/music/Album')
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
    assert 'Filename Album.flac' in text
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


def test_riplog_notes_pre_emphasis_only_when_present() -> None:
    clean = RipLog()
    clean.disc = _disc()
    clean.tracks.append(TrackLogEntry(number=1, title='One'))
    clean.tracks.append(TrackLogEntry(number=2, title='Two'))
    clean.finish()
    clean_text = clean.render()
    assert 'Pre-emphasis' not in clean_text

    log = RipLog()
    log.disc = DiscInfo(
        device='/dev/sr0',
        tracks=[
            TrackInfo(number=1, start_sector=0, length_sectors=1000, pre_emphasis=False),
            TrackInfo(number=2, start_sector=1000, length_sectors=2000, pre_emphasis=True),
        ],
    )
    log.tracks.append(TrackLogEntry(number=1, title='One'))
    log.tracks.append(TrackLogEntry(number=2, title='Two'))
    log.finish()
    text = log.render()
    track1, track2 = text.split('Track  2', 1)
    assert 'Pre-emphasis' not in track1
    assert 'Pre-emphasis' in track2


def test_riplog_catalog_isrc_elapsed_and_read_flags() -> None:
    from datetime import timedelta

    from ready2rip.metadata.models import TrackMetadata

    log = RipLog()
    log.started_at = log.started_at.replace(microsecond=0)
    log.finished_at = log.started_at + timedelta(minutes=4, seconds=18)
    log.album = AlbumMetadata(
        title='Demo',
        artist='Artist',
        barcode='0123456789012',
        tracks=[TrackMetadata(number=1, title='One', isrc='USRC17607839')],
    )
    log.read_binary = '/usr/bin/cd-paranoia'
    log.read_binary_version = '10.2'
    log.sample_offset = 6
    log.offset_configured = True
    log.force_overread = True
    log.tracks.append(TrackLogEntry(number=1, title='One'))
    text = log.render()
    assert text.startswith('Ready to Rip ')
    assert '(4m 18s)' in text.splitlines()[0]
    assert 'Catalog: 0123456789012' in text
    assert 'ISRC USRC17607839' in text
    assert 'Read: cd-paranoia 10.2 ' in text
    assert '--force-overread' in text
    assert '-m 30' in text
    assert '-O 6' in text
    assert 'retries add -S 8, 4' in text
    assert 'salvage failed tracks' not in text

    log.burst_fallback = True
    assert 'salvage failed tracks' in log.render()


def test_riplog_relative_filename_falls_back_on_other_root() -> None:
    log = RipLog()
    log.log_directory = Path('/music/Album')
    entry = TrackLogEntry(number=1)
    entry.output_path = Path('/music/Album/01.flac')
    entry.extra_outputs = [Path('/other/copy/01.mp3')]
    log.tracks.append(entry)
    text = '\n'.join(log._render_track(entry))
    assert 'Filename 01.flac' in text
    assert 'Also     ../../other/copy/01.mp3' in text
    assert 'Also     /other/copy/01.mp3' not in text


def test_analyze_wav_for_log_reads_in_chunks(tmp_path) -> None:
    import wave
    import zlib

    from ready2rip.rip.riplog import _PCM_CHUNK_FRAMES, analyze_wav_for_log

    path = tmp_path / 'tone.wav'
    frames = _PCM_CHUNK_FRAMES + 32
    pcm = bytearray()
    for i in range(frames):
        sample = 1000 if i % 2 == 0 else -2000
        pcm += int(sample).to_bytes(2, 'little', signed=True) * 2
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(44100)
        wf.writeframes(bytes(pcm))

    crc, peak = analyze_wav_for_log(path)
    assert crc == f'{zlib.crc32(bytes(pcm)) & 0xFFFFFFFF:08x}'
    assert peak is not None
    assert abs(peak - (2000 / 32767.0) * 100.0) < 0.01


def test_riplog_finished_with_errors_normalized() -> None:
    log = RipLog()
    entry = TrackLogEntry(number=1)
    entry.status = 'OK'
    entry.had_errors = True
    log.tracks.append(entry)
    log.finish()
    text = log.render()
    assert 'Copy finished with errors' in text
