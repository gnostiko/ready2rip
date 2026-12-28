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


def test_riplog_ar_status_overread_and_unprobed_pregaps() -> None:
    from ready2rip.disc.probe import DataTrackInfo

    log = RipLog()
    log.verify_accuraterip = True
    log.ar_status = 'AccurateRip: 1 response(s) for 002-00112233-44556677-aabbccdd'
    log.overread_label = 'No'
    log.sample_offset = 6
    log.offset_configured = True
    log.disc = DiscInfo(
        device='/dev/sr0',
        tracks=[
            TrackInfo(number=1, start_sector=0, length_sectors=1000, pregap_sectors=150),
            TrackInfo(number=2, start_sector=1000, length_sectors=2000, pregap_sectors=0),
        ],
        data_tracks=[
            DataTrackInfo(number=3, start_sector=3000, length_sectors=100, pregap_sectors=0),
        ],
        pregap_source='none',
    )
    text = log.render()
    assert 'AccurateRip yes · 1 response(s) for 002-00112233-44556677-aabbccdd' in text
    assert 'AR DB:' not in text
    assert 'Overread: No (silence fill)' in text
    assert 'silence fill (no overread)' not in text
    toc = (
        text.split('TOC', 1)[1].split('Disc image', 1)[0]
        if 'Disc image' in text
        else text.split('TOC', 1)[1]
    )
    assert '—' in toc
    assert '0:02.00' not in toc

    probed = RipLog()
    probed.disc = _disc()
    probed_text = probed.render()
    assert '0:02.00' in probed_text
    assert '—' not in probed_text.split('TOC', 1)[1]

    yes = RipLog()
    yes.overread_label = 'Yes'
    assert 'Overread: Yes' in yes.render()
    assert 'no silence fill' not in yes.render()

    lead_in = RipLog()
    lead_in.overread_label = 'Lead-In only'
    assert 'Overread: Lead-In only (silence fill on lead-out)' in lead_in.render()
    lead_out = RipLog()
    lead_out.overread_label = 'Lead-Out only'
    assert 'Overread: Lead-Out only (silence fill on lead-in)' in lead_out.render()


def test_riplog_read_version_ignores_architecture_triplet() -> None:
    from ready2rip.rip.riplog import _parse_read_version

    assert _parse_read_version('cd-paranoia 10.2+2.0.2 x86_64-pc-linux-gnu') == '10.2+2.0.2'
    assert _parse_read_version('cd-paranoia III release 10.2 libcdio 2.0.0') == '10.2'
    assert _parse_read_version('x86_64-pc-linux-gnu') == ''

    log = RipLog()
    log.read_binary = '/usr/bin/cd-paranoia'
    log.read_binary_version = _parse_read_version('cd-paranoia 10.2+2.0.2 x86_64-pc-linux-gnu')
    log.offset_configured = True
    log.sample_offset = 6
    log.tracks.append(TrackLogEntry(number=1, title='One'))
    text = log.render()
    assert 'Read: cd-paranoia 10.2+2.0.2 ' in text
    assert 'x86_64-pc-linux-gnu' not in text

    bare = RipLog()
    bare.read_binary = '/usr/bin/cd-paranoia'
    bare.read_binary_version = _parse_read_version('cd-paranoia')
    bare.tracks.append(TrackLogEntry(number=1, title='One'))
    bare_text = bare.render()
    assert 'Read: cd-paranoia ' in bare_text
    assert 'Read: cd-paranoia  ' not in bare_text


def test_riplog_fast_first_pass_read_command() -> None:
    kept = RipLog()
    kept.read_binary = '/usr/bin/cd-paranoia'
    kept.read_binary_version = '10.2'
    kept.sample_offset = 6
    kept.offset_configured = True
    entry = TrackLogEntry(number=1, title='One')
    entry.extract_mode = 'fast first pass (AccurateRip verified)'
    kept.tracks.append(entry)
    text = kept.render()
    assert 'Read: fast first pass: cd-paranoia 10.2 ' in text
    assert '-Z -e' in text
    assert '--never-skip=40' not in text
    assert 'Secure fallback:' not in text

    mixed = RipLog()
    mixed.read_binary = '/usr/bin/cd-paranoia'
    mixed.read_binary_version = '10.2'
    mixed.sample_offset = 6
    mixed.offset_configured = True
    first = TrackLogEntry(number=1, title='One')
    first.extract_mode = 'fast first pass (AccurateRip verified)'
    second = TrackLogEntry(number=2, title='Two')
    second.extract_mode = 'secure (test & copy) after fast first pass'
    mixed.tracks.extend([first, second])
    mixed_text = mixed.render()
    assert 'Read: fast first pass: cd-paranoia 10.2 ' in mixed_text
    assert 'Secure fallback: cd-paranoia 10.2 ' in mixed_text
    assert '--never-skip=40 -X -o 8 -e' in mixed_text
    assert 'retries add -S 8, 4' in mixed_text

    image = RipLog()
    image.copy_image = True
    image.read_binary = '/usr/bin/cd-paranoia'
    image.read_binary_version = '10.2'
    image.offset_configured = True
    image.sample_offset = 6
    image_entry = TrackLogEntry(number=1, title='One')
    image_entry.extract_mode = 'secure (copy image)'
    image.tracks.append(image_entry)
    image_text = image.render()
    assert 'Read: cd-paranoia 10.2 ' in image_text
    assert 'fast first pass:' not in image_text
    assert '--never-skip=40' in image_text


def test_riplog_notes_are_not_duplicated(tmp_path) -> None:
    from ready2rip.rip.outcome import finish_result

    root = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip' / 'rip'
    engine = (root / 'engine.py').read_text(encoding='utf-8')
    copy_image = (root / 'engine_copy_image.py').read_text(encoding='utf-8')
    extract = ''.join(
        (root / name).read_text(encoding='utf-8')
        for name in (
            'engine_extract.py',
            'extract_htoa.py',
            'extract_runner.py',
            'extract_tracks.py',
        )
    )
    assert 'Cover art saved before rip' not in engine
    assert engine.count('Cover art saved:') == 1
    assert 'CUE sheet (multi-file)' not in engine
    assert 'CUE sheet (image)' not in copy_image
    assert 'notes.append(status)' not in engine
    assert 'notes.append(ar_status)' not in copy_image
    assert 'ctx.rip_log.replaygain_notes.extend(rg_notes)' in engine
    assert 'rip_log.replaygain_notes.extend(rg_notes)' in copy_image
    assert "notes.append(f'Pregap detection:" not in extract

    log = RipLog()
    log.verify_accuraterip = True
    log.ar_status = 'AccurateRip: 1 response(s) for abc'
    log.replaygain_notes.append('Album gain -7.20 dB')
    notes = [
        'Cover art saved: /music/Album/cover.jpg',
        'CUE sheet: Album.cue',
    ]
    finish_result(
        success=True,
        outputs=[tmp_path / '01.flac'],
        album_dir=tmp_path,
        ar_results=[],
        notes=notes,
        burst_tracks=[],
        rip_log=log,
        log_dir=tmp_path,
    )
    text = (
        (tmp_path / log.log_path.name).read_text(encoding='utf-8') if log.log_path else log.render()
    )
    assert text.count('Cover art saved: /music/Album/cover.jpg') == 1
    assert text.count('CUE sheet: Album.cue') == 1
    assert 'Album gain -7.20 dB' in text
    notes_block = text.split('Notes:', 1)[1].split('Outcome:', 1)[0]
    assert 'Album gain' not in notes_block
    assert '1 response(s)' not in notes_block
    assert 'AccurateRip yes · 1 response(s) for abc' in text


def test_paranoia_summary_colons_align() -> None:
    from ready2rip.rip.paranoia_stats import ParanoiaStats

    stats = ParanoiaStats()
    stats.reads = 4
    stats.verifies = 2
    lines = stats.summary_lines()
    correction = next(line for line in lines if line.startswith('Error correction'))
    activity = next(line for line in lines if line.startswith('Read activity'))
    assert correction.index(':') == activity.index(':')


def test_riplog_finished_with_errors_normalized() -> None:
    log = RipLog()
    entry = TrackLogEntry(number=1)
    entry.status = 'OK'
    entry.had_errors = True
    log.tracks.append(entry)
    log.finish()
    text = log.render()
    assert 'Copy finished with errors' in text


def test_riplog_header_reports_actual_fast_first_pass_state() -> None:
    from ready2rip.rip.engine_types import RipJob

    def _job(**overrides: object) -> RipJob:
        values: dict[str, object] = {
            'device': '/dev/sr0',
            'track_numbers': [1],
            'output_directory': Path('/tmp'),
            'rip_mode': 'archival',
            'burst_mode': False,
            'test_and_copy': True,
            'always_test_and_copy': False,
            'verify_accuraterip': True,
            'offset_configured': True,
            'copy_image': False,
        }
        values.update(overrides)
        return RipJob(**values)  # type: ignore[arg-type]

    verified = RipLog()
    verified.configure_from_job(_job())
    verified.fast_first_pass_active = True
    kept = TrackLogEntry(number=1, title='One')
    kept.extract_mode = 'fast first pass (AccurateRip verified)'
    verified.tracks.append(kept)
    verified_text = verified.render()
    assert 'fast first pass on' in verified_text

    unverified = RipLog()
    unverified.configure_from_job(_job())
    unverified.fast_first_pass_active = False
    secure = TrackLogEntry(number=1, title='One')
    secure.extract_mode = 'secure (test & copy)'
    unverified.tracks.append(secure)
    unverified_text = unverified.render()
    assert 'fast first pass on' not in unverified_text
    assert 'Read: ' in unverified_text

    always = RipLog()
    always.configure_from_job(_job(always_test_and_copy=True))
    always.fast_first_pass_active = False
    always.tracks.append(TrackLogEntry(number=1, title='One'))
    always_text = always.render()
    assert 'fast first pass on' not in always_text
    assert 'always test & copy' in always_text

    disabled = RipLog()
    disabled.configure_from_job(_job())
    disabled.fast_first_pass_active = True
    disabled.fast_first_pass_disabled = True
    disabled.tracks.append(TrackLogEntry(number=1, title='One'))
    disabled_text = disabled.render()
    assert 'fast first pass disabled after AccurateRip misses' in disabled_text
    assert 'fast first pass on' not in disabled_text


def test_merge_retry_rip_log_keeps_untouched_tracks(tmp_path: Path) -> None:
    from ready2rip.rip.logcrc import log_checksum, strip_existing_checksum
    from ready2rip.rip.riplog import merge_retry_rip_log

    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[
            TrackInfo(number=1, start_sector=0, length_sectors=1000),
            TrackInfo(number=7, start_sector=7000, length_sectors=1000),
        ],
    )
    prior = RipLog()
    prior.album = AlbumMetadata(title='Album', artist='Artist')
    prior.disc = disc
    first = TrackLogEntry(number=1, title='Secure One', status='OK')
    first.copy_crc = 'abcd1234'
    first.extract_mode = 'secure (test & copy)'
    seventh = TrackLogEntry(number=7, title='Bad Seven', status='FAILED')
    prior.tracks.extend([first, seventh])
    prior.finish()
    prior_path = prior.write(tmp_path)
    prior_text = prior_path.read_text(encoding='utf-8')
    assert 'Track  1' in prior_text
    assert 'abcd1234' in prior_text.upper() or 'ABCD1234' in prior_text

    retry = RipLog()
    retry.retry_pass = True
    retry.rip_mode = 'recovery'
    retry.album = prior.album
    retry.disc = disc
    again = TrackLogEntry(number=7, title='Bad Seven', status='OK')
    again.extract_mode = 'Recovery'
    again.copy_crc = 'ffff0000'
    retry.tracks.append(again)
    retry.finish()
    merged_path = retry.write(tmp_path)
    assert merged_path == prior_path
    text = merged_path.read_text(encoding='utf-8')
    assert 'Track  1' in text
    assert 'ABCD1234' in text.upper()
    assert 'Retry Pass (Recovery)' in text
    assert 'Track  7' in text
    assert 'FFFF0000' in text.upper()
    body = strip_existing_checksum(text)
    digest = log_checksum(body if body.endswith('\n') else body + '\n')
    assert f'==== Log checksum {digest} ====' in text
    assert body.count('End of status report') == 1
    assert body.rstrip().endswith('End of status report')
    assert '==== Log checksum ' in merge_retry_rip_log(prior_text, retry)


def test_sector_repaired_logs_report_consensus_not_crc_equality() -> None:
    from ready2rip.rip.engine_types import _TrackExtract
    from ready2rip.rip.extract_tracks import TrackPass
    from ready2rip.rip.paranoia_stats import ParanoiaStats

    track = TrackLogEntry(number=1, title='One')
    extracted = _TrackExtract(
        mode='secure',
        test_crc='aaaaaaaa',
        copy_crc='bbbbbbbb',
        peak=None,
        elapsed=1.0,
        stats=ParanoiaStats(),
        matched=True,
        copy_wav=Path('/tmp/track01_copy.wav'),
        test_wav=Path('/tmp/track01_test.wav'),
        dual_pass=True,
        test_mode='secure',
        copy_mode='secure',
        sector_repaired=True,
    )
    TrackPass._apply_extract_to_log(
        track,
        extracted=extracted,
        sectors=75,
        expected_bytes=None,
        test_and_copy=True,
    )
    log = RipLog()
    log.tracks.append(track)
    text = log.render()
    assert track.sector_repaired is True
    assert 'Test CRC AAAAAAAA / Repaired Copy CRC BBBBBBBB — verified by sector repair' in text
    assert 'Verified by sector repair' in text
    assert track.crc_verified is False
    assert 'CRCs matched' not in text
    assert 'Test and copy CRCs match' not in text
    assert 'Test & copy CRC matched on all dual-pass tracks' not in text
    assert 'Test & copy CRC MISMATCH' not in text

    image = RipLog()
    image.image_extract_mode = 'secure (test & copy)'
    image.image_test_crc = 'cccccccc'
    image.image_copy_crc = 'dddddddd'
    image.image_crc_matched = False
    image.image_sector_repaired = True
    image.notes.append(
        'Image Test CRC CCCCCCCC / Repaired Copy CRC DDDDDDDD — verified by sector repair'
    )
    image_text = image.render()
    assert 'Image Test CRC CCCCCCCC / Repaired Copy CRC DDDDDDDD — verified by sector repair' in (
        image_text
    )
    assert 'Verified by sector repair' in image_text
    assert 'CRCs matched' not in image_text
    assert 'Test and Copy CRCs differ' not in image_text


def test_merge_retry_rip_log_drops_unqualified_initial_fail() -> None:
    from ready2rip.rip.riplog import merge_retry_rip_log

    prior = RipLog()
    prior.album = AlbumMetadata(title='Album', artist='Artist')
    prior.disc = _disc()
    failed = TrackLogEntry(number=1, title='One', status='FAILED')
    prior.tracks.append(failed)
    prior.set_outcome(
        secure_ok=False,
        db_verified=False,
        archival_ok=False,
        summary='Pass fail',
    )
    prior.finish(error='Secure extraction failed on track(s) 1')
    prior_text = prior.render()
    assert 'Outcome: Pass FAIL' in prior_text

    retry = RipLog()
    retry.retry_pass = True
    retry.rip_mode = 'recovery'
    retry.album = prior.album
    retry.disc = prior.disc
    recovered = TrackLogEntry(number=1, title='One', status='OK')
    recovered.extract_mode = 'Recovery'
    retry.tracks.append(recovered)
    retry.set_outcome(
        secure_ok=False,
        db_verified=False,
        archival_ok=True,
        summary='Recovered',
    )
    retry.finish()
    merged = merge_retry_rip_log(prior_text, retry)
    assert 'Initial pass outcome: Pass FAIL' in merged
    outcome_lines = [line for line in merged.splitlines() if line.startswith('Outcome:')]
    assert outcome_lines
    assert all('Pass FAIL' not in line for line in outcome_lines)
    assert any('Pass OK' in line for line in outcome_lines)
    assert merged.rstrip().split('==== Log checksum')[0].rstrip().endswith('End of status report')


def test_rewrite_merged_log_keeps_recovery_corrections(tmp_path: Path) -> None:
    from ready2rip.rip.engine_types import RipResult
    from ready2rip.rip.outcome import STATUS_RECOVERED, TrackRipStatus
    from ready2rip.rip.riplog_merge import rewrite_merged_log_outcome

    path = tmp_path / 'album.log'
    path.write_text(
        'Outcome: Pass FAIL · Recovery · DB checks off\n'
        'Extraction completed with corrections and/or CRC issues (see per-track details)\n'
        '\n'
        'End of status report\n',
        encoding='utf-8',
    )
    result = RipResult(
        success=True,
        archival_ok=True,
        secure_ok=False,
        db_verified=False,
        rip_mode='recovery',
        track_statuses=[
            TrackRipStatus(
                number=1,
                category=STATUS_RECOVERED,
                label='Recovered',
                had_errors=True,
            )
        ],
    )
    rewrite_merged_log_outcome(path, result)
    text = path.read_text(encoding='utf-8')
    assert 'No errors occurred' not in text
    assert 'corrections' in text
    assert 'Recovery' in text
    assert 'DB checks off' in text
