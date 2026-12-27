# SPDX-License-Identifier: GPL-3.0-or-later
"""Lossy format lists (MP3 / AAC / Opus / Ogg Vorbis): presets, schema, plumbing."""

from __future__ import annotations

import base64
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.paths import build_output_paths
from ready2rip.rip.encode_dest import (
    encode_format_list,
    format_folder_name,
    is_lossless_format,
    is_lossy_format,
)
from ready2rip.rip.job_build import job_from_settings
from ready2rip.rip.plan import ENCODE_EXTENSIONS, unique_album_dirs
from ready2rip.settings_defs import (
    AAC_QUALITIES,
    ALSO_ENCODER_IDS,
    ALSO_ENCODERS,
    DEFAULT_AAC_QUALITY,
    DEFAULT_FLAC_COMPRESSION,
    DEFAULT_MP3_QUALITY,
    DEFAULT_OPUS_BITRATE,
    DEFAULT_VORBIS_QUALITY,
    DEFAULT_WAVPACK_LEVEL,
    ENCODERS,
    FLAC_LEVELS,
    MP3_QUALITIES,
    OPUS_BITRATES,
    VORBIS_QUALITIES,
    WAVPACK_LEVELS,
    ffmpeg_args_for_mp3_quality,
    ffmpeg_args_for_vorbis_quality,
    mp3_quality_from_bitrate,
    normalize_aac_quality,
    normalize_flac_compression,
    normalize_mp3_quality,
    normalize_opus_bitrate,
    normalize_vorbis_quality,
    normalize_wavpack_level,
    quality_row_title,
    rip_log_vorbis_quality,
    with_default_marker,
)
from ready2rip.tags.writer import TagWriter
from tests.test_job_build import _settings

_SCHEMA = Path(__file__).resolve().parents[1] / 'data' / 'io.github.gnostiko.ready2rip.gschema.xml'


def _schema_choices(key: str) -> list[str]:
    root = ET.parse(_SCHEMA).getroot()
    for node in root.iter('key'):
        if node.get('name') == key:
            return [c.get('value') for c in node.iter('choice')]
    raise AssertionError(key)


def _ids(table) -> list[str]:
    return [qid for qid, _label in table]


def test_mp3_lists_lame_vbr_presets_and_common_cbr() -> None:
    ids = _ids(MP3_QUALITIES)
    assert ids == ['v6', 'v4', 'v2', 'v0', 'cbr128', 'cbr192', 'cbr256', 'cbr320']
    labels = dict(MP3_QUALITIES)
    assert labels['v0'].startswith('V0') and '~245 kbps' in labels['v0']
    assert labels['cbr320'] == '320 kbps CBR'
    assert DEFAULT_MP3_QUALITY == 'v0'


def test_archive_formats_list_compressed_lossless_before_pcm() -> None:
    assert ENCODERS == (
        ('flac', 'FLAC'),
        ('alac', 'ALAC'),
        ('wavpack', 'WavPack'),
        ('wav', 'WAV'),
        ('aiff', 'AIFF'),
    )


def test_aac_lists_cbr_steps_and_two_vbr_levels() -> None:
    assert _ids(AAC_QUALITIES) == ['cbr128', 'cbr192', 'cbr256', 'cbr320', 'vbr3', 'vbr5']
    labels = dict(AAC_QUALITIES)
    assert labels['vbr3'] == 'VBR 3 (~200 kbps)'
    assert labels['vbr5'] == 'VBR 5 (~270 kbps)'


def test_opus_lists_common_bitrates() -> None:
    assert OPUS_BITRATES == (64, 96, 128, 160, 192, 256)


def test_vorbis_lists_useful_qualities_with_kbps_hint() -> None:
    assert _ids(VORBIS_QUALITIES) == ['q4', 'q5', 'q6', 'q8', 'q10']
    for qid, label in VORBIS_QUALITIES:
        assert label.startswith(qid.upper()) and 'kbps' in label
    kbps = [int(label.split('~')[1].split()[0]) for _q, label in VORBIS_QUALITIES]
    assert kbps == sorted(kbps)


def test_every_default_is_one_of_its_presets() -> None:
    assert DEFAULT_MP3_QUALITY in _ids(MP3_QUALITIES)
    assert DEFAULT_AAC_QUALITY in _ids(AAC_QUALITIES)
    assert DEFAULT_VORBIS_QUALITY in _ids(VORBIS_QUALITIES)
    assert DEFAULT_OPUS_BITRATE in OPUS_BITRATES
    assert DEFAULT_FLAC_COMPRESSION in dict(FLAC_LEVELS)
    assert DEFAULT_WAVPACK_LEVEL in dict(WAVPACK_LEVELS)


def test_schema_still_accepts_every_preset_and_retired_id() -> None:
    # GSettings ignores a stored value that is outside <choices>, so ids that
    # older versions wrote must stay valid in the schema even though the
    # dropdowns no longer offer them; they are mapped on load instead.
    mp3 = _schema_choices('mp3-quality')
    assert set(_ids(MP3_QUALITIES)) <= set(mp3)
    assert {f'v{n}' for n in range(10)} | {'cbr160'} <= set(mp3)
    aac = _schema_choices('aac-quality')
    assert set(_ids(AAC_QUALITIES)) <= set(aac) and {'vbr1', 'vbr2', 'vbr4', 'cbr160'} <= set(aac)
    vorbis = _schema_choices('vorbis-quality')
    assert set(_ids(VORBIS_QUALITIES)) <= set(vorbis) and {'q3', 'q7', 'q9'} <= set(vorbis)
    wavpack = _schema_choices('wavpack-compression')
    assert set(_ids(WAVPACK_LEVELS)) | {'extra'} <= set(wavpack)
    assert _schema_choices('also-encode-format') == [fid for fid, _l in ALSO_ENCODERS]


def test_schema_ranges_cover_every_stored_number() -> None:
    root = ET.parse(_SCHEMA).getroot()
    ranges = {
        node.get('name'): (int(r.get('min')), int(r.get('max')))
        for node in root.iter('key')
        if (r := node.find('range')) is not None
    }
    assert ranges['flac-compression'] == (0, 8)
    assert ranges['opus-bitrate'][0] <= 64 and ranges['opus-bitrate'][1] >= 256


@pytest.mark.parametrize(
    ('old', 'new'),
    [
        # Current presets are unchanged.
        *[(q, q) for q in ('v6', 'v4', 'v2', 'v0', 'cbr128', 'cbr192', 'cbr256', 'cbr320')],
        # Retired VBR steps go to the nearest preset by typical bitrate.
        ('v9', 'v6'),
        ('v8', 'v6'),
        ('v7', 'v6'),
        ('v5', 'v6'),
        ('v3', 'v4'),
        ('v1', 'v0'),
        ('cbr160', 'cbr192'),
        ('V1', 'v0'),
        # Garbage → the default.
        ('v10', 'v0'),
        ('', 'v0'),
        (None, 'v0'),
    ],
)
def test_mp3_stored_values_map_to_a_preset(old: str | None, new: str) -> None:
    assert normalize_mp3_quality(old) == new


@pytest.mark.parametrize(
    ('old', 'new'),
    [
        *[(q, q) for q in ('cbr128', 'cbr192', 'cbr256', 'cbr320', 'vbr3', 'vbr5')],
        ('vbr1', 'vbr3'),
        ('vbr2', 'vbr3'),
        ('vbr4', 'vbr5'),
        ('cbr160', 'cbr192'),
        ('junk', 'cbr256'),
    ],
)
def test_aac_stored_values_map_to_a_preset(old: str, new: str) -> None:
    assert normalize_aac_quality(old) == new


@pytest.mark.parametrize(
    ('old', 'new'),
    [
        *[(q, q) for q in ('q4', 'q5', 'q6', 'q8', 'q10')],
        ('q3', 'q4'),
        ('q7', 'q8'),
        ('q9', 'q8'),
        ('Q7', 'q8'),
        ('q11', 'q5'),
        (None, 'q5'),
    ],
)
def test_vorbis_stored_values_map_to_a_preset(old: str | None, new: str) -> None:
    assert normalize_vorbis_quality(old) == new


@pytest.mark.parametrize(
    ('old', 'new'),
    [
        (48, 64),
        (64, 64),
        (80, 96),  # a tie rounds up
        (112, 128),
        (128, 128),
        (144, 160),
        (160, 160),
        (176, 192),
        (192, 192),
        (224, 256),
        (256, 256),
        (320, 256),
        (512, 256),
        ('x', 160),
        (None, 160),
    ],
)
def test_opus_stored_bitrates_map_to_the_nearest_preset(old, new: int) -> None:
    assert normalize_opus_bitrate(old) == new


@pytest.mark.parametrize(
    ('old', 'new'),
    [(0, 0), (1, 0), (2, 3), (3, 3), (4, 5), (5, 5), (6, 5), (7, 8), (8, 8), (99, 8), ('x', 5)],
)
def test_flac_stored_levels_map_to_the_nearest_preset(old, new: int) -> None:
    assert normalize_flac_compression(old) == new


@pytest.mark.parametrize(
    ('old', 'new'),
    [
        ('fast', 'fast'),
        ('normal', 'normal'),
        ('high', 'high'),
        ('veryhigh', 'veryhigh'),
        ('extra', 'veryhigh'),
        ('junk', 'high'),
        (None, 'high'),
    ],
)
def test_wavpack_stored_values_map_to_a_preset(old, new: str) -> None:
    assert normalize_wavpack_level(old) == new


def test_legacy_mp3_bitrate_key_maps_to_the_nearest_cbr_step() -> None:
    assert mp3_quality_from_bitrate(320) == 'cbr320'
    assert mp3_quality_from_bitrate(160) == 'cbr192'  # ties round up
    assert mp3_quality_from_bitrate(96) == 'cbr128'
    assert mp3_quality_from_bitrate(300) == 'cbr320'


def test_default_marker_goes_inside_the_parentheses() -> None:
    assert with_default_marker('V0 (~245 kbps)', True) == 'V0 (~245 kbps, Default)'
    assert with_default_marker('256 kbps CBR', True) == '256 kbps CBR (Default)'
    assert with_default_marker('V2 (~190 kbps)', False) == 'V2 (~190 kbps)'


def test_quality_flags() -> None:
    assert ffmpeg_args_for_mp3_quality('v6') == ['-q:a', '6']
    assert ffmpeg_args_for_mp3_quality('cbr160') == ['-b:a', '192k', '-compression_level', '2']
    assert ffmpeg_args_for_vorbis_quality('q10') == ['-q:a', '10']
    assert rip_log_vorbis_quality('q6') == 'Q6 (~192 kbps) VBR'
    assert quality_row_title('vorbis') == 'Quality'


def test_vorbis_is_a_lossy_ogg_companion() -> None:
    assert 'vorbis' in ALSO_ENCODER_IDS
    assert is_lossy_format('vorbis') and not is_lossless_format('vorbis')
    assert ENCODE_EXTENSIONS['vorbis'] == '.ogg'
    assert format_folder_name('vorbis') == 'Vorbis'
    assert encode_format_list('flac', also_encode=True, also_format='vorbis') == ['flac', 'vorbis']


def test_vorbis_output_path_uses_ogg_extension(tmp_path: Path) -> None:
    album = AlbumMetadata(
        title='Album', artist='Artist', tracks=[TrackMetadata(number=1, title='T')]
    )
    _folder, path = build_output_paths(
        base_dir=tmp_path,
        album_folder_template='{album}',
        filename_template='{track:02d} - {title}',
        album=album,
        track_number=1,
        extension='.ogg',
    )
    assert path.name == '01 - T.ogg'


def test_bin_files_skip_the_vorbis_companion_folder(tmp_path: Path) -> None:
    flac = tmp_path / 'Album' / '01.flac'
    ogg = tmp_path / 'Album' / 'Vorbis' / '01.ogg'
    assert unique_album_dirs([flac, ogg], tmp_path / 'Album') == [tmp_path / 'Album']


def test_job_carries_vorbis_quality() -> None:
    job = job_from_settings(
        _settings(also_encode=True, also_encode_format='vorbis', vorbis_quality='q8'),
        track_numbers=[1],
    )
    assert job.also_encode_format == 'vorbis'
    assert job.vorbis_quality == 'q8'


def test_settings_store_roundtrip(monkeypatch) -> None:
    from tests.test_also_encode_directory import _memory_store

    store, gsettings = _memory_store(monkeypatch)
    snap = store.get()
    assert snap.vorbis_quality == 'q5'
    assert snap.aac_quality == 'cbr256' and snap.opus_bitrate == 160
    store.update(vorbis_quality='q8', also_encode_format='vorbis', mp3_quality='v6')
    snap = store.get()
    assert (snap.vorbis_quality, snap.also_encode_format, snap.mp3_quality) == (
        'q8',
        'vorbis',
        'v6',
    )
    assert gsettings.get_string('vorbis-quality') == 'q8'
    store.update(aac_quality='cbr192', opus_bitrate=64)
    assert store.get().aac_quality == 'cbr192' and store.get().opus_bitrate == 64
    assert store.get().aac_bitrate == 192  # legacy mirror follows CBR presets
    # A retired id handed to the store is mapped, not written as-is.
    store.update(aac_quality='cbr160', opus_bitrate=320, flac_compression=2)
    snap = store.get()
    assert (snap.aac_quality, snap.opus_bitrate, snap.flac_compression) == ('cbr192', 256, 3)
    assert (
        gsettings.get_string('aac-quality') == 'cbr192' and gsettings.get_int('opus-bitrate') == 256
    )


@pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg not installed')
def test_vorbis_gets_vorbis_comments_and_cover_like_opus(tmp_path: Path) -> None:
    from ready2rip.rip.encode import missing_encoder_message

    if missing_encoder_message('vorbis') or missing_encoder_message('opus'):
        pytest.skip('ffmpeg lacks libvorbis / libopus')
    from mutagen.flac import Picture
    from mutagen.oggopus import OggOpus
    from mutagen.oggvorbis import OggVorbis
    from PIL import Image

    jpeg = tmp_path / 'c.jpg'
    Image.new('RGB', (64, 48), (200, 30, 30)).save(jpeg, format='JPEG')
    album = AlbumMetadata(
        title='Fortitude',
        artist='Gojira',
        tracks=[TrackMetadata(number=1, title='Born for One Thing', artist='Gojira')],
    )
    results = {}
    for suffix, cls in (('.ogg', OggVorbis), ('.opus', OggOpus)):
        path = tmp_path / f'a{suffix}'
        codec = 'libvorbis' if suffix == '.ogg' else 'libopus'
        subprocess.run(
            ['ffmpeg', '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo',
             '-t', '1', '-c:a', codec, str(path)],
            check=True,
        )  # fmt: skip
        writer = TagWriter()
        writer.write_album_tags(path, album, 1, total_tracks=1, encoder='ffmpeg 7.1 (x)')
        writer.embed_artwork(path, jpeg.read_bytes(), 'image/jpeg')
        audio = cls(path)
        pic = Picture(base64.b64decode(audio['metadata_block_picture'][0]))
        results[suffix] = (
            audio['TITLE'],
            audio['ALBUM'],
            audio['ENCODER'],
            pic.mime,
            pic.type,
            (pic.width, pic.height),
        )
    assert results['.ogg'] == results['.opus']
    assert results['.ogg'][0] == ['Born for One Thing']
    assert results['.ogg'][3:] == ('image/jpeg', 3, (64, 48))


def test_fresh_install_defaults_to_the_documented_presets(monkeypatch) -> None:
    """MP3 must be V0, not CBR 320 from the legacy mp3-bitrate key's own default."""
    from tests.test_also_encode_directory import _memory_store

    store, _gs = _memory_store(monkeypatch)
    snap = store.get()
    assert snap.mp3_quality == 'v0'
    assert snap.aac_quality == 'cbr256'
    assert (snap.flac_compression, snap.wavpack_compression) == (5, 'high')
    assert (snap.opus_bitrate, snap.vorbis_quality) == (160, 'q5')


def test_old_stored_values_load_as_the_nearest_preset(monkeypatch) -> None:
    from tests.test_also_encode_directory import _memory_store

    store, gs = _memory_store(
        monkeypatch,
        **{
            'mp3-quality': 'v1',
            'aac-quality': 'vbr4',
            'vorbis-quality': 'q9',
            'wavpack-compression': 'extra',
        },
    )
    gs.set_int('flac-compression', 2)
    gs.set_int('opus-bitrate', 320)
    snap = store.get()
    assert snap.mp3_quality == 'v0'
    assert snap.aac_quality == 'vbr5'
    assert snap.vorbis_quality == 'q8'
    assert snap.wavpack_compression == 'veryhigh'
    assert (snap.flac_compression, snap.opus_bitrate) == (3, 256)


def test_legacy_bitrate_keys_still_migrate_when_the_new_key_is_unset(monkeypatch) -> None:
    from tests.test_also_encode_directory import _memory_store

    store, gs = _memory_store(monkeypatch)
    gs.set_int('mp3-bitrate', 160)
    gs.set_int('aac-bitrate', 160)
    snap = store.get()
    assert (snap.mp3_quality, snap.aac_quality) == ('cbr192', 'cbr192')
