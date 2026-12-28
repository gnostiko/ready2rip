# SPDX-License-Identifier: GPL-3.0-or-later
"""Targeted sector-range repair after a Secure test & copy mismatch."""

from __future__ import annotations

import wave
from pathlib import Path

from ready2rip.rip.riplog import RipLog, TrackLogEntry, wav_pcm_crc
from ready2rip.rip.sector_repair import (
    SECTOR_BYTES,
    coalesce_sector_ranges,
    consensus_payload,
    differing_sectors,
    padded_span,
    patch_wav_sectors,
    pcm_payload,
    range_mmss,
    repair_mismatched_wavs,
    repair_read_speed,
    slice_inner_pcm,
    targeted_repair_allowed,
)
from ready2rip.rip.test_copy import run_secure_test_and_copy


def _sector(marker: int) -> bytes:
    return bytes([marker % 256]) * SECTOR_BYTES


def _pcm(markers: list[int]) -> bytes:
    return b''.join(_sector(marker) for marker in markers)


def _write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(44100)
        handle.writeframes(pcm)


def test_differing_sectors_coalesce_and_merge_small_gaps() -> None:
    test_pcm = _pcm([1, 1, 1, 1, 1, 1, 1, 1])
    copy_pcm = _pcm([1, 2, 2, 1, 1, 3, 1, 4])
    diffs = differing_sectors(test_pcm, copy_pcm)
    assert diffs == [1, 2, 5, 7]
    # Adjacent sectors coalesce; a gap of two matching sectors is merged.
    assert coalesce_sector_ranges([1, 2]) == [(1, 3)]
    assert coalesce_sector_ranges([1, 4]) == [(1, 5)]
    # Three matching sectors between ranges stay separate.
    assert coalesce_sector_ranges([1, 5]) == [(1, 2), (5, 6)]
    assert coalesce_sector_ranges(diffs) == [(1, 8)]


def test_safety_cap_declines_widespread_mismatch() -> None:
    assert targeted_repair_allowed(differing=5, range_count=5, track_sectors=100)
    assert not targeted_repair_allowed(differing=6, range_count=6, track_sectors=100)
    assert not targeted_repair_allowed(differing=26, range_count=26, track_sectors=1000)

    length = 40
    good = [1] * length
    bad = list(good)
    for index in range(0, 26):
        bad[index] = 9
    # 26 differing sectors is both >25 isolated ranges after... they are contiguous,
    # so range count is 1, but 26/40 exceeds 5%.
    assert not targeted_repair_allowed(
        differing=26,
        range_count=1,
        track_sectors=length,
    )


def test_repair_skips_when_cap_is_exceeded(tmp_path: Path) -> None:
    length = 40
    good = _pcm([1] * length)
    bad_markers = [1] * length
    for index in range(0, 26):
        bad_markers[index] = 7
    test_wav = tmp_path / 'test.wav'
    copy_wav = tmp_path / 'copy.wav'
    _write_wav(test_wav, good)
    _write_wav(copy_wav, _pcm(bad_markers))
    reads: list[tuple[int, int]] = []

    def read_span(start: int, end: int, dest: Path, speed: int | None) -> None:
        reads.append((start, end))
        _write_wav(dest, good)

    result = repair_mismatched_wavs(
        test_wav=test_wav,
        copy_wav=copy_wav,
        length_sectors=length,
        track_start_sector=0,
        read_span=read_span,
        flush=lambda: None,
        scratch_dir=tmp_path,
    )
    assert result.declined is True
    assert result.attempted is False
    assert result.repaired is False
    assert reads == []
    assert pcm_payload(copy_wav) == _pcm(bad_markers)


def test_padded_slice_and_in_place_patch_restore_crc(tmp_path: Path) -> None:
    length = 40
    good_markers = [(index % 200) + 1 for index in range(length)]
    bad_markers = list(good_markers)
    bad_markers[4] = 90
    bad_markers[5] = 91
    good = _pcm(good_markers)
    copy_wav = tmp_path / 'copy.wav'
    test_wav = tmp_path / 'test.wav'
    _write_wav(test_wav, good)
    _write_wav(copy_wav, _pcm(bad_markers))
    original_crc = wav_pcm_crc(test_wav)
    assert wav_pcm_crc(copy_wav) != original_crc

    pad_start, pad_end = padded_span(4, 6, length)
    assert (pad_start, pad_end) == (2, 8)
    padded = good[pad_start * SECTOR_BYTES : pad_end * SECTOR_BYTES]
    inner = slice_inner_pcm(padded, pad_start=pad_start, start=4, end=6)
    assert inner == good[4 * SECTOR_BYTES : 6 * SECTOR_BYTES]
    patch_wav_sectors(copy_wav, 4, inner)
    assert pcm_payload(copy_wav) == good
    assert wav_pcm_crc(copy_wav) == original_crc

    # Track edges clamp the pad.
    assert padded_span(0, 1, length) == (0, 3)
    assert padded_span(39, 40, length) == (37, 40)


def test_consensus_requires_cache_flushed_agreement(tmp_path: Path) -> None:
    initial_a = _sector(1)
    initial_b = _sector(2)
    fresh = _sector(3)
    assert consensus_payload([fresh], [initial_a, initial_b]) is None
    assert consensus_payload([initial_a], [initial_a, initial_b]) is None
    assert consensus_payload([initial_a, initial_a], [initial_a, initial_b]) == initial_a
    assert consensus_payload([fresh, fresh], [initial_a, initial_b]) == fresh
    assert consensus_payload([initial_a, initial_a, initial_b], None) == initial_a
    assert consensus_payload([initial_a, initial_a, initial_b, initial_b], None) is None
    assert (
        consensus_payload(
            [initial_a, initial_a, initial_a, initial_b, initial_b, initial_b],
            None,
        )
        is None
    )
    assert consensus_payload([fresh, fresh, initial_a], None) == fresh

    length = 40
    good_markers = [1] * length
    bad_markers = [1] * length
    bad_markers[3] = 8
    good = _pcm(good_markers)
    test_wav = tmp_path / 'test.wav'
    copy_wav = tmp_path / 'copy.wav'
    _write_wav(test_wav, good)
    _write_wav(copy_wav, _pcm(bad_markers))

    flushes = {'n': 0}
    speeds: list[int | None] = []
    spans: list[tuple[int, int]] = []

    def flush() -> None:
        flushes['n'] += 1

    def read_span(start: int, end: int, dest: Path, speed: int | None) -> None:
        speeds.append(speed)
        spans.append((start, end))
        # Absolute span is track start 100 plus the padded track-relative range.
        rel_start = start - 100
        rel_end = end - 100
        _write_wav(dest, good[rel_start * SECTOR_BYTES : rel_end * SECTOR_BYTES])

    result = repair_mismatched_wavs(
        test_wav=test_wav,
        copy_wav=copy_wav,
        length_sectors=length,
        track_start_sector=100,
        read_span=read_span,
        flush=flush,
        scratch_dir=tmp_path,
    )
    assert result.repaired is True
    assert pcm_payload(copy_wav) == good
    assert wav_pcm_crc(copy_wav) == wav_pcm_crc(test_wav)
    assert flushes['n'] == 2
    assert speeds == [8, 4]
    assert spans[0] == (100 + 1, 100 + 6)  # sector 3 padded by 2
    assert any('Sector repair recovered 00:00 after 2 reads' in line for line in result.log_lines)
    assert repair_read_speed(0) == 8
    assert repair_read_speed(1) == 4


def test_unrecovered_range_fails_without_patching(tmp_path: Path) -> None:
    length = 40
    good = _pcm([1] * length)
    bad_markers = [1] * length
    bad_markers[8] = 4
    test_wav = tmp_path / 'test.wav'
    copy_wav = tmp_path / 'copy.wav'
    damaged = _pcm(bad_markers)
    _write_wav(test_wav, good)
    _write_wav(copy_wav, damaged)
    before = copy_wav.read_bytes()
    reads = {'n': 0}

    def read_span(start: int, end: int, dest: Path, speed: int | None) -> None:
        reads['n'] += 1
        # Every fresh read disagrees, so consensus never forms.
        marker = 10 + reads['n']
        span = end - start
        _write_wav(dest, _pcm([marker] * span))

    result = repair_mismatched_wavs(
        test_wav=test_wav,
        copy_wav=copy_wav,
        length_sectors=length,
        track_start_sector=0,
        read_span=read_span,
        flush=lambda: None,
        scratch_dir=tmp_path,
    )
    assert result.repaired is False
    assert result.attempted is True
    assert result.failed_ranges == [(8, 9)]
    assert reads['n'] == 6
    assert copy_wav.read_bytes() == before
    assert any('could not recover 00:00 after 6 reads' in line for line in result.log_lines)


def test_repair_rejects_reads_with_paranoia_errors(tmp_path: Path) -> None:
    from ready2rip.rip.paranoia_stats import ParanoiaStats

    length = 40
    good = _pcm([1] * length)
    bad_markers = [1] * length
    bad_markers[8] = 4
    test_wav = tmp_path / 'test.wav'
    copy_wav = tmp_path / 'copy.wav'
    _write_wav(test_wav, good)
    _write_wav(copy_wav, _pcm(bad_markers))
    before = copy_wav.read_bytes()

    def read_span(start: int, end: int, dest: Path, speed: int | None) -> ParanoiaStats:
        _write_wav(dest, good[start * SECTOR_BYTES : end * SECTOR_BYTES])
        return ParanoiaStats(readerrs=1, exit_code=0)

    result = repair_mismatched_wavs(
        test_wav=test_wav,
        copy_wav=copy_wav,
        length_sectors=length,
        track_start_sector=0,
        read_span=read_span,
        flush=lambda: None,
        scratch_dir=tmp_path,
    )
    assert result.repaired is False
    assert copy_wav.read_bytes() == before


def test_mmss_log_uses_track_relative_positions() -> None:
    assert range_mmss(0, 1) == '00:00'
    assert range_mmss(75, 76) == '00:01'
    assert range_mmss(75, 150) == '00:01'
    assert range_mmss(75, 151) == '00:01-00:02'
    assert range_mmss(4500, 4501) == '01:00'

    log = RipLog()
    entry = TrackLogEntry(number=1, title='Demo')
    entry.attempt_log = [
        'pass 1: CRC MISMATCH test=AAAA copy=BBBB',
        'Sector repair could not recover 01:00 after 6 reads',
    ]
    entry.crc_verified = False
    log.tracks.append(entry)
    text = log.render()
    assert 'Sector repair could not recover 01:00 after 6 reads' in text
    assert 'Attempt: Sector repair' not in text


def test_secure_mismatch_accepts_repaired_copy(tmp_path: Path) -> None:
    length = 40
    good = _pcm([5] * length)
    bad_markers = [5] * length
    bad_markers[2] = 9
    test_wav = tmp_path / 'test.wav'
    copy_wav = tmp_path / 'copy.wav'

    def extract_test(dest: Path) -> str:
        _write_wav(dest, good)
        return 'secure'

    def extract_copy(dest: Path) -> str:
        _write_wav(dest, _pcm(bad_markers))
        return 'secure'

    def repair(test_path: Path, copy_path: Path):
        def read_span(start: int, end: int, dest: Path, speed: int | None) -> None:
            _write_wav(dest, good[start * SECTOR_BYTES : end * SECTOR_BYTES])

        return repair_mismatched_wavs(
            test_wav=test_path,
            copy_wav=copy_path,
            length_sectors=length,
            track_start_sector=0,
            read_span=read_span,
            flush=lambda: None,
            scratch_dir=tmp_path,
        )

    result = run_secure_test_and_copy(
        test_wav=test_wav,
        copy_wav=copy_wav,
        max_retries=2,
        extract_test=extract_test,
        extract_copy=extract_copy,
        unlink_test_after_crc=False,
        repair_mismatch=repair,
        label='track 1',
    )
    assert result.matched is True
    assert result.copy_crc == wav_pcm_crc(copy_wav)
    assert pcm_payload(copy_wav) == good
    assert result.test_crc == wav_pcm_crc(test_wav)
    assert result.copy_crc == wav_pcm_crc(copy_wav)
    assert any(
        'sector repair resolved CRC mismatch by consensus' in line for line in result.attempt_log
    )


def test_htoa_and_copy_image_execute_sector_repair_callback(tmp_path: Path) -> None:
    from ready2rip.disc.htoa import HtoaInfo
    from ready2rip.disc.probe import DiscInfo, TrackInfo
    from ready2rip.rip.engine import RipEngine
    from ready2rip.rip.engine_copy_image import _CopyImageWork
    from ready2rip.rip.engine_extract import _HtoaExtractState
    from ready2rip.rip.engine_types import RipJob
    from ready2rip.rip.job_extract import sync_job_extract_flags
    from ready2rip.rip.paranoia_stats import ParanoiaStats
    from ready2rip.rip.run_context import RipRunContext

    length = 40
    good = _pcm([5] * length)
    bad_markers = [5] * length
    bad_markers[2] = 9
    bad = _pcm(bad_markers)

    job = RipJob(
        device='/dev/sr0',
        track_numbers=[1],
        output_directory=tmp_path,
        rip_mode='archival',
        test_and_copy=True,
        test_copy_max_retries=0,
        defeat_audio_cache=False,
        verify_accuraterip=False,
    )
    sync_job_extract_flags(job)

    htoa_engine = RipEngine()
    htoa_engine._cancelled = False
    test_wav = tmp_path / 'htoa_test.wav'
    copy_wav = tmp_path / 'htoa_copy.wav'
    _write_wav(test_wav, good)
    htoa_spans: list[tuple[int, int]] = []

    def fake_htoa_extract(_ctx, _info, dest: Path, *, pass_mode: str, read_speed=None):
        _write_wav(dest, bad if dest == copy_wav else good)
        return ParanoiaStats()

    def fake_htoa_span(device, start, end, dest, **_kwargs):
        htoa_spans.append((int(start), int(end)))
        _write_wav(dest, good[int(start) * SECTOR_BYTES : int(end) * SECTOR_BYTES])
        return ParanoiaStats()

    htoa_engine._htoa_extract_wav = fake_htoa_extract  # type: ignore[method-assign]
    htoa_engine._run_cdparanoia_span = fake_htoa_span  # type: ignore[method-assign]
    htoa_ctx = RipRunContext(job=job, tmp_path=tmp_path, defeat_cache=False)
    htoa_state = _HtoaExtractState(
        test_wav=test_wav,
        copy_wav=copy_wav,
        title='Hidden Track One Audio',
        notes=[],
        log_entry=None,
        report=lambda *_a, **_k: None,
        mode='secure',
    )
    htoa_engine._htoa_test_and_copy(htoa_ctx, HtoaInfo(length_sectors=length), htoa_state)
    assert htoa_spans
    assert htoa_state.session is not None and htoa_state.session.matched is True
    assert pcm_payload(copy_wav) == good

    image_engine = RipEngine()
    image_engine._cancelled = False
    image_test = tmp_path / 'image_test.wav'
    image_copy = tmp_path / 'image_copy.wav'
    _write_wav(image_test, good)
    image_spans: list[tuple[int, int]] = []
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=length)],
    )
    image_job = RipJob(
        device='/dev/sr0',
        track_numbers=[1],
        output_directory=tmp_path,
        rip_mode='archival',
        test_and_copy=True,
        test_copy_max_retries=0,
        defeat_audio_cache=False,
        verify_accuraterip=False,
        copy_image=True,
        disc_info=disc,
    )
    sync_job_extract_flags(image_job)

    def fake_img_span(dest: Path, **_kwargs):
        _write_wav(dest, bad)
        return 'secure', ParanoiaStats()

    def fake_image_span(device, start, end, dest, **_kwargs):
        image_spans.append((int(start), int(end)))
        _write_wav(dest, good[int(start) * SECTOR_BYTES : int(end) * SECTOR_BYTES])
        return ParanoiaStats()

    image_engine._run_cdparanoia_span = fake_image_span  # type: ignore[method-assign]
    image_ctx = RipRunContext(
        job=image_job,
        tmp_path=tmp_path,
        defeat_cache=False,
        report=lambda *_a, **_k: None,
    )
    work = _CopyImageWork(
        disc=disc,
        file_start=0,
        end_sector=length,
        total_sectors=length,
        expected_bytes=44 + length * SECTOR_BYTES,
        basename='image',
        htoa_in_image=False,
        embed_art=None,
        test_wav=image_test,
        copy_wav=image_copy,
        use_wav=image_test,
        mode='secure',
        img_span=fake_img_span,
    )
    failed = image_engine._copy_image_test_copy(image_ctx, work)
    assert failed is None
    assert image_spans
    assert pcm_payload(image_copy) == good


def test_sector_repair_declines_offset_boundary_and_widens_large_offset_pad(
    tmp_path: Path,
) -> None:
    from ready2rip.rip.sector_repair import offset_sectors_for, padded_span, repair_pad_sectors

    assert offset_sectors_for(667) == 2
    assert repair_pad_sectors(667) == 3
    assert padded_span(10, 11, 40, sample_offset=667) == (7, 14)

    length = 40
    good = _pcm([1] * length)
    bad_markers = [1] * length
    bad_markers[0] = 9
    test_wav = tmp_path / 'edge_test.wav'
    copy_wav = tmp_path / 'edge_copy.wav'
    _write_wav(test_wav, good)
    _write_wav(copy_wav, _pcm(bad_markers))
    reads: list[tuple[int, int]] = []

    def read_span(start: int, end: int, dest: Path, speed: int | None) -> None:
        reads.append((start, end))
        _write_wav(dest, good)

    declined = repair_mismatched_wavs(
        test_wav=test_wav,
        copy_wav=copy_wav,
        length_sectors=length,
        track_start_sector=0,
        read_span=read_span,
        flush=lambda: None,
        scratch_dir=tmp_path,
        sample_offset=667,
    )
    assert declined.declined is True
    assert declined.attempted is False
    assert declined.repaired is False
    assert reads == []
    assert any('sample offset 667' in line for line in declined.log_lines)
    assert pcm_payload(copy_wav) == _pcm(bad_markers)

    interior = [1] * length
    interior[10] = 8
    copy_wav = tmp_path / 'interior_copy.wav'
    _write_wav(copy_wav, _pcm(interior))
    spans: list[tuple[int, int]] = []

    def interior_read(start: int, end: int, dest: Path, speed: int | None) -> None:
        spans.append((start, end))
        _write_wav(dest, good[start * SECTOR_BYTES : end * SECTOR_BYTES])

    repaired = repair_mismatched_wavs(
        test_wav=test_wav,
        copy_wav=copy_wav,
        length_sectors=length,
        track_start_sector=0,
        read_span=interior_read,
        flush=lambda: None,
        scratch_dir=tmp_path,
        sample_offset=667,
    )
    assert repaired.repaired is True
    assert spans
    assert spans[0] == (7, 14)
    assert pcm_payload(copy_wav) == good


def test_repair_preserves_original_test_crc_when_consensus_differs(tmp_path: Path) -> None:
    length = 40
    test_pcm = _pcm([1] * length)
    copy_markers = [1] * length
    copy_markers[4] = 2
    consensus_markers = [1] * length
    consensus_markers[4] = 3
    test_wav = tmp_path / 'test.wav'
    copy_wav = tmp_path / 'copy.wav'
    original_test_crc = None

    def extract_test(dest: Path) -> str:
        _write_wav(dest, test_pcm)
        return 'secure'

    def extract_copy(dest: Path) -> str:
        _write_wav(dest, _pcm(copy_markers))
        return 'secure'

    def repair(test_path: Path, copy_path: Path):
        def read_span(start: int, end: int, dest: Path, speed: int | None) -> None:
            payload = _pcm(consensus_markers)
            _write_wav(dest, payload[start * SECTOR_BYTES : end * SECTOR_BYTES])

        return repair_mismatched_wavs(
            test_wav=test_path,
            copy_wav=copy_path,
            length_sectors=length,
            track_start_sector=0,
            read_span=read_span,
            flush=lambda: None,
            scratch_dir=tmp_path,
        )

    result = run_secure_test_and_copy(
        test_wav=test_wav,
        copy_wav=copy_wav,
        max_retries=0,
        extract_test=extract_test,
        extract_copy=extract_copy,
        unlink_test_after_crc=False,
        repair_mismatch=repair,
        label='track 1',
    )
    original_test_crc = wav_pcm_crc(test_wav)
    assert result.matched is True
    assert result.test_crc == original_test_crc
    assert result.copy_crc == wav_pcm_crc(copy_wav)
    assert result.test_crc != result.copy_crc
    assert any('resolved CRC mismatch by consensus' in line for line in result.attempt_log)


def test_copy_image_cancel_during_sector_repair_returns_cancelled(tmp_path: Path) -> None:
    from ready2rip.disc.probe import DiscInfo, TrackInfo
    from ready2rip.rip.engine import RipEngine
    from ready2rip.rip.engine_copy_image import _CopyImageWork
    from ready2rip.rip.engine_types import RipJob
    from ready2rip.rip.job_extract import sync_job_extract_flags
    from ready2rip.rip.paranoia_stats import ParanoiaStats
    from ready2rip.rip.run_context import RipRunContext

    length = 40
    good = _pcm([5] * length)
    bad_markers = [5] * length
    bad_markers[2] = 9
    bad = _pcm(bad_markers)
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=length)],
    )
    job = RipJob(
        device='/dev/sr0',
        track_numbers=[1],
        output_directory=tmp_path,
        rip_mode='archival',
        test_and_copy=True,
        test_copy_max_retries=0,
        defeat_audio_cache=False,
        verify_accuraterip=False,
        copy_image=True,
        disc_info=disc,
    )
    sync_job_extract_flags(job)
    engine = RipEngine()
    engine._cancelled = False
    image_test = tmp_path / 'image_test.wav'
    image_copy = tmp_path / 'image_copy.wav'
    _write_wav(image_test, good)

    def fake_img_span(dest: Path, **_kwargs):
        _write_wav(dest, bad)
        return 'secure', ParanoiaStats()

    def fake_image_span(device, start, end, dest, **_kwargs):
        engine._cancelled = True
        return ParanoiaStats()

    engine._run_cdparanoia_span = fake_image_span  # type: ignore[method-assign]
    ctx = RipRunContext(
        job=job,
        tmp_path=tmp_path,
        defeat_cache=False,
        report=lambda *_a, **_k: None,
    )
    work = _CopyImageWork(
        disc=disc,
        file_start=0,
        end_sector=length,
        total_sectors=length,
        expected_bytes=44 + length * SECTOR_BYTES,
        basename='image',
        htoa_in_image=False,
        embed_art=None,
        test_wav=image_test,
        copy_wav=image_copy,
        use_wav=image_test,
        mode='secure',
        img_span=fake_img_span,
    )
    result = engine._copy_image_test_copy(ctx, work)
    assert result is not None
    assert result.cancelled is True
    assert result.error == 'Cancelled' or 'Cancel' in (result.error or '')
    assert 'CRC mismatch' not in (result.error or '')


def test_repair_rejects_shifted_rereads(tmp_path: Path) -> None:
    length = 40
    markers = list(range(length))
    good = _pcm(markers)
    bad_markers = list(markers)
    bad_markers[10] = 200
    test_wav = tmp_path / 'test.wav'
    copy_wav = tmp_path / 'copy.wav'
    _write_wav(test_wav, good)
    _write_wav(copy_wav, _pcm(bad_markers))
    before = copy_wav.read_bytes()

    def read_span(start: int, end: int, dest: Path, speed: int | None) -> None:
        _write_wav(dest, good[(start + 1) * SECTOR_BYTES : (end + 1) * SECTOR_BYTES])

    result = repair_mismatched_wavs(
        test_wav=test_wav,
        copy_wav=copy_wav,
        length_sectors=length,
        track_start_sector=0,
        read_span=read_span,
        flush=lambda: None,
        scratch_dir=tmp_path,
    )
    assert result.repaired is False
    assert copy_wav.read_bytes() == before


def test_repair_origin_follows_lead_in_overread(tmp_path: Path) -> None:
    from ready2rip.disc.overread import OverreadCapability
    from ready2rip.disc.probe import DiscInfo, TrackInfo
    from ready2rip.rip.engine_types import RipJob
    from ready2rip.rip.extract_tracks import TrackPass

    job = RipJob(
        device='/dev/sr0',
        track_numbers=[1, 2, 3],
        output_directory=tmp_path,
        sample_offset=-667,
        overread=OverreadCapability(lead_in=True),
        disc_info=DiscInfo(
            device='/dev/sr0',
            tracks=[
                TrackInfo(number=1, start_sector=0, length_sectors=75),
                TrackInfo(number=2, start_sector=75, length_sectors=75),
                TrackInfo(number=3, start_sector=150, length_sectors=75),
            ],
        ),
    )
    assert TrackPass._track_wav_start_sector(job, 1) == -2
    assert TrackPass._track_wav_start_sector(job, 2) == 75


def test_repair_flush_avoids_only_the_repaired_range(tmp_path: Path) -> None:
    length = 40
    good = _pcm([1] * length)
    bad_markers = [1] * length
    bad_markers[10] = 4
    test_wav = tmp_path / 'test.wav'
    copy_wav = tmp_path / 'copy.wav'
    _write_wav(test_wav, good)
    _write_wav(copy_wav, _pcm(bad_markers))
    flushed: list[tuple[int, int]] = []

    def read_span(start: int, end: int, dest: Path, speed: int | None) -> None:
        _write_wav(dest, good[(start - 100) * SECTOR_BYTES : (end - 100) * SECTOR_BYTES])

    result = repair_mismatched_wavs(
        test_wav=test_wav,
        copy_wav=copy_wav,
        length_sectors=length,
        track_start_sector=100,
        read_span=read_span,
        flush=lambda: None,
        flush_range=lambda start, end: flushed.append((start, end)),
        scratch_dir=tmp_path,
    )
    assert result.repaired is True
    assert flushed == [(108, 113), (108, 113)]
