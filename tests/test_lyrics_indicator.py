# SPDX-License-Identifier: GPL-3.0-or-later
"""Lyrics indicator state: row kind, "Lyrics N of M" summary, live progress (gi-free)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.metadata.lyrics import (
    LYRICS_KIND_CAPTIONS,
    LYRICS_KIND_LABELS,
    LYRICS_PLAIN,
    LYRICS_SYNCED,
    LrclibClient,
    LyricsResult,
    _RateLimitFatal,
    lyrics_kind,
    lyrics_view,
    strip_lrc_timestamps,
)
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata

SRC = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip'


def _album(*lyrics: tuple[str, str]) -> AlbumMetadata:
    return AlbumMetadata(
        title='Album',
        artist='Artist',
        tracks=[
            TrackMetadata(number=i, title=f'T{i}', artist='Artist', lyrics=p, lyrics_synced=s)
            for i, (p, s) in enumerate(lyrics, start=1)
        ],
    )


def test_kind_is_synced_plain_or_none() -> None:
    assert lyrics_kind(TrackMetadata(1, 'a', 'b', lyrics_synced='[00:01.00]x')) == LYRICS_SYNCED
    # Synced wins even when the plain text is present as well.
    assert (
        lyrics_kind(TrackMetadata(1, 'a', 'b', lyrics='x', lyrics_synced='[00:01.00]x'))
        == LYRICS_SYNCED
    )
    assert lyrics_kind(TrackMetadata(1, 'a', 'b', lyrics='words')) == LYRICS_PLAIN
    assert lyrics_kind(TrackMetadata(1, 'a', 'b')) is None
    assert lyrics_kind(TrackMetadata(1, 'a', 'b', lyrics='  \n', lyrics_synced=' ')) is None
    assert lyrics_kind(None) is None


def test_instrumental_tracks_show_nothing() -> None:
    track = TrackMetadata(1, 'a', 'b', lyrics_source='lrclib-instrumental')
    assert lyrics_kind(track) is None


def test_button_labels_and_captions() -> None:
    assert LYRICS_KIND_LABELS == {'synced': 'Show synced lyrics', 'plain': 'Show plain lyrics'}
    assert LYRICS_KIND_CAPTIONS == {'synced': 'Synced', 'plain': 'Plain'}


def test_strip_timestamps_basic_and_fractions() -> None:
    lrc = '[00:12.00]Line one\n[01:05.5]Line two\n[10:00:25]Line three\n[123:45.678]Long'
    assert strip_lrc_timestamps(lrc) == 'Line one\nLine two\nLine three\nLong'


def test_strip_timestamps_multiple_stamps_and_word_stamps() -> None:
    lrc = '[00:05.00][00:30.20]Chorus line\n[00:09.00]Hello <00:09.40>world <00:09.90>again'
    assert strip_lrc_timestamps(lrc) == 'Chorus line\nHello world again'


def test_strip_timestamps_drops_metadata_tags_but_keeps_bracketed_words() -> None:
    lrc = '[ar:Gojira]\n[ti:Amazonia]\n[offset:+200]\n[00:01.00][Chorus]\n[00:02.00]Sing [loud]'
    assert strip_lrc_timestamps(lrc) == '[Chorus]\nSing [loud]'


def test_strip_timestamps_turns_empty_stamps_into_single_stanza_breaks() -> None:
    lrc = '[00:01.00]A\n[00:02.00]\n[00:03.00]\n\n[00:04.00]B\n[00:05.00]\n'
    assert strip_lrc_timestamps(lrc) == 'A\n\nB'


def test_strip_timestamps_handles_crlf_and_empty_input() -> None:
    assert strip_lrc_timestamps('[00:01.00]A\r\n[00:02.00]B\r\n') == 'A\nB'
    assert strip_lrc_timestamps('') == ''
    assert strip_lrc_timestamps('[00:01.00]') == ''


def test_strip_timestamps_never_leaves_a_stamp_behind() -> None:
    out = strip_lrc_timestamps('[00:01.00]one\n[00:02.00] two \n[00:03.00][00:04.00]three')
    assert '[0' not in out and out == 'one\ntwo\nthree'


def test_view_for_synced_track_has_no_timestamps_and_a_caption() -> None:
    track = TrackMetadata(
        3, 'Born for One Thing', 'Gojira', lyrics='x', lyrics_synced='[00:01.00]Hi\n[00:02.00]There'
    )
    view = lyrics_view(track)
    assert view is not None
    assert (view.kind, view.caption, view.title) == ('synced', 'Synced', 'Born for One Thing')
    assert view.text == 'Hi\nThere'


def test_view_for_plain_track_keeps_the_text_as_is() -> None:
    track = TrackMetadata(1, 'T', 'A', lyrics='  Verse\n\nChorus  ')
    view = lyrics_view(track)
    assert (view.kind, view.caption, view.text) == ('plain', 'Plain', 'Verse\n\nChorus')


def test_view_title_falls_back_and_missing_lyrics_give_none() -> None:
    track = TrackMetadata(7, '', 'A', lyrics='words')
    assert lyrics_view(track, fallback_title='Track 07').title == 'Track 07'
    assert lyrics_view(TrackMetadata(1, 'T', 'A')) is None
    assert lyrics_view(None) is None
    assert lyrics_view(TrackMetadata(1, 'T', 'A', lyrics_source='lrclib-instrumental')) is None


def test_view_with_stamp_only_synced_falls_back_to_plain_or_none() -> None:
    only = TrackMetadata(1, 'T', 'A', lyrics_synced='[00:01.00]\n[00:02.00]')
    assert lyrics_view(only) is None
    both = TrackMetadata(1, 'T', 'A', lyrics='plain text', lyrics_synced='[00:01.00]')
    assert lyrics_view(both).text == 'plain text'


def _disc(n: int) -> DiscInfo:
    return DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=i, length_sectors=7500, start_sector=i * 7500) for i in range(n)],
    )


def test_fetch_album_reports_each_track_as_it_is_done() -> None:
    client = LrclibClient(min_interval=0.0)
    album = _album(('', ''), ('kept', ''), ('', ''), ('', ''))
    answers = {
        'T1': LyricsResult(synced='[00:01.00]one'),
        'T3': LyricsResult(plain='three'),
        'T4': None,
    }
    seen: list[tuple[int, bool, str]] = []

    def fake_fetch(**kw):
        return answers[kw['title']]

    def on_track(track, changed):
        # The track is already filled in when the callback runs.
        seen.append((track.number, changed, lyrics_kind(track) or ''))

    with patch.object(client, 'fetch_for_track', side_effect=fake_fetch):
        updated = client.fetch_album(album, _disc(4), on_track=on_track)
    assert updated == 2
    assert seen == [
        (1, True, 'synced'),
        (2, False, 'plain'),  # already had lyrics: visited, untouched
        (3, True, 'plain'),
        (4, False, ''),
    ]


def test_fetch_album_survives_a_failing_progress_callback() -> None:
    client = LrclibClient(min_interval=0.0)
    album = _album(('', ''), ('', ''))

    def boom(track, changed):
        raise RuntimeError('ui went away')

    with patch.object(client, 'fetch_for_track', return_value=LyricsResult(plain='x')):
        assert client.fetch_album(album, _disc(2), on_track=boom) == 2


def test_fetch_album_rate_limit_stops_without_reporting_the_failed_track() -> None:
    client = LrclibClient(min_interval=0.0)
    album = _album(('', ''), ('', ''), ('', ''))
    calls = {'n': 0}

    def fake_fetch(**kw):
        calls['n'] += 1
        if calls['n'] == 2:
            raise _RateLimitFatal('429')
        return LyricsResult(plain='x')

    seen: list[int] = []
    with patch.object(client, 'fetch_for_track', side_effect=fake_fetch):
        updated = client.fetch_album(
            album, _disc(3), on_track=lambda track, changed: seen.append(track.number)
        )
    assert updated == 1
    assert seen == [1]


def test_fetch_album_without_callback_is_unchanged() -> None:
    client = LrclibClient(min_interval=0.0)
    album = _album(('', ''))
    with patch.object(client, 'fetch_for_track', return_value=LyricsResult(instrumental=True)):
        assert client.fetch_album(album, _disc(1)) == 1
    assert album.tracks[0].lyrics_source == 'lrclib-instrumental'
    assert lyrics_kind(album.tracks[0]) is None


def test_template_cover_badges_are_siblings_and_lyrics_badge_is_gone() -> None:
    root = ET.parse(SRC / 'window.ui').getroot()
    parents = {child: parent for parent in root.iter() for child in parent}
    by_id = {el.get('id'): el for el in root.iter('object') if el.get('id')}
    row = by_id['cover_meta_row']
    for name in ('cover_size_label', 'cover_embed_lossless_label', 'cover_embed_lossy_label'):
        label = by_id[name]
        assert label.get('class') == 'GtkLabel'
        # <object> sits inside a <child> directly under the badge row.
        assert parents[parents[label]] is row, name
        assert not label.findall('child'), f'{name} must not nest other widgets'
    order = [c.find('object').get('id') for c in row.findall('child')]
    assert order == ['cover_size_label', 'cover_embed_lossless_label', 'cover_embed_lossy_label']
    assert 'cover_lyrics_label' not in by_id


def test_lyrics_summary_is_removed_everywhere() -> None:
    for path in SRC.rglob('*.py'):
        text = path.read_text(encoding='utf-8')
        for gone in (
            'cover_lyrics_label',
            'LyricsCheckState',
            'lyrics_summary',
            'LyricsSummary',
            'count_lyrics',
            '_lyrics_state',
            'Lyrics {',
        ):
            assert gone not in text, f'{gone} still in {path.name}'
    assert 'cover_lyrics_label' not in (SRC / 'window.ui').read_text(encoding='utf-8')


def test_row_lyrics_button_is_a_flat_menu_button_with_a_popover() -> None:
    text = (SRC / 'ui' / 'album_edit.py').read_text(encoding='utf-8')
    block = text.split('def make_lyrics_slot')[1].split('def make_track_edit_row')[0]
    assert 'Gtk.MenuButton()' in block
    assert "add_css_class('flat')" in block and "add_css_class('circular')" in block
    assert 'set_create_popup_func' in text
    popover = (SRC / 'ui' / 'lyrics_popover.py').read_text(encoding='utf-8')
    assert 'Gtk.ScrolledWindow' in popover and 'set_selectable(True)' in popover
    assert 'set_max_content_height' in popover
    meta = (SRC / 'ui' / 'window_metadata.py').read_text(encoding='utf-8')
    block = meta.split('def _on_lyrics_track_checked')[1].split('def _choose_local_artwork')[0]
    assert '_toast(' not in block  # live updates stay silent
