# SPDX-License-Identifier: GPL-3.0-or-later
"""MusicBrainz credit / work parsing (no network)."""

from __future__ import annotations

from ready2rip.metadata.mb_credits import (
    credits_from_recording,
    credits_from_release,
    is_va_album_artist,
    release_group_is_compilation,
    release_group_primary_type,
)
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata, album_shows_credit_fields


def test_credits_multi_composer_and_lyricist() -> None:
    recording = {
        'relations': [
            {
                'type': 'composer',
                'target-type': 'artist',
                'artist': {'name': 'Lennon'},
            },
            {
                'type': 'composer',
                'target-type': 'artist',
                'artist': {'name': 'McCartney'},
            },
            {
                'type': 'lyricist',
                'target-type': 'artist',
                'artist': {'name': 'Lennon'},
            },
            {
                'type': 'performance',
                'target-type': 'work',
                'work': {'id': 'w1', 'title': 'Let It Be'},
            },
        ]
    }
    out = credits_from_recording(recording)
    assert out['composer'] == 'Lennon; McCartney'
    assert out['lyricist'] == 'Lennon'
    assert out['work'] == 'Let It Be'
    assert out['showmovement'] is False
    assert out['movement'] == ''


def test_credits_classical_part_of_parent() -> None:
    recording = {
        'relations': [
            {
                'type': 'conductor',
                'target-type': 'artist',
                'artist': {'name': 'Karajan'},
            },
            {
                'type': 'performance',
                'target-type': 'work',
                'work': {
                    'id': 'part1',
                    'title': 'I. Allegro',
                    'relations': [
                        {
                            'type': 'part of',
                            'ordering-key': 1,
                            'work': {
                                'id': 'parent1',
                                'title': 'Symphony no. 5',
                                'relations': [
                                    {
                                        'type': 'composer',
                                        'artist': {'name': 'Beethoven'},
                                    },
                                    {
                                        'type': 'parts',
                                        'work': {'id': 'part1', 'title': 'I. Allegro'},
                                    },
                                    {
                                        'type': 'parts',
                                        'work': {'id': 'part2', 'title': 'II. Andante'},
                                    },
                                ],
                            },
                        }
                    ],
                },
            },
        ]
    }
    out = credits_from_recording(recording)
    assert out['conductor'] == 'Karajan'
    assert out['composer'] == 'Beethoven'
    assert out['work'] == 'Symphony no. 5'
    assert out['movement'] == 'I. Allegro'
    assert out['showmovement'] is True
    assert out['movementnumber'] == 1
    assert out['movementtotal'] == 2


def test_credits_rich_off_keeps_composer_only() -> None:
    recording = {
        'relations': [
            {
                'type': 'composer',
                'target-type': 'artist',
                'artist': {'name': 'Bach'},
            },
            {
                'type': 'producer',
                'target-type': 'artist',
                'artist': {'name': 'George Martin'},
            },
            {
                'type': 'instrument',
                'target-type': 'artist',
                'artist': {'name': 'Miles Davis'},
                'attributes': ['trumpet'],
            },
        ]
    }
    out = credits_from_recording(recording, rich=False)
    assert out['composer'] == 'Bach'
    assert out['producer'] == ''
    assert out['performer'] == ''
    assert out['work'] == ''


def test_credits_performer_producer_and_orchestra() -> None:
    recording = {
        'relations': [
            {
                'type': 'producer',
                'target-type': 'artist',
                'artist': {'name': 'Teo Macero'},
            },
            {
                'type': 'engineer',
                'target-type': 'artist',
                'artist': {'name': 'Fred Plaut'},
            },
            {
                'type': 'mix',
                'target-type': 'artist',
                'artist': {'name': 'Frank Laico'},
            },
            {
                'type': 'instrument',
                'target-type': 'artist',
                'artist': {'name': 'Miles Davis'},
                'attributes': ['trumpet'],
            },
            {
                'type': 'instrument',
                'target-type': 'artist',
                'artist': {'name': 'John Coltrane', 'type': 'Person'},
                'attributes': ['tenor saxophone'],
            },
            {
                'type': 'orchestra',
                'target-type': 'artist',
                'artist': {
                    'name': 'Columbia Symphony Orchestra',
                    'type': 'Orchestra',
                },
            },
        ]
    }
    out = credits_from_recording(recording)
    assert out['producer'] == 'Teo Macero'
    assert out['engineer'] == 'Fred Plaut'
    assert out['mixer'] == 'Frank Laico'
    assert out['performer'] == ('Miles Davis (trumpet); John Coltrane (tenor saxophone)')
    assert out['orchestra'] == 'Columbia Symphony Orchestra'


def test_credits_from_release_album_level() -> None:
    release = {
        'relations': [
            {
                'type': 'producer',
                'target-type': 'artist',
                'artist': {'name': 'Rick Rubin'},
            }
        ]
    }
    out = credits_from_release(release, rich=True)
    assert out['producer'] == 'Rick Rubin'
    assert credits_from_release(release, rich=False)['producer'] == ''


def test_release_group_compilation_and_va() -> None:
    assert release_group_is_compilation({'secondary-types': ['Compilation']})
    assert not release_group_is_compilation({'secondary-types': ['Live']})
    assert release_group_primary_type({'primary-type': 'Classical'}) == 'Classical'
    assert is_va_album_artist('Various Artists')
    assert not is_va_album_artist('Radiohead')


def test_album_shows_credit_fields() -> None:
    assert not album_shows_credit_fields(AlbumMetadata(title='X', artist='Y'))
    assert album_shows_credit_fields(
        AlbumMetadata(title='X', artist='Y', release_group_primary_type='Classical')
    )
    assert album_shows_credit_fields(
        AlbumMetadata(
            title='X',
            artist='Y',
            tracks=[TrackMetadata(number=1, composer='Bach')],
        )
    )
    assert album_shows_credit_fields(AlbumMetadata(title='X', artist='Y', genre='Classical'))
    assert album_shows_credit_fields(AlbumMetadata(title='X', artist='Y', producer='Rick Rubin'))
    # Substring must not match (e.g. "operatic" / compound names).
    assert not album_shows_credit_fields(
        AlbumMetadata(title='X', artist='Y', genre='operatic rock')
    )


def test_credits_conductor_from_work_relations() -> None:
    recording = {
        'relations': [
            {
                'type': 'performance',
                'target-type': 'work',
                'work': {
                    'id': 'w1',
                    'title': 'Concerto',
                    'relations': [
                        {
                            'type': 'conductor',
                            'artist': {'name': 'Bernstein'},
                        },
                        {
                            'type': 'composer',
                            'artist': {'name': 'Barber'},
                        },
                    ],
                },
            }
        ]
    }
    out = credits_from_recording(recording)
    assert out['conductor'] == 'Bernstein'
    assert out['composer'] == 'Barber'
    assert out['work'] == 'Concerto'
