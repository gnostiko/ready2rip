"""Metadata preferences: gi-free source checks (no PyGObject needed)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / 'src' / 'ready2rip' / 'ui'


def _read(name: str) -> str:
    return (UI / name).read_text(encoding='utf-8')


def test_metadata_groups_have_no_description_or_row_subtitles():
    src = _read('prefs_metadata.py')
    assert 'set_description' not in src
    assert 'description=' not in src
    assert 'subtitle' not in src.lower()


def test_metadata_hints_are_header_popovers():
    src = _read('prefs_metadata.py')
    for group in ('artwork_group', 'lyrics_group', 'tags_group'):
        assert re.search(rf'window\.{group}\.set_header_suffix\(\s*info_button\(', src), group
    assert 'lookup_group.set_header_suffix' not in src


def test_metadata_groups_defined_without_description():
    window = (ROOT / 'src' / 'ready2rip' / 'window.py').read_text(encoding='utf-8')
    for name in ('lookup', 'artwork', 'lyrics', 'tags'):
        m = re.search(rf'self\.{name}_group = Adw\.PreferencesGroup\(([^)]*)\)', window)
        assert m, name
        assert 'description' not in m.group(1), name
    # Loudness and Ripper Tag now live in one Tags group.
    assert 'loudness_group' not in window
    assert 'encode_tags_group' not in window


def test_lyrics_save_modes_keep_ids_and_use_plain_labels():
    from ready2rip.settings_defs import LYRICS_SAVE_MODES, normalize_lyrics_save_mode

    assert [mid for mid, _ in LYRICS_SAVE_MODES] == ['both', 'embed', 'sidecar']
    assert [label for _, label in LYRICS_SAVE_MODES] == [
        'Tags and Sidecar Files',
        'Tags',
        'Sidecar Files',
    ]
    assert normalize_lyrics_save_mode('weird') == 'both'


def test_metadata_settings_keys_are_unchanged():
    schema = (ROOT / 'data' / 'io.github.gnostiko.ready2rip.gschema.xml').read_text(
        encoding='utf-8'
    )
    for key in (
        'use-musicbrainz',
        'auto-lookup-metadata',
        'rich-credits',
        'fetch-artwork',
        'artwork-source-caa',
        'artwork-source-itunes',
        'embed-artwork',
        'embed-artwork-lossless',
        'artwork-max-size',
        'artwork-max-size-lossless',
        'apply-replaygain',
        'add-ripper-tag',
        'fetch-lyrics',
        'embed-lyrics',
        'lyrics-save-mode',
    ):
        assert f'name="{key}"' in schema, key


def test_sound_check_is_gone_from_the_app():
    schema = (ROOT / 'data' / 'io.github.gnostiko.ready2rip.gschema.xml').read_text(
        encoding='utf-8'
    )
    assert 'write-sound-check' not in schema
    assert not (ROOT / 'src' / 'ready2rip' / 'rip' / 'soundcheck.py').exists()
    for path in (ROOT / 'src').rglob('*.py'):
        text = path.read_text(encoding='utf-8').lower()
        for needle in ('itunnorm', 'sound_check', 'soundcheck', 'player normalization'):
            assert needle not in text, f'{needle} in {path}'


def test_embed_titles_and_popover_text_use_format_names():
    src = _read('prefs_metadata.py')
    assert "title=_('Embed in Archive Format')" in src
    assert "title=_('Embed in Portable Copy')" in src
    assert src.index("title=_('Embed in Archive Format')") < src.index(
        "title=_('Embed in Portable Copy')"
    )
    assert 'Embed in Lossy' not in src and 'Embed in Lossless' not in src
    assert 'WAV and AIFF' in src and 'ID3' in src


def test_ripping_info_popovers_name_every_option():
    src = _read('prefs_ripping.py')
    for group in ('verify_group', 'extras_group'):
        assert re.search(rf'window\.{group}\.set_header_suffix\(', src), group
    assert 'automation_group.set_header_suffix' not in src
    assert 'set_tooltip_text' not in src and 'set_subtitle' not in src
    assert 'set_description' not in src and 'description=' not in src


def test_tags_help_mentions_tag_detail_and_sort_names():
    source = _read('prefs_metadata.py')
    block = source[source.index('TAGS_HELP = N_(') :]
    block = block[: block.index('\n)\n')]
    assert '<b>Tag Detail</b>' in block
    assert '<b>Sort Names</b>' in block
    assert '<b>Multiple Artists</b>' in block
    assert 'file and folder names' in block
    assert 'MusicBrainz IDs' in block
    assert 'Standard' in block and 'Complete' in block
    assert 'always written' not in block
    filename_help = _read('prefs_naming.py')
    fn_block = filename_help[filename_help.index('FILENAME_HELP = N_(') :]
    fn_block = fn_block[: fn_block.index('\n)\n')]
    assert 'Multiple Artists' not in fn_block
