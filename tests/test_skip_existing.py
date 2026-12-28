# SPDX-License-Identifier: GPL-3.0-or-later
"""Skip-existing setup, destination memo isolation, and re-verify lookup."""

from __future__ import annotations

import wave
from dataclasses import replace
from pathlib import Path

import pytest

from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.rip import engine as engine_mod
from ready2rip.rip.engine import RipEngine, RipJob
from ready2rip.rip.paranoia_stats import ParanoiaStats


@pytest.fixture(autouse=True)
def _encoders_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('ready2rip.rip.engine_encode.missing_encoder_message', lambda _fmt: None)


def _album() -> AlbumMetadata:
    return AlbumMetadata(
        title='Skip Album',
        artist='Skip Artist',
        tracks=[
            TrackMetadata(number=1, title='One', artist='Skip Artist'),
            TrackMetadata(number=2, title='Two', artist='Skip Artist'),
        ],
    )


def _job(tmp_path: Path, **kwargs) -> RipJob:
    values = dict(
        device='/dev/sr0',
        track_numbers=[1, 2],
        output_directory=tmp_path,
        encode_format='wav',
        album=_album(),
        filename_template='{track:02d} - {title}',
        album_folder_template='{album}',
        existing_files='skip',
        verify_accuraterip=False,
        test_and_copy=False,
        write_rip_log=False,
        write_cue_file=False,
        apply_replaygain=False,
        rip_htoa=False,
        rip_data_tracks=False,
        disc_info=DiscInfo(
            device='/dev/sr0',
            tracks=[
                TrackInfo(number=1, start_sector=0, length_sectors=75),
                TrackInfo(number=2, start_sector=75, length_sectors=75),
            ],
        ),
        disc_track_count=2,
    )
    values.update(kwargs)
    return RipJob(**values)  # type: ignore[arg-type]


def _write_wav(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(44100)
        handle.writeframes(b'\x00\x00' * 2 * 400)


def test_skip_existing_first_track_setup_and_remaining_rip(tmp_path: Path, monkeypatch) -> None:
    job = _job(tmp_path)
    engine = RipEngine()
    engine._dest_memo = {}
    engine._claimed_outputs = set()
    existing = engine._destinations_for_track(replace(job, existing_files='overwrite'), 1)
    assert existing
    existing_path = existing[0].out_path
    _write_wav(existing_path)
    ripped: list[int] = []

    def fake_rip(self, device, track_number, wav_path, **_kw):
        ripped.append(int(track_number))
        _write_wav(Path(wav_path))
        return 'secure', ParanoiaStats()

    monkeypatch.setattr(RipEngine, '_rip_track', fake_rip)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')

    result = RipEngine().run(job)
    assert result.success, result.error
    assert existing_path.parent.is_dir()
    assert existing_path.is_file()
    assert ripped and set(ripped) == {2}
    track2 = existing_path.parent / '02 - Two.wav'
    assert track2.is_file()
    assert any('re-verified' in note for note in result.notes)
    assert existing_path in result.output_files
    assert track2 in result.output_files


def test_destination_memo_isolates_skip_and_overwrite(tmp_path: Path) -> None:
    job = _job(tmp_path, existing_files='skip')
    engine = RipEngine()
    engine._dest_memo = {}
    engine._claimed_outputs = set()
    overwrite = replace(job, existing_files='overwrite')
    planned = engine._destinations_for_track(overwrite, 1)
    assert planned
    existing_path = planned[0].out_path
    _write_wav(existing_path)
    engine._dest_memo = {}
    engine._claimed_outputs = set()

    skipped = engine._destinations_for_track(job, 1)
    assert skipped == []
    again = engine._destinations_for_track(overwrite, 1)
    assert again
    assert again[0].out_path == existing_path
    assert again[0].out_path.is_file()

    outputs: list[Path] = []
    pairs: list[tuple[int, Path]] = []
    notes: list[str] = []
    ok = engine._reverify_existing_track(
        job=job,
        track_no=1,
        tmp_path=tmp_path,
        ar_verifier=None,
        ar_results=[],
        log_entry=None,
        idx=0.0,
        report=lambda *_a, **_k: None,
        outputs=outputs,
        track_output_pairs=pairs,
        notes=notes,
    )
    assert ok is True
    assert existing_path in outputs
    assert pairs == [(1, existing_path)]


def test_copy_image_skip_preserves_existing_image(tmp_path: Path) -> None:
    from ready2rip.rip.cue import image_basename
    from ready2rip.rip.engine_copy_image import _CopyImageWork
    from ready2rip.rip.engine_types import EmbedArtworkSet
    from ready2rip.rip.run_context import RipRunContext

    album = _album()
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=75)],
    )
    job = _job(
        tmp_path,
        album=album,
        disc_info=disc,
        track_numbers=[1],
        copy_image=True,
        existing_files='skip',
        write_cue_file=True,
        apply_replaygain=False,
        rip_data_tracks=False,
    )
    engine = RipEngine()
    engine._dest_memo = {}
    engine._claimed_outputs = set()
    basename = image_basename(album, disc)
    dests = engine._probe_destinations_for_track(job, 1, filename=basename)
    assert dests
    image_path = dests[0].out_path
    image_path.parent.mkdir(parents=True, exist_ok=True)
    marker = b'EXISTING-IMAGE-' + b'x' * 1200
    image_path.write_bytes(marker)
    wav = tmp_path / 'image.wav'
    _write_wav(wav)
    work = _CopyImageWork(
        disc=disc,
        file_start=0,
        end_sector=75,
        total_sectors=75,
        expected_bytes=44 + 75 * 2352,
        basename=basename,
        htoa_in_image=False,
        embed_art=EmbedArtworkSet(),
        use_wav=wav,
        image_test_copy_ok=True,
    )
    ctx = RipRunContext(
        job=job,
        report=lambda *_a, **_k: None,
        notes=[],
        album_dir=dests[0].meta_dir,
        embed_art=EmbedArtworkSet(),
    )
    engine._dest_memo = {}
    engine._claimed_outputs = set()
    result = engine._copy_image_encode(ctx, work)
    assert result.success, result.error
    assert image_path.read_bytes() == marker
    assert image_path in result.output_files
    assert result.album_dir == dests[0].album_dir
    cue = image_path.parent / f'{basename}.cue'
    assert cue.is_file()
    assert image_path.name in cue.read_text(encoding='utf-8')
    assert any('Skipped existing image file' in note for note in result.notes)


def test_also_encode_skip_keeps_existing_primary(tmp_path: Path, monkeypatch) -> None:
    job = _job(
        tmp_path,
        track_numbers=[1],
        also_encode=True,
        also_encode_format='mp3',
        also_encode_folder='format_subdir',
        existing_files='skip',
        write_cue_file=True,
        apply_replaygain=True,
    )
    engine = RipEngine()
    engine._dest_memo = {}
    engine._claimed_outputs = set()
    planned = engine._destinations_for_track(replace(job, existing_files='overwrite'), 1)
    primary = next(dest for dest in planned if dest.primary)
    companion = next(dest for dest in planned if not dest.primary)
    _write_wav(primary.out_path)
    original = primary.out_path.read_bytes()
    rg_seen: list[Path] = []

    def fake_rip(self, device, track_number, wav_path, **_kw):
        _write_wav(Path(wav_path))
        return 'secure', ParanoiaStats()

    def fake_encode(self, wav_path, dests, job, **_kw):
        written = []
        for dest in dests:
            dest.out_path.parent.mkdir(parents=True, exist_ok=True)
            dest.out_path.write_bytes(b'companion-encode')
            written.append(dest.out_path)
        return written

    def fake_submit(self, path):
        rg_seen.append(Path(path))

    monkeypatch.setattr(RipEngine, '_rip_track', fake_rip)
    monkeypatch.setattr(RipEngine, '_encode_wav_to_destinations', fake_encode)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')
    monkeypatch.setattr('ready2rip.replaygain.ReplayGainTracker.submit', fake_submit)
    monkeypatch.setattr(
        'ready2rip.replaygain.ReplayGainTracker.finish',
        lambda self, paths, **_kw: [],
    )

    result = RipEngine().run(job)
    assert result.success, result.error
    assert primary.out_path.read_bytes() == original
    assert companion.out_path.is_file()
    assert primary.out_path in result.output_files
    assert companion.out_path in result.output_files
    assert primary.out_path in rg_seen
    assert companion.out_path in rg_seen
    cue_files = list(primary.out_path.parent.glob('*.cue'))
    assert cue_files
    assert primary.out_path.name in cue_files[0].read_text(encoding='utf-8')


def test_copy_image_skip_does_not_extract_or_duplicate(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.rip.cue import image_basename

    album = _album()
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=75)],
    )
    job = _job(
        tmp_path,
        album=album,
        disc_info=disc,
        track_numbers=[1],
        copy_image=True,
        existing_files='skip',
        write_cue_file=True,
        apply_replaygain=False,
        rip_data_tracks=False,
        verify_accuraterip=False,
    )
    engine = RipEngine()
    engine._dest_memo = {}
    engine._claimed_outputs = set()
    basename = image_basename(album, disc)
    dests = engine._probe_destinations_for_track(job, 1, filename=basename)
    assert dests
    image_path = dests[0].out_path
    image_path.parent.mkdir(parents=True, exist_ok=True)
    marker = b'EXISTING-IMAGE-' + b'x' * 1200
    image_path.write_bytes(marker)
    extracted = {'called': False}

    def fail_extract(self, ctx, work):
        extracted['called'] = True
        raise RuntimeError('disc read failed')

    monkeypatch.setattr(RipEngine, '_copy_image_extract', fail_extract)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')

    result = RipEngine().run(job)
    assert result.success, result.error
    assert extracted['called'] is False
    assert image_path.read_bytes() == marker
    assert image_path in result.output_files
    assert result.db_verified is False
    dupes = list(image_path.parent.glob(f'{image_path.stem} (2)*'))
    assert dupes == []
    cue = image_path.parent / f'{basename}.cue'
    assert cue.is_file()
    assert image_path.name in cue.read_text(encoding='utf-8')


def test_htoa_skip_does_not_extract_or_stop_disc(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.disc.htoa import htoa_display_title

    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[
            TrackInfo(number=1, start_sector=200, length_sectors=75),
            TrackInfo(number=2, start_sector=275, length_sectors=75),
        ],
    )
    job = _job(
        tmp_path,
        disc_info=disc,
        existing_files='skip',
        stop_on_failed_track=True,
        rip_htoa=True,
        apply_replaygain=False,
        write_rip_log=True,
    )
    engine = RipEngine()
    engine._dest_memo = {}
    engine._claimed_outputs = set()
    title = htoa_display_title()
    safe_title = ''.join(c if c not in '<>:"/\\|?*' else '_' for c in title)
    htoa_dests = engine._probe_destinations_for_track(job, 1, filename=f'00 - {safe_title}')
    assert htoa_dests
    htoa_path = htoa_dests[0].out_path
    _write_wav(htoa_path)
    original = htoa_path.read_bytes()
    for number in (1, 2):
        planned = engine._probe_destinations_for_track(job, number)
        _write_wav(planned[0].out_path)
    extracted = {'called': False}

    def fail_htoa(self, ctx, htoa_info, state):
        extracted['called'] = True
        raise RuntimeError('HTOA disc read failed')

    monkeypatch.setattr(RipEngine, '_htoa_extract_first_pass', fail_htoa)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')

    result = RipEngine().run(job)
    assert result.success, result.error
    assert extracted['called'] is False
    assert htoa_path.read_bytes() == original
    assert htoa_path in result.output_files
    dupes = list(htoa_path.parent.glob(f'{htoa_path.stem} (2)*'))
    assert dupes == []
    assert result.log_path is not None
    log_text = result.log_path.read_text(encoding='utf-8')
    assert htoa_path.name in log_text


def test_also_encode_skip_records_existing_companions(tmp_path: Path, monkeypatch) -> None:
    job = _job(
        tmp_path,
        track_numbers=[1],
        also_encode=True,
        also_encode_format='mp3',
        also_encode_folder='format_subdir',
        existing_files='skip',
        apply_replaygain=True,
        write_rip_log=True,
    )
    engine = RipEngine()
    engine._dest_memo = {}
    engine._claimed_outputs = set()
    planned = engine._probe_destinations_for_track(job, 1)
    primary = next(dest for dest in planned if dest.primary)
    companion = next(dest for dest in planned if not dest.primary)
    _write_wav(primary.out_path)
    companion.out_path.parent.mkdir(parents=True, exist_ok=True)
    companion.out_path.write_bytes(b'existing-companion')
    original_primary = primary.out_path.read_bytes()
    original_companion = companion.out_path.read_bytes()
    rg_seen: list[Path] = []
    extracted: list[int] = []

    def fail_rip(self, device, track_number, wav_path, **_kw):
        extracted.append(int(track_number))
        raise RuntimeError('should not extract skipped tracks')

    def fake_submit(self, path):
        rg_seen.append(Path(path))

    monkeypatch.setattr(RipEngine, '_rip_track', fail_rip)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')
    monkeypatch.setattr('ready2rip.replaygain.ReplayGainTracker.submit', fake_submit)
    monkeypatch.setattr(
        'ready2rip.replaygain.ReplayGainTracker.finish',
        lambda self, paths, **_kw: [],
    )

    result = RipEngine().run(job)
    assert result.success, result.error
    assert extracted == []
    assert primary.out_path.read_bytes() == original_primary
    assert companion.out_path.read_bytes() == original_companion
    assert primary.out_path in result.output_files
    assert companion.out_path in result.output_files
    assert primary.out_path in rg_seen
    assert companion.out_path in rg_seen
    assert result.log_path is not None
    log_text = result.log_path.read_text(encoding='utf-8')
    assert primary.out_path.name in log_text
    assert companion.out_path.name in log_text
    assert 'Also' in log_text


def test_also_encode_partial_skip_records_existing_companion(tmp_path: Path, monkeypatch) -> None:
    job = _job(
        tmp_path,
        track_numbers=[1],
        also_encode=True,
        also_encode_format='mp3',
        also_encode_folder='format_subdir',
        existing_files='skip',
        apply_replaygain=True,
        write_rip_log=True,
    )
    engine = RipEngine()
    engine._dest_memo = {}
    engine._claimed_outputs = set()
    planned = engine._probe_destinations_for_track(job, 1)
    primary = next(dest for dest in planned if dest.primary)
    companion = next(dest for dest in planned if not dest.primary)
    companion.out_path.parent.mkdir(parents=True, exist_ok=True)
    companion.out_path.write_bytes(b'existing-companion')
    original_companion = companion.out_path.read_bytes()
    rg_seen: list[Path] = []
    encoded: list[Path] = []

    def fake_rip(self, device, track_number, wav_path, **_kw):
        _write_wav(Path(wav_path))
        return 'secure', ParanoiaStats()

    def fake_encode(self, wav_path, dests, job, **_kw):
        written = []
        for dest in dests:
            encoded.append(dest.out_path)
            dest.out_path.parent.mkdir(parents=True, exist_ok=True)
            dest.out_path.write_bytes(b'primary-encode')
            written.append(dest.out_path)
        return written

    def fake_submit(self, path):
        rg_seen.append(Path(path))

    monkeypatch.setattr(RipEngine, '_rip_track', fake_rip)
    monkeypatch.setattr(RipEngine, '_encode_wav_to_destinations', fake_encode)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')
    monkeypatch.setattr('ready2rip.replaygain.ReplayGainTracker.submit', fake_submit)
    monkeypatch.setattr(
        'ready2rip.replaygain.ReplayGainTracker.finish',
        lambda self, paths, **_kw: [],
    )

    result = RipEngine().run(job)
    assert result.success, result.error
    assert encoded == [primary.out_path]
    assert companion.out_path.read_bytes() == original_companion
    assert primary.out_path in result.output_files
    assert companion.out_path in result.output_files
    assert primary.out_path in rg_seen
    assert companion.out_path in rg_seen
    assert result.log_path is not None
    log_text = result.log_path.read_text(encoding='utf-8')
    assert companion.out_path.name in log_text
    assert 'Also' in log_text


def test_htoa_skip_existing_file_is_success(tmp_path: Path) -> None:
    from ready2rip.disc.htoa import HtoaInfo, htoa_display_title
    from ready2rip.rip.engine_extract import _HtoaExtractState
    from ready2rip.rip.run_context import RipRunContext

    job = _job(
        tmp_path,
        existing_files='skip',
        stop_on_failed_track=True,
        rip_htoa=True,
        apply_replaygain=False,
    )
    engine = RipEngine()
    engine._cancelled = False
    engine._dest_memo = {}
    engine._claimed_outputs = set()
    title = htoa_display_title()
    safe_title = ''.join(c if c not in '<>:"/\\|?*' else '_' for c in title)
    dests = engine._destinations_for_track(
        replace(job, existing_files='overwrite'),
        1,
        filename=f'00 - {safe_title}',
    )
    assert dests
    existing = dests[0].out_path
    _write_wav(existing)
    original = existing.read_bytes()
    wav = tmp_path / 'htoa.wav'
    _write_wav(wav)
    state = _HtoaExtractState(
        test_wav=tmp_path / 'htoa_test.wav',
        copy_wav=tmp_path / 'htoa_copy.wav',
        title=title,
        notes=[],
        log_entry=None,
        report=lambda *_a, **_k: None,
        mode='secure',
        wav_for_encode=wav,
    )
    ctx = RipRunContext(job=job, tmp_path=tmp_path, report=lambda *_a, **_k: None)
    ok, primary_out, paths, notes = engine._htoa_encode_outputs(ctx, HtoaInfo(200), state)
    assert ok is True
    assert primary_out == existing
    assert existing in paths
    assert existing.read_bytes() == original
    assert any('Skipped existing HTOA' in note for note in notes)

    engine._rip_htoa_unit = lambda *_a, **_k: (True, existing, [existing], notes)  # type: ignore[method-assign]
    ctx.htoa_info = HtoaInfo(200, message='HTOA')
    ctx.unit_index = 0.0
    engine._stage_htoa(ctx)
    assert ctx.htoa_ripped is True
    assert existing in ctx.outputs


def _write_cdda_wav(path: Path, sectors: int = 75) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(44100)
        handle.writeframes(b'\x00\x00' * 2 * 588 * int(sectors))


def _assert_copy_image_banner_matches(result, messages: list[str]) -> None:
    done = next((msg for msg in reversed(messages) if msg), '')
    if result.success:
        assert result.archival_ok is True
        assert 'Copy Image complete' in done
        assert 'failed Secure checks' not in done
    else:
        assert result.archival_ok is False
        assert 'failed Secure checks' in done


def test_copy_image_skip_banner_matches_result_without_accuraterip(
    tmp_path: Path, monkeypatch
) -> None:
    from ready2rip.rip.cue import image_basename

    album = _album()
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=75)],
    )
    job = _job(
        tmp_path,
        album=album,
        disc_info=disc,
        track_numbers=[1],
        copy_image=True,
        existing_files='skip',
        verify_accuraterip=False,
        write_cue_file=False,
    )
    engine = RipEngine()
    basename = image_basename(album, disc)
    dests = engine._probe_destinations_for_track(job, 1, filename=basename)
    image_path = dests[0].out_path
    _write_cdda_wav(image_path)
    original = image_path.read_bytes()
    messages: list[str] = []

    monkeypatch.setattr(
        RipEngine,
        '_copy_image_extract',
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('should not extract')),
    )
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')

    result = RipEngine().run(job, on_progress=lambda progress: messages.append(progress.message))
    assert result.success, result.error
    assert result.db_verified is False
    assert image_path.read_bytes() == original
    _assert_copy_image_banner_matches(result, messages)


def test_copy_image_skip_banner_matches_result_with_accuraterip(
    tmp_path: Path, monkeypatch
) -> None:
    from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult
    from ready2rip.rip import engine_copy_image as copy_image_mod
    from ready2rip.rip.cue import image_basename

    class FakeVerifier:
        fetch_error = None
        disc_in_database = False

        def __init__(self, sample_offset: int = 0) -> None:
            self.sample_offset = sample_offset

        def prepare(self, _disc) -> str:
            return 'AccurateRip ready'

        def set_total_tracks(self, _n: int) -> None:
            return None

        def verify_pcm(self, _pcm, track_number: int) -> AccurateRipResult:
            return AccurateRipResult(
                int(track_number),
                AccurateRipConfidence.MATCH,
                message='AccurateRip match',
            )

    album = _album()
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=75)],
    )
    job = _job(
        tmp_path,
        album=album,
        disc_info=disc,
        track_numbers=[1],
        copy_image=True,
        existing_files='skip',
        verify_accuraterip=True,
        write_cue_file=False,
        offset_configured=True,
    )
    engine = RipEngine()
    basename = image_basename(album, disc)
    dests = engine._probe_destinations_for_track(job, 1, filename=basename)
    image_path = dests[0].out_path
    _write_cdda_wav(image_path)
    messages: list[str] = []

    monkeypatch.setattr(copy_image_mod, 'AccurateRipVerifier', FakeVerifier)
    monkeypatch.setattr(
        RipEngine,
        '_copy_image_extract',
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('should not extract')),
    )
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')

    result = RipEngine().run(job, on_progress=lambda progress: messages.append(progress.message))
    assert result.success, result.error
    assert result.db_verified is True
    assert result.accuraterip
    _assert_copy_image_banner_matches(result, messages)

    image_path.write_bytes(b'not-a-wav')
    messages.clear()
    failed = RipEngine().run(job, on_progress=lambda progress: messages.append(progress.message))
    assert failed.success is False
    assert failed.db_verified is False
    _assert_copy_image_banner_matches(failed, messages)


def test_data_track_skip_does_not_read_drive(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.disc.probe import DataTrackInfo
    from ready2rip.rip import engine_extract

    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=75)],
        data_tracks=[DataTrackInfo(number=2, start_sector=75, length_sectors=10)],
    )
    job = _job(
        tmp_path,
        disc_info=disc,
        existing_files='skip',
        rip_data_tracks=True,
    )
    existing = tmp_path / 'track02.bin'
    payload = b'E' * (10 * 2352)
    existing.write_bytes(payload)
    called = {'n': 0}

    def fail_extract(*_a, **_k):
        called['n'] += 1
        raise RuntimeError('should not read the drive')

    monkeypatch.setattr(engine_extract, 'extract_data_tracks', fail_extract)
    secondary = tmp_path / 'secondary'
    notes: list[str] = []
    eng = RipEngine()
    pairs, paths = eng._rip_data_tracks(job, [tmp_path, secondary], notes=notes, rip_log=None)
    assert called['n'] == 0
    assert pairs == [(2, existing)]
    assert paths == [existing, secondary / 'track02.bin']
    assert existing.read_bytes() == payload
    assert (secondary / 'track02.bin').read_bytes() == payload
    assert [path.name for path in secondary.iterdir()] == ['track02.bin']
    assert any('Skipped existing data track 02' in note for note in notes)


def test_truncated_data_bin_is_not_skipped(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.disc.probe import DataTrackInfo
    from ready2rip.rip import engine_extract

    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=75)],
        data_tracks=[DataTrackInfo(number=2, start_sector=75, length_sectors=10)],
    )
    job = _job(
        tmp_path,
        disc_info=disc,
        existing_files='skip',
        rip_data_tracks=True,
    )
    existing = tmp_path / 'track02.bin'
    existing.write_bytes(b'short')
    called = {'n': 0}

    def fake_extract(*_a, **_k):
        called['n'] += 1
        raise RuntimeError('re-read truncated data track')

    monkeypatch.setattr(engine_extract, 'extract_data_tracks', fake_extract)
    eng = RipEngine()
    with pytest.raises(RuntimeError, match='Data track extract failed'):
        eng._rip_data_tracks(job, [tmp_path], notes=[], rip_log=None)
    assert called['n'] == 1
    assert existing.read_bytes() == b'short'


def test_also_encode_skip_encodes_companion_from_existing_primary(
    tmp_path: Path, monkeypatch
) -> None:
    job = _job(
        tmp_path,
        track_numbers=[1],
        also_encode=True,
        also_encode_format='mp3',
        also_encode_folder='format_subdir',
        existing_files='skip',
    )
    engine = RipEngine()
    planned = engine._probe_destinations_for_track(job, 1)
    primary = next(dest for dest in planned if dest.primary)
    companion = next(dest for dest in planned if not dest.primary)
    _write_wav(primary.out_path)
    original = primary.out_path.read_bytes()
    ripped: list[int] = []
    encoded_from: list[bytes] = []

    def fail_rip(self, device, track_number, wav_path, **_kw):
        ripped.append(int(track_number))
        raise RuntimeError('should not re-rip the disc')

    def fake_encode(self, wav_path, dests, job, **_kw):
        encoded_from.append(Path(wav_path).read_bytes())
        written = []
        for dest in dests:
            dest.out_path.parent.mkdir(parents=True, exist_ok=True)
            dest.out_path.write_bytes(b'companion-from-primary')
            written.append(dest.out_path)
        return written

    monkeypatch.setattr(RipEngine, '_rip_track', fail_rip)
    monkeypatch.setattr(RipEngine, '_encode_wav_to_destinations', fake_encode)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')

    result = RipEngine().run(job)
    assert result.success, result.error
    assert ripped == []
    assert encoded_from == [original]
    assert primary.out_path.read_bytes() == original
    assert companion.out_path.read_bytes() == b'companion-from-primary'
    assert primary.out_path in result.output_files
    assert companion.out_path in result.output_files


def test_htoa_skip_encodes_companion_from_existing_primary(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.disc.htoa import htoa_display_title

    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[
            TrackInfo(number=1, start_sector=200, length_sectors=75),
            TrackInfo(number=2, start_sector=275, length_sectors=75),
        ],
    )
    job = _job(
        tmp_path,
        disc_info=disc,
        existing_files='skip',
        stop_on_failed_track=True,
        rip_htoa=True,
        also_encode=True,
        also_encode_format='mp3',
        also_encode_folder='format_subdir',
    )
    engine = RipEngine()
    title = htoa_display_title()
    safe_title = ''.join(c if c not in '<>:"/\\|?*' else '_' for c in title)
    planned = engine._probe_destinations_for_track(job, 1, filename=f'00 - {safe_title}')
    primary = next(dest for dest in planned if dest.primary)
    companion = next(dest for dest in planned if not dest.primary)
    _write_wav(primary.out_path)
    original = primary.out_path.read_bytes()
    for number in (1, 2):
        track_dest = engine._probe_destinations_for_track(job, number)
        for dest in track_dest:
            if dest.primary:
                _write_wav(dest.out_path)
            else:
                dest.out_path.parent.mkdir(parents=True, exist_ok=True)
                dest.out_path.write_bytes(b'existing-track-companion')
    extracted = {'called': False}

    def fail_htoa(self, ctx, htoa_info, state):
        extracted['called'] = True
        raise RuntimeError('should not re-read HTOA')

    def fake_encode(self, wav_path, dests, job, **_kw):
        written = []
        for dest in dests:
            dest.out_path.parent.mkdir(parents=True, exist_ok=True)
            dest.out_path.write_bytes(b'htoa-companion')
            written.append(dest.out_path)
        return written

    monkeypatch.setattr(RipEngine, '_htoa_extract_first_pass', fail_htoa)
    monkeypatch.setattr(RipEngine, '_encode_wav_to_destinations', fake_encode)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')

    result = RipEngine().run(job)
    assert result.success, result.error
    assert extracted['called'] is False
    assert primary.out_path.read_bytes() == original
    assert companion.out_path.read_bytes() == b'htoa-companion'
    assert primary.out_path in result.output_files
    assert companion.out_path in result.output_files


def test_copy_image_keep_both_does_not_adopt_old_image(tmp_path: Path) -> None:
    from ready2rip.rip.cue import image_basename
    from ready2rip.rip.engine_copy_image import _CopyImageWork
    from ready2rip.rip.engine_types import EmbedArtworkSet
    from ready2rip.rip.run_context import RipRunContext

    album = _album()
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=75)],
    )
    job = _job(
        tmp_path,
        album=album,
        disc_info=disc,
        track_numbers=[1],
        copy_image=True,
        existing_files='version',
        write_cue_file=True,
    )
    engine = RipEngine()
    basename = image_basename(album, disc)
    canonical = engine._probe_destinations_for_track(job, 1, filename=basename)
    old_image = canonical[0].out_path
    old_image.parent.mkdir(parents=True, exist_ok=True)
    old_bytes = b'OLD-IMAGE-' + b'o' * 1200
    old_image.write_bytes(old_bytes)
    dests = engine._destinations_for_track(job, 1, filename=basename)
    assert dests
    new_image = dests[0].out_path
    assert new_image != old_image
    wav = tmp_path / 'image.wav'
    _write_cdda_wav(wav)

    def fake_encode(wav_path, dests, job, **_kw):
        written = []
        for dest in dests:
            dest.out_path.parent.mkdir(parents=True, exist_ok=True)
            dest.out_path.write_bytes(b'NEW-IMAGE-' + b'n' * 1200)
            written.append(dest.out_path)
        return written

    engine._encode_wav_to_destinations = fake_encode  # type: ignore[method-assign]
    work = _CopyImageWork(
        disc=disc,
        file_start=0,
        end_sector=75,
        total_sectors=75,
        expected_bytes=44 + 75 * 2352,
        basename=basename,
        htoa_in_image=False,
        embed_art=EmbedArtworkSet(),
        use_wav=wav,
        image_test_copy_ok=True,
    )
    ctx = RipRunContext(
        job=job,
        report=lambda *_a, **_k: None,
        notes=[],
        album_dir=canonical[0].meta_dir,
        embed_art=EmbedArtworkSet(),
    )
    result = engine._copy_image_encode(ctx, work)
    assert result.success, result.error
    assert old_image.read_bytes() == old_bytes
    assert new_image.is_file()
    assert new_image in result.output_files
    assert old_image not in result.output_files
    cue = new_image.parent / f'{new_image.stem}.cue'
    assert cue.is_file()
    assert new_image.name in cue.read_text(encoding='utf-8')
    assert not (old_image.parent / f'{basename}.cue').exists() or old_image.name not in (
        old_image.parent / f'{basename}.cue'
    ).read_text(encoding='utf-8')


def test_copy_image_skip_does_not_claim_test_and_copy(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.rip.cue import image_basename

    album = _album()
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=75)],
    )
    job = _job(
        tmp_path,
        album=album,
        disc_info=disc,
        track_numbers=[1],
        copy_image=True,
        existing_files='skip',
        test_and_copy=True,
        write_cue_file=False,
    )
    engine = RipEngine()
    basename = image_basename(album, disc)
    dests = engine._probe_destinations_for_track(job, 1, filename=basename)
    _write_cdda_wav(dests[0].out_path)
    messages: list[str] = []

    monkeypatch.setattr(
        RipEngine,
        '_copy_image_extract',
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('should not extract')),
    )
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')

    result = RipEngine().run(job, on_progress=lambda progress: messages.append(progress.message))
    assert result.success, result.error
    done = next((msg for msg in reversed(messages) if msg), '')
    assert 'test & copy OK' not in done
    assert 'test & copy mismatch' not in done


def test_copy_image_skip_cancel_is_not_reported_as_finished(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.rip.cue import image_basename

    album = _album()
    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=75)],
    )
    job = _job(
        tmp_path,
        album=album,
        disc_info=disc,
        track_numbers=[1],
        copy_image=True,
        existing_files='skip',
        verify_accuraterip=False,
        write_cue_file=True,
    )
    engine = RipEngine()
    basename = image_basename(album, disc)
    dests = engine._probe_destinations_for_track(job, 1, filename=basename)
    image_path = dests[0].out_path
    _write_cdda_wav(image_path)
    cue = image_path.with_suffix('.cue')

    monkeypatch.setattr(
        RipEngine,
        '_copy_image_extract',
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('should not extract')),
    )
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')

    running = RipEngine()

    def _cancel_after_reverify(self, ctx, work, all_dests):
        running.cancel()

    monkeypatch.setattr(RipEngine, '_copy_image_reverify_existing', _cancel_after_reverify)
    result = running.run(job)
    assert result.cancelled
    assert not result.success
    assert not cue.is_file()


def test_failed_htoa_companion_decode_keeps_existing_htoa(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.disc.htoa import htoa_display_title

    disc = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=200, length_sectors=75)],
    )
    job = _job(
        tmp_path,
        disc_info=disc,
        track_numbers=[1],
        rip_htoa=True,
        also_encode=True,
        also_encode_format='mp3',
        also_encode_folder='format_subdir',
    )
    engine = RipEngine()
    title = htoa_display_title()
    safe_title = ''.join(c if c not in '<>:"/\\|?*' else '_' for c in title)
    htoa = engine._probe_destinations_for_track(job, 1, filename=f'00 - {safe_title}')[0].out_path
    htoa.parent.mkdir(parents=True, exist_ok=True)
    htoa.write_bytes(b'broken')
    for dest in engine._probe_destinations_for_track(job, 1):
        _write_wav(dest.out_path)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')

    messages: list[str] = []
    result = RipEngine().run(job, on_progress=lambda progress: messages.append(progress.message))
    assert htoa in result.output_files
    assert result.htoa_ripped is True
    assert result.success is False
    assert result.archival_ok is False
    assert 'failed Secure checks' in messages[-1]


def test_failed_companion_decode_honors_stop_on_failed_track(tmp_path: Path, monkeypatch) -> None:
    job = _job(
        tmp_path,
        also_encode=True,
        also_encode_format='mp3',
        also_encode_folder='format_subdir',
        stop_on_failed_track=True,
    )
    engine = RipEngine()
    primary = engine._probe_destinations_for_track(job, 1)[0].out_path
    primary.parent.mkdir(parents=True, exist_ok=True)
    primary.write_bytes(b'broken')
    ripped: list[int] = []

    def fail_rip(self, device, track_number, wav_path, **_kw):
        ripped.append(int(track_number))
        raise RuntimeError('should not rip')

    monkeypatch.setattr(RipEngine, '_rip_track', fail_rip)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')

    result = RipEngine().run(job)
    assert result.success is False
    assert ripped == []
    assert result.failed_tracks == [1]
    assert primary in result.output_files


def test_duplicate_names_stay_distinct_under_skip_and_keep_both(tmp_path: Path) -> None:
    job = _job(tmp_path, filename_template='Same')
    engine = RipEngine()
    first = engine._probe_destinations_for_track(job, 1)[0].out_path
    _write_wav(first)
    engine._reserve_album_destinations(job, [1, 2])
    assert engine._destinations_for_track(job, 1) == []
    second = engine._destinations_for_track(job, 2)
    assert [dest.out_path.name for dest in second] == ['Same (2).wav']
    assert engine._probe_destinations_for_track(job, 2)[0].out_path == second[0].out_path

    keep = replace(job, existing_files='version')
    engine = RipEngine()
    engine._reserve_album_destinations(keep, [1, 2])
    one = engine._destinations_for_track(keep, 1)[0].out_path
    two = engine._destinations_for_track(keep, 2)[0].out_path
    assert len({first, one, two}) == 3


def test_skip_retry_rewrites_only_files_the_earlier_pass_encoded(tmp_path: Path) -> None:
    job = _job(
        tmp_path,
        track_numbers=[1],
        also_encode=True,
        also_encode_format='mp3',
        also_encode_folder='format_subdir',
    )
    probe = RipEngine()
    primary, companion = (dest.out_path for dest in probe._probe_destinations_for_track(job, 1))
    htoa, htoa_companion = (
        dest.out_path
        for dest in probe._probe_destinations_for_track(job, 1, filename='00 - Hidden')
    )
    for path in (primary, companion, htoa, htoa_companion):
        _write_wav(path)

    retry = replace(
        job,
        retry_pass=True,
        retry_rewrite_tracks=[1],
        retry_encoded_outputs=[primary, htoa],
    )
    engine = RipEngine()
    engine._reserve_album_destinations(retry, [1])
    assert [dest.out_path for dest in engine._destinations_for_track(retry, 1)] == [primary]
    assert engine._destinations_for_track(retry, 1, filename='00 - Hidden') == []

    kept = replace(retry, retry_encoded_outputs=[])
    assert RipEngine()._destinations_for_track(kept, 1) == []


def test_encoded_outputs_exclude_skipped_files(tmp_path: Path, monkeypatch) -> None:
    job = _job(tmp_path)
    existing = RipEngine()._probe_destinations_for_track(job, 1)[0].out_path
    _write_wav(existing)

    def fake_rip(self, device, track_number, wav_path, **_kw):
        _write_wav(Path(wav_path))
        return 'secure', ParanoiaStats()

    monkeypatch.setattr(RipEngine, '_rip_track', fake_rip)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')

    result = RipEngine().run(job)
    assert result.success, result.error
    assert result.encoded_outputs == [existing.parent / '02 - Two.wav']


def test_unverified_skipped_track_is_not_labeled_secure() -> None:
    from ready2rip.rip.outcome import STATUS_UNVERIFIED, classify_track_statuses

    (status,) = classify_track_statuses(
        rip_mode='archival',
        ar_results=[],
        rip_log=None,
        requested_tracks=[1],
        completed_tracks=[1],
        skipped_unverified=[1],
        success=False,
    )
    assert status.category == STATUS_UNVERIFIED
    assert status.label == 'Not verified'


def test_truncated_recovery_image_is_reported_as_a_warning(tmp_path: Path) -> None:
    from ready2rip.rip.cue import image_basename
    from ready2rip.rip.engine_copy_image import _CopyImageWork
    from ready2rip.rip.engine_types import EmbedArtworkSet
    from ready2rip.rip.finish import classify_rip_outcome, issue_track_numbers
    from ready2rip.rip.run_context import RipRunContext

    job = _job(tmp_path, copy_image=True, existing_files='overwrite', rip_mode='recovery')
    disc = job.disc_info
    assert disc is not None
    engine = RipEngine()
    basename = image_basename(job.album, disc)
    dest = engine._probe_destinations_for_track(job, 1, filename=basename)[0]
    wav = tmp_path / 'image.wav'
    _write_cdda_wav(wav)

    def fake_encode(wav_path, dests, job, **_kw):
        for item in dests:
            _write_wav(item.out_path)
        return [item.out_path for item in dests]

    engine._encode_wav_to_destinations = fake_encode  # type: ignore[method-assign]
    work = _CopyImageWork(
        disc=disc,
        file_start=0,
        end_sector=150,
        total_sectors=150,
        expected_bytes=44 + 150 * 2352,
        basename=basename,
        htoa_in_image=False,
        embed_art=EmbedArtworkSet(),
        use_wav=wav,
        mode='recovery',
        truncated=True,
    )
    messages: list[str] = []
    ctx = RipRunContext(
        job=job,
        report=lambda _state, _frac, message, **_k: messages.append(message),
        notes=[],
        album_dir=dest.meta_dir,
        embed_art=EmbedArtworkSet(),
    )
    result = engine._copy_image_encode(ctx, work)
    assert 'Recovery truncated' in messages[-1]
    assert 'Recovery truncated' in result.outcome_summary
    assert issue_track_numbers(result) == [1, 2]
    assert classify_rip_outcome(result, verify_on=False) == 'warnings'


def test_retry_siblings_use_recorded_companions(tmp_path: Path) -> None:
    from ready2rip.rip.run_context import RipRunContext

    job = _job(
        tmp_path,
        filename_template='Same',
        also_encode=True,
        also_encode_format='mp3',
        also_encode_folder='format_subdir',
    )
    engine = RipEngine()
    engine._reserve_album_destinations(job, [1, 2])
    one, one_companion = (dest.out_path for dest in engine._probe_destinations_for_track(job, 1))
    two, two_companion = (dest.out_path for dest in engine._probe_destinations_for_track(job, 2))
    for path in (one, one_companion, two, two_companion):
        _write_wav(path)
    retry = replace(
        job,
        track_numbers=[2],
        retry_pass=True,
        retry_album_tracks=[1, 2],
        retry_previous_outputs=[one, one_companion, two, two_companion],
        retry_previous_tracks={1: one, 2: two},
        retry_previous_companions={1: [one_companion], 2: [two_companion]},
    )
    ctx = RipRunContext(
        job=retry,
        album_dir=one.parent,
        outputs=[two, two_companion],
        track_output_pairs=[(2, two)],
        track_companions={2: [two_companion]},
    )
    engine._stage_retry_siblings(ctx)
    assert one_companion in ctx.outputs
    assert ctx.track_companions[1] == [one_companion]


def test_undecodable_kept_primary_is_not_offered_for_retry() -> None:
    from ready2rip.rip.engine_types import RipResult
    from ready2rip.rip.finish import retry_escalation

    result = RipResult(
        success=False,
        rip_mode='archival',
        requested_tracks=[1],
        failed_tracks=[1],
        undecodable_tracks=[1],
    )
    assert retry_escalation(result) is None


def test_truncated_recovery_track_reaches_the_finish_banner(tmp_path: Path) -> None:
    from ready2rip.rip.run_context import RipRunContext

    job = _job(tmp_path, track_numbers=[1], rip_mode='recovery')
    out = tmp_path / '01.wav'
    _write_wav(out)
    ctx = RipRunContext(
        job=job,
        tracks=[1],
        outputs=[out],
        track_output_pairs=[(1, out)],
        truncated_tracks=[1],
        album_dir=tmp_path,
    )
    events = []
    result = RipEngine()._stage_finish(ctx, on_progress=events.append)
    assert 'Recovery truncated' in events[-1].message
    assert 'Recovery truncated' in result.outcome_summary


def test_failed_htoa_fails_the_rip_and_can_be_retried(tmp_path: Path, monkeypatch) -> None:
    from ready2rip.disc.htoa import HtoaInfo
    from ready2rip.rip.finish import apply_retry_pass, merge_retry_rip_result, retry_escalation

    job = _job(tmp_path, track_numbers=[1], existing_files='overwrite', rip_htoa=True)
    htoa_ok = {'value': False}

    def fake_rip(self, device, track_number, wav_path, **_kw):
        _write_wav(Path(wav_path))
        return 'secure', ParanoiaStats()

    def fake_htoa(self, ctx, htoa_info, *, report=None):
        if not htoa_ok['value']:
            return False, None, [], ['HTOA extract failed: read error']
        path = ctx.album_dir / '00 - Hidden.wav'
        _write_wav(path)
        return True, path, [path], []

    monkeypatch.setattr(RipEngine, '_rip_track', fake_rip)
    monkeypatch.setattr(RipEngine, '_rip_htoa_unit', fake_htoa)
    monkeypatch.setattr(RipEngine, '_probe_job_overread', lambda self, job, cb: None)
    monkeypatch.setattr(RipEngine, '_detect_disc_layout', lambda self, job, cb=None: [])
    monkeypatch.setattr(engine_mod, 'find_cdparanoia', lambda: '/usr/bin/true')
    monkeypatch.setattr(engine_mod, 'detect_htoa', lambda _disc: HtoaInfo(200, message='HTOA'))

    first = RipEngine().run(job)
    assert first.success is False
    assert 'HTOA extract failed' in (first.error or '')
    action = retry_escalation(first)
    assert action is not None and action.track_numbers == [] and action.retry_htoa

    retry = replace(job)
    apply_retry_pass(retry, action)
    htoa_ok['value'] = True
    second = RipEngine().run(retry)
    merged = merge_retry_rip_result(first, second)
    assert merged.success, merged.error
    assert merged.pending_htoa is False
    assert retry_escalation(merged) is None
