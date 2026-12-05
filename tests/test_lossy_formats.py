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
    MP3_QUALITIES,
    OPUS_BITRATES,
    VORBIS_QUALITIES,
    ffmpeg_args_for_mp3_quality,
    ffmpeg_args_for_vorbis_quality,
    normalize_aac_quality,
    normalize_also_encode_format,
    normalize_mp3_quality,
    normalize_vorbis_quality,
    quality_row_title,
    rip_log_vorbis_quality,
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


def test_mp3_lists_vbr_v0_to_v9_and_common_cbr() -> None:
    ids = _ids(MP3_QUALITIES)
    assert [f'v{n}' for n in range(9, -1, -1)] == ids[:10]
    assert ids[10:] == ['cbr128', 'cbr160', 'cbr192', 'cbr256', 'cbr320']
    labels = dict(MP3_QUALITIES)
    assert labels['v0'].startswith('V0') and '~245 kbps' in labels['v0']
    assert labels['cbr160'] == '160 kbps CBR'


def test_aac_lists_vbr_1_to_5_and_common_cbr() -> None:
    assert _ids(AAC_QUALITIES) == [
        'vbr1',
        'vbr2',
        'vbr3',
        'vbr4',
        'vbr5',
        'cbr128',
        'cbr160',
        'cbr192',
        'cbr256',
        'cbr320',
    ]


def test_opus_lists_common_bitrates() -> None:
    assert OPUS_BITRATES == (64, 96, 128, 160, 192, 256, 320)


def test_vorbis_lists_q3_to_q10_with_kbps_hint() -> None:
    assert _ids(VORBIS_QUALITIES) == [f'q{n}' for n in range(3, 11)]
    for qid, label in VORBIS_QUALITIES:
        assert label.startswith(qid.upper()) and 'kbps' in label
    kbps = [int(label.split('~')[1].split()[0]) for _q, label in VORBIS_QUALITIES]
    assert kbps == sorted(kbps)


def test_schema_choices_match_the_lists() -> None:
    assert _schema_choices('mp3-quality') == _ids(MP3_QUALITIES)
    assert _schema_choices('aac-quality') == _ids(AAC_QUALITIES)
    assert _schema_choices('vorbis-quality') == _ids(VORBIS_QUALITIES)
    assert _schema_choices('also-encode-format') == [fid for fid, _l in ALSO_ENCODERS]


def test_previously_stored_values_stay_valid() -> None:
    for old in ('v5', 'v4', 'v3', 'v2', 'v1', 'v0', 'cbr128', 'cbr192', 'cbr256', 'cbr320'):
        assert normalize_mp3_quality(old) == old
    for old in ('vbr1', 'vbr3', 'vbr5', 'cbr128', 'cbr192', 'cbr256', 'cbr320'):
        assert normalize_aac_quality(old) == old
    for old in (96, 128, 160, 192, 256):  # old Opus presets are still offered
        assert old in OPUS_BITRATES
    assert normalize_mp3_quality('v10') == 'v0'
    assert normalize_aac_quality('junk') == 'cbr256'
    assert normalize_vorbis_quality(None) == 'q5'
    assert normalize_vorbis_quality('Q7') == 'q7'
    assert normalize_vorbis_quality('q11') == 'q5'
    assert normalize_also_encode_format('vorbis') == 'vorbis'
    assert normalize_also_encode_format('ogg') == 'mp3'  # unknown → default, as before


def test_quality_flags() -> None:
    assert ffmpeg_args_for_mp3_quality('v9') == ['-q:a', '9']
    assert ffmpeg_args_for_mp3_quality('cbr160') == ['-b:a', '160k']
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
    store.update(aac_quality='cbr160', opus_bitrate=64)
    assert store.get().aac_quality == 'cbr160' and store.get().opus_bitrate == 64
    assert store.get().aac_bitrate == 160  # legacy mirror follows CBR presets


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
