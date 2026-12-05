# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for multi-artist formatting styles."""

from __future__ import annotations

from ready2rip.tags.artists import (
    ARTIST_STYLE_FEAT,
    ARTIST_STYLE_SEMICOLON,
    ARTIST_STYLE_SLASH,
    artist_style_for_container,
    format_artists,
    join_names_natural,
    normalize_artists,
    split_artists,
)


def test_split_and_normalize() -> None:
    assert split_artists('A; B; C') == ['A', 'B', 'C']
    assert normalize_artists(' A;B ;; C ') == 'A; B; C'


def test_join_names_natural() -> None:
    assert join_names_natural(['A']) == 'A'
    assert join_names_natural(['A', 'B']) == 'A & B'
    assert join_names_natural(['A', 'B', 'C']) == 'A, B & C'
    assert join_names_natural(['A', 'B', 'C', 'D']) == 'A, B, C & D'


def test_format_artists_styles() -> None:
    value = 'Main; Guest; Other'
    assert format_artists(value, ARTIST_STYLE_SEMICOLON) == 'Main; Guest; Other'
    assert format_artists(value, ARTIST_STYLE_SLASH) == 'Main / Guest / Other'
    assert format_artists(value, ARTIST_STYLE_FEAT) == 'Main feat. Guest & Other'
    assert format_artists('Solo', ARTIST_STYLE_FEAT) == 'Solo'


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
            ARTIST_STYLE_SLASH,
            encode_format='aac',
            m4a_feat_artists=True,
        )
        == ARTIST_STYLE_SLASH
    )
    assert (
        artist_style_for_container(
            ARTIST_STYLE_FEAT,
            suffix='.m4a',
        )
        == ARTIST_STYLE_FEAT
    )
