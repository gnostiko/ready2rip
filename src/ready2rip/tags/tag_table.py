# SPDX-License-Identifier: GPL-3.0-or-later
"""Every tag Ready2Rip writes: one row per value, with its key in each format.

Names follow the MusicBrainz Picard tag mapping where Picard has one:
https://picard-docs.musicbrainz.org/en/latest/appendices/tag_mapping.html

Columns: Vorbis comments (FLAC, Ogg Vorbis, Opus), ID3v2.4 (MP3, WAV, AIFF),
MP4 (AAC and ALAC ``.m4a``) and APEv2 (WavPack). A cell is a key, a tuple of
keys (the value is written to each), or ``UNSUPPORTED``.

* ID3 keys are a frame id, ``TXXX:<description>``, ``UFID:<owner>`` or ``USLT``.
* MP4 keys made with ``freeform()`` are ``----:com.apple.iTunes:`` atoms; the
  others are native atoms.
* ``INT_PAIR`` rows (a number and its total) that share a key in a format are
  stored together there: ID3 ``TRCK`` = ``3/12``, MP4 ``trkn`` = ``(3, 12)``.

Rows are in the order the tags are written, which is the order of Vorbis
comments in the file. ReplayGain / R128, cover art and the AAC ``iTunSMPB``
gapless tag are written separately (see ``writer`` and ``mp4_gapless``).

Where this differs from Picard, existing files keep reading the same:

* APEv2 uses the Vorbis names (Picard: ``Album Artist``, ``CatalogNumber`` …).
* MP4 original date / year use the Vorbis names as freeform atoms; Picard has
  no MP4 name for them.
* ID3 production and performer credits are ``TXXX`` frames, not ``TIPL`` /
  ``TMCL``; ensemble, orchestra and style have no Picard tag.
* Edition has no Picard tag; beets' ``albumdisambig`` mapping is used.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

MP4_FREEFORM_PREFIX = '----:com.apple.iTunes:'
UFID_OWNER = 'http://musicbrainz.org'

TagValues = dict[str, tuple[str, ...]]
"""Every row name → its values; ``()`` removes the tag."""


class Kind(Enum):
    TEXT = 'text'  # one string
    MULTI = 'multi'  # one or more strings, native multi-value
    INT_PAIR = 'int pair'  # a number or its total (see the module docstring)
    BOOL = 'bool'  # '1' when set; MP4 writes an integer atom


class Format(Enum):
    VORBIS = 'vorbis'
    ID3 = 'id3'
    MP4 = 'mp4'
    APE = 'ape'


class _Unsupported(Enum):
    UNSUPPORTED = 'unsupported'


UNSUPPORTED = _Unsupported.UNSUPPORTED
"""The format has no tag for this value."""

Cell = str | tuple[str, ...] | _Unsupported


@dataclass(frozen=True)
class TagRow:
    name: str
    kind: Kind
    vorbis: Cell
    id3: Cell
    mp4: Cell
    ape: Cell
    # Detailed Credits only: cleared when the preference is off.
    rich_credits: bool = False

    def keys(self, fmt: Format) -> tuple[str, ...]:
        cell = {
            Format.VORBIS: self.vorbis,
            Format.ID3: self.id3,
            Format.MP4: self.mp4,
            Format.APE: self.ape,
        }[fmt]
        if cell is UNSUPPORTED:
            return ()
        return (cell,) if isinstance(cell, str) else cell


def freeform(name: str) -> str:
    """MP4 ``com.apple.iTunes`` freeform atom key."""
    return f'{MP4_FREEFORM_PREFIX}{name}'


_TEXT, _MULTI, _PAIR, _BOOL = Kind.TEXT, Kind.MULTI, Kind.INT_PAIR, Kind.BOOL

# fmt: off
TAG_TABLE: tuple[TagRow, ...] = (
    # name, kind, Vorbis, ID3v2.4, MP4, APEv2
    TagRow('title', _TEXT, 'TITLE', 'TIT2', '\xa9nam', 'TITLE'),
    TagRow('artist', _MULTI, 'ARTIST', 'TPE1', '\xa9ART', 'ARTIST'),
    TagRow('album', _TEXT, 'ALBUM', 'TALB', '\xa9alb', 'ALBUM'),
    TagRow('album_artist', _MULTI, 'ALBUMARTIST', 'TPE2', 'aART', 'ALBUMARTIST'),
    TagRow('track_number', _PAIR, 'TRACKNUMBER', 'TRCK', 'trkn', 'TRACKNUMBER'),
    TagRow('track_total', _PAIR, 'TRACKTOTAL', 'TRCK', 'trkn', 'TRACKTOTAL'),
    TagRow('disc_number', _PAIR, 'DISCNUMBER', 'TPOS', 'disk', 'DISCNUMBER'),
    TagRow('disc_total', _PAIR, 'DISCTOTAL', 'TPOS', 'disk', 'DISCTOTAL'),
    TagRow('genre', _TEXT, 'GENRE', 'TCON', '\xa9gen', 'GENRE'),
    TagRow('label', _TEXT, 'LABEL', 'TPUB', ('\xa9pub', freeform('LABEL')), 'LABEL'),
    TagRow('catalog_number', _TEXT, 'CATALOGNUMBER', 'TXXX:CATALOGNUMBER',
           freeform('CATALOGNUMBER'), 'CATALOGNUMBER'),
    TagRow('date', _TEXT, 'DATE', 'TDRC', '\xa9day', 'DATE'),
    TagRow('barcode', _TEXT, 'BARCODE', 'TXXX:BARCODE', freeform('BARCODE'), 'BARCODE'),
    TagRow('isrc', _TEXT, 'ISRC', 'TSRC', freeform('ISRC'), 'ISRC'),
    TagRow('compilation', _BOOL, 'COMPILATION', 'TCMP', 'cpil', 'COMPILATION'),
    # Release Details (metadata.release_details.release_tag_values)
    TagRow('country', _TEXT, 'RELEASECOUNTRY', 'TXXX:MusicBrainz Album Release Country',
           freeform('MusicBrainz Album Release Country'), 'RELEASECOUNTRY'),
    TagRow('status', _TEXT, 'RELEASESTATUS', 'TXXX:MusicBrainz Album Status',
           freeform('MusicBrainz Album Status'), 'RELEASESTATUS'),
    TagRow('release_group_primary_type', _TEXT, 'RELEASETYPE', 'TXXX:MusicBrainz Album Type',
           freeform('MusicBrainz Album Type'), 'RELEASETYPE'),
    TagRow('disambiguation', _TEXT, 'MUSICBRAINZ_ALBUMCOMMENT', 'TXXX:MusicBrainz Album Comment',
           freeform('MusicBrainz Album Comment'), 'MUSICBRAINZ_ALBUMCOMMENT'),
    TagRow('musicbrainz_release_id', _TEXT, 'MUSICBRAINZ_ALBUMID', 'TXXX:MusicBrainz Album Id',
           freeform('MusicBrainz Album Id'), 'MUSICBRAINZ_ALBUMID'),
    TagRow('musicbrainz_release_group_id', _TEXT, 'MUSICBRAINZ_RELEASEGROUPID',
           'TXXX:MusicBrainz Release Group Id', freeform('MusicBrainz Release Group Id'),
           'MUSICBRAINZ_RELEASEGROUPID'),
    # Sort names, MusicBrainz IDs, original date, media (tags.mb_tags.musicbrainz_tags)
    TagRow('artist_sort', _MULTI, 'ARTISTSORT', 'TSOP', 'soar', 'ARTISTSORT'),
    TagRow('album_artist_sort', _MULTI, 'ALBUMARTISTSORT', 'TSO2', 'soaa', 'ALBUMARTISTSORT'),
    TagRow('composer_sort', _MULTI, 'COMPOSERSORT', 'TSOC', 'soco', 'COMPOSERSORT'),
    TagRow('recording_id', _TEXT, 'MUSICBRAINZ_TRACKID', f'UFID:{UFID_OWNER}',
           freeform('MusicBrainz Track Id'), 'MUSICBRAINZ_TRACKID'),
    TagRow('release_track_id', _TEXT, 'MUSICBRAINZ_RELEASETRACKID',
           'TXXX:MusicBrainz Release Track Id', freeform('MusicBrainz Release Track Id'),
           'MUSICBRAINZ_RELEASETRACKID'),
    TagRow('artist_ids', _MULTI, 'MUSICBRAINZ_ARTISTID', 'TXXX:MusicBrainz Artist Id',
           freeform('MusicBrainz Artist Id'), 'MUSICBRAINZ_ARTISTID'),
    TagRow('album_artist_ids', _MULTI, 'MUSICBRAINZ_ALBUMARTISTID',
           'TXXX:MusicBrainz Album Artist Id', freeform('MusicBrainz Album Artist Id'),
           'MUSICBRAINZ_ALBUMARTISTID'),
    TagRow('disc_id', _TEXT, 'MUSICBRAINZ_DISCID', 'TXXX:MusicBrainz Disc Id',
           freeform('MusicBrainz Disc Id'), 'MUSICBRAINZ_DISCID'),
    # ID3v2.4 keeps the original year inside TDOR.
    TagRow('original_year', _TEXT, 'ORIGINALYEAR', UNSUPPORTED, freeform('ORIGINALYEAR'),
           'ORIGINALYEAR'),
    TagRow('original_date', _TEXT, 'ORIGINALDATE', 'TDOR', freeform('ORIGINALDATE'),
           'ORIGINALDATE'),
    TagRow('media', _TEXT, 'MEDIA', 'TMED', freeform('MEDIA'), 'MEDIA'),
    # Credits
    TagRow('composer', _MULTI, 'COMPOSER', 'TCOM', '\xa9wrt', 'COMPOSER'),
    TagRow('lyricist', _MULTI, 'LYRICIST', 'TEXT', freeform('LYRICIST'), 'LYRICIST',
           rich_credits=True),
    TagRow('conductor', _MULTI, 'CONDUCTOR', 'TPE3', freeform('CONDUCTOR'), 'CONDUCTOR',
           rich_credits=True),
    TagRow('producer', _MULTI, 'PRODUCER', 'TXXX:PRODUCER', freeform('PRODUCER'), 'PRODUCER',
           rich_credits=True),
    TagRow('engineer', _MULTI, 'ENGINEER', 'TXXX:ENGINEER', freeform('ENGINEER'), 'ENGINEER',
           rich_credits=True),
    TagRow('mixer', _MULTI, 'MIXER', 'TXXX:MIXER', freeform('MIXER'), 'MIXER',
           rich_credits=True),
    TagRow('performer', _MULTI, 'PERFORMER', 'TXXX:PERFORMER', freeform('PERFORMER'),
           'PERFORMER', rich_credits=True),
    TagRow('ensemble', _MULTI, 'ENSEMBLE', 'TXXX:ENSEMBLE', freeform('ENSEMBLE'), 'ENSEMBLE',
           rich_credits=True),
    TagRow('orchestra', _MULTI, 'ORCHESTRA', 'TXXX:ORCHESTRA', freeform('ORCHESTRA'),
           'ORCHESTRA', rich_credits=True),
    # Style is a genre (Release Details), written whatever Detailed Credits says.
    TagRow('style', _MULTI, 'STYLE', 'TXXX:STYLE', freeform('STYLE'), 'STYLE'),
    # TIT1 is where iTunes reads the work from ID3.
    TagRow('work', _TEXT, 'WORK', ('TIT1', 'TXXX:WORK'), '\xa9wrk', 'WORK', rich_credits=True),
    TagRow('movement', _TEXT, 'MOVEMENTNAME', 'MVNM', '\xa9mvn', 'MOVEMENTNAME',
           rich_credits=True),
    TagRow('movement_number', _PAIR, 'MOVEMENT', 'MVIN', '\xa9mvi', 'MOVEMENT',
           rich_credits=True),
    TagRow('movement_total', _PAIR, 'MOVEMENTTOTAL', 'MVIN', '\xa9mvc', 'MOVEMENTTOTAL',
           rich_credits=True),
    TagRow('show_movement', _BOOL, 'SHOWMOVEMENT', 'TXXX:SHOWMOVEMENT', 'shwm', 'SHOWMOVEMENT',
           rich_credits=True),
    # Encoding
    TagRow('encoder', _TEXT, 'ENCODER', 'TSSE', '\xa9too', 'ENCODER'),
    TagRow('encoded_by', _TEXT, 'ENCODED-BY', 'TENC', '\xa9enc', 'ENCODED-BY'),
    # Lyrics: plain text (the synced lyrics without their timestamps when there
    # are no plain ones). Only Vorbis and APEv2 have a synced-lyrics tag.
    TagRow('lyrics', _TEXT, ('LYRICS', 'UNSYNCEDLYRICS'), 'USLT', '\xa9lyr',
           ('LYRICS', 'UNSYNCEDLYRICS')),
    TagRow('synced_lyrics', _TEXT, 'SYNCEDLYRICS', UNSUPPORTED, UNSUPPORTED, 'SYNCEDLYRICS'),
)
# fmt: on
