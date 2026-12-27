# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for multi-artist formatting styles."""

from __future__ import annotations

from ready2rip.tags.artists import (
    ARTIST_STYLE_FEAT,
    ARTIST_STYLE_FEAT_TITLE,
    ARTIST_STYLE_SEMICOLON,
    ARTIST_STYLE_SEPARATE,
    ARTIST_STYLES,
    DEFAULT_ARTIST_STYLE,
    artist_style_for_container,
    artist_tag_values,
    format_artists,
    join_names_natural,
    multi_artist_tag_values,
    normalize_artist_style,
    normalize_artists,
    split_artists,
    title_with_feat,
)


def test_split_and_normalize() -> None:
    assert split_artists('A; B; C') == ['A', 'B', 'C']
    assert normalize_artists(' A;B ;; C ') == 'A; B; C'


def test_join_names_natural() -> None:
    assert join_names_natural(['A']) == 'A'
    assert join_names_natural(['A', 'B']) == 'A & B'
    assert join_names_natural(['A', 'B', 'C']) == 'A, B & C'
    assert join_names_natural(['A', 'B', 'C', 'D']) == 'A, B, C & D'


def test_artist_styles_are_the_four_honest_options() -> None:
    assert [sid for sid, _label in ARTIST_STYLES] == [
        'separate',
        'semicolon',
        'feat',
        'feat_title',
    ]
    assert [label for _sid, label in ARTIST_STYLES] == [
        'Separate Tags',
        'Semicolon ;',
        'feat. in Artist',
        'feat. in Title',
    ]
    assert DEFAULT_ARTIST_STYLE == ARTIST_STYLE_SEPARATE


def test_legacy_slash_and_unknown_styles_normalize_to_separate() -> None:
    assert normalize_artist_style('slash') == ARTIST_STYLE_SEPARATE
    assert normalize_artist_style('SLASH') == ARTIST_STYLE_SEPARATE
    assert normalize_artist_style('') == ARTIST_STYLE_SEPARATE
    assert normalize_artist_style(None) == ARTIST_STYLE_SEPARATE
    assert normalize_artist_style('nope') == ARTIST_STYLE_SEPARATE
    assert normalize_artist_style('semicolon') == ARTIST_STYLE_SEMICOLON


def test_format_artists_styles() -> None:
    value = 'Main; Guest; Other'
    assert format_artists(value, ARTIST_STYLE_SEPARATE) == 'Main; Guest; Other'
    assert format_artists(value, ARTIST_STYLE_SEMICOLON) == 'Main; Guest; Other'
    assert format_artists(value, ARTIST_STYLE_FEAT) == 'Main feat. Guest & Other'
    assert format_artists(value, ARTIST_STYLE_FEAT_TITLE) == 'Main'
    assert format_artists('Solo', ARTIST_STYLE_FEAT) == 'Solo'
    assert format_artists(value, 'slash') == 'Main; Guest; Other'


def test_title_with_feat_skips_an_existing_credit() -> None:
    artists = 'Main; Guest; Other'
    assert title_with_feat('Song', artists) == 'Song (feat. Guest & Other)'
    assert title_with_feat('Song (feat. Guest)', artists) == 'Song (feat. Guest)'
    assert title_with_feat('Song FEAT. Guest', artists) == 'Song FEAT. Guest'
    assert title_with_feat('Song ft. Guest', artists) == 'Song ft. Guest'
    assert title_with_feat('Song FT. Guest', artists) == 'Song FT. Guest'
    assert title_with_feat('Song', 'Solo') == 'Song'
    # ``soft.`` is not a guest credit.
    assert title_with_feat('soft. Song', artists) == 'soft. Song (feat. Guest & Other)'


def test_tag_values_follow_each_style() -> None:
    value = 'Main; Guest; Other'
    assert artist_tag_values(value, 'separate') == ('Main', 'Guest', 'Other')
    assert artist_tag_values(value, 'semicolon') == ('Main; Guest; Other',)
    assert artist_tag_values(value, 'feat') == ('Main feat. Guest & Other',)
    assert artist_tag_values(value, 'feat_title') == ('Main',)
    assert artist_tag_values(value, 'slash') == ('Main', 'Guest', 'Other')
    assert multi_artist_tag_values(value, 'separate') == ()
    assert multi_artist_tag_values(value, 'semicolon') == ('Main', 'Guest', 'Other')
    assert multi_artist_tag_values(value, 'feat') == ('Main', 'Guest', 'Other')
    assert multi_artist_tag_values(value, 'feat_title') == ('Main', 'Guest', 'Other')
    assert multi_artist_tag_values('Solo', 'semicolon') == ()


def test_artist_style_for_container_no_m4a_override() -> None:
    assert (
        artist_style_for_container(
            ARTIST_STYLE_SEMICOLON,
            suffix='.m4a',
            m4a_feat_artists=True,
        )
        == ARTIST_STYLE_SEMICOLON
    )
    assert (
        artist_style_for_container(
            'slash',
            encode_format='aac',
            m4a_feat_artists=True,
        )
        == ARTIST_STYLE_SEPARATE
    )
    assert (
        artist_style_for_container(
            ARTIST_STYLE_FEAT,
            suffix='.m4a',
        )
        == ARTIST_STYLE_FEAT
    )
