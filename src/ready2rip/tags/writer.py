# SPDX-License-Identifier: GPL-3.0-or-later
"""Write tags, ReplayGain, and embedded pictures via mutagen.

Which tag each value goes to in every format is in ``tags.tag_table``.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from pathlib import Path

from ready2rip.config import APPLICATION_NAME, APPLICATION_VERSION
from ready2rip.metadata.lyrics import embed_lyrics_text, synced_lyrics_text
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.metadata.release_details import release_tag_values
from ready2rip.paths import track_isrc, track_meta_for
from ready2rip.tags.artists import (
    ARTIST_STYLE_FEAT,
    DEFAULT_ARTIST_STYLE,
    artist_style_for_container,
    format_artists,
    normalize_artist_style,
    normalize_artists,
    split_artists,
)
from ready2rip.tags.mb_tags import musicbrainz_tags
from ready2rip.tags.mp4_gapless import write_aac_itunsmpb
from ready2rip.tags.tag_table import (
    MP4_FREEFORM_PREFIX,
    TAG_TABLE,
    Format,
    Kind,
    TagRow,
    TagValues,
)
from ready2rip.util import normalize_release_date

log = logging.getLogger(__name__)


def ripper_tag_value() -> str:
    """Encoded-by string for the optional Ripper tag: ``Ready2Rip <version>``."""
    return f'{APPLICATION_NAME} {APPLICATION_VERSION}'


@dataclass
class ReplayGainValues:
    track_gain_db: float
    track_peak: float
    album_gain_db: float | None = None
    album_peak: float | None = None


# Opus R128_* uses −23 LUFS; RG2 values are relative to −18 LUFS.
_RG2_TO_R128_OFFSET_DB = 5.0

_LEGACY_RG_KEYS = (
    'REPLAYGAIN_TRACK_GAIN',
    'REPLAYGAIN_TRACK_PEAK',
    'REPLAYGAIN_TRACK_RANGE',
    'REPLAYGAIN_ALBUM_GAIN',
    'REPLAYGAIN_ALBUM_PEAK',
    'REPLAYGAIN_ALBUM_RANGE',
    'REPLAYGAIN_REFERENCE_LOUDNESS',
    'R128_TRACK_GAIN',
    'R128_ALBUM_GAIN',
)


def rg2_db_to_r128_q78(gain_db: float) -> int:
    """Convert RG2 gain (dB @ −18 LUFS) to Opus ``R128_*`` Q7.8 integer (@ −23)."""
    r128_db = float(gain_db) - _RG2_TO_R128_OFFSET_DB
    raw = round(r128_db * 256.0)
    return max(-32768, min(32767, raw))


def _scrub_vorbis_rg_keys(audio) -> None:
    """Drop known ReplayGain / R128 comment keys (any case) before rewrite."""
    keys = list(audio.keys())
    wanted = {k.lower() for k in _LEGACY_RG_KEYS}
    for key in keys:
        if key.lower() in wanted:
            del audio[key]


def _scrub_id3_rg_txxx(tags) -> None:
    """Remove TXXX frames whose description is a known RG / R128 key."""
    wanted = {k.lower() for k in _LEGACY_RG_KEYS}
    for frame in list(tags.getall('TXXX')):
        desc = (getattr(frame, 'desc', None) or '').strip().lower()
        if desc in wanted:
            tags.delall(f'TXXX:{frame.desc}')


def _scrub_mp4_rg_keys(audio) -> None:
    """Remove iTunes freeform ReplayGain / R128 atoms."""
    prefix = '----:com.apple.iTunes:'
    for key in _LEGACY_RG_KEYS:
        atom = f'{prefix}{key}'
        if atom in audio:
            del audio[atom]
        # Case variants.
        for existing in list(audio.keys()):
            if not isinstance(existing, str):
                continue
            if existing.lower() == atom.lower():
                del audio[existing]


class TagWriter:
    """Write the trimmed tag set, ReplayGain, and embedded pictures."""

    def write_album_tags(
        self,
        path: Path,
        album: AlbumMetadata,
        track_number: int,
        *,
        total_tracks: int | None = None,
        artist_style: str | None = DEFAULT_ARTIST_STYLE,
        m4a_feat_artists: bool = False,
        image: bool = False,
        encoder: str | None = None,
        encoded_by: str | None = None,
        embed_lyrics: bool = True,
        rich_credits: bool = True,
    ) -> None:
        """Tag an encoded file.

        When *image* is True, write album-level identity only (no track/ISRC).
        *encoder* is the codec/tool string (ENCODER / TSSE / ©too).
        *encoded_by* is optional ``Ready2Rip <version>`` (ENCODED-BY / TENC / ©enc).
        When *rich_credits* is False, Work/movement/production/performer/
        ensemble tags are cleared rather than written. STYLE and the Release
        Details tags (country, status, type, edition, MusicBrainz IDs) are
        always written when set, and so are the sort names, MusicBrainz IDs,
        original date and media. Every tag and its key per format is in
        ``tags.tag_table``.
        *m4a_feat_artists* is ignored (Multiple artists applies to all formats).
        """
        del m4a_feat_artists
        suffix = path.suffix.lower()
        values = tag_values(
            album,
            track_number,
            total_tracks=total_tracks,
            artist_style=artist_style_for_container(artist_style, suffix=suffix),
            image=image,
            encoder=encoder,
            encoded_by=encoded_by,
            embed_lyrics=embed_lyrics,
            rich_credits=rich_credits,
        )
        if suffix == '.flac':
            self._tag_flac(path, values)
        elif suffix == '.wv':
            self._tag_wavpack(path, values)
        elif suffix == '.mp3':
            self._tag_mp3(path, values)
        elif suffix in {'.m4a', '.mp4', '.aac'}:
            self._tag_mp4(path, values)
        elif suffix in {'.opus', '.ogg'}:
            self._tag_ogg(path, values)
        elif suffix == '.wav':
            self._tag_wav(path, values)
        elif suffix in {'.aiff', '.aif'}:
            self._tag_aiff(path, values)
        else:
            log.warning('No tagger for %s', path)

    def write_replaygain(self, path: Path, values: ReplayGainValues) -> None:
        suffix = path.suffix.lower()
        if suffix == '.flac':
            from mutagen.flac import FLAC

            audio = FLAC(path)
            _scrub_vorbis_rg_keys(audio)
            audio['REPLAYGAIN_TRACK_GAIN'] = [f'{values.track_gain_db:.2f} dB']
            audio['REPLAYGAIN_TRACK_PEAK'] = [f'{values.track_peak:.6f}']
            if values.album_gain_db is not None:
                audio['REPLAYGAIN_ALBUM_GAIN'] = [f'{values.album_gain_db:.2f} dB']
            if values.album_peak is not None:
                audio['REPLAYGAIN_ALBUM_PEAK'] = [f'{values.album_peak:.6f}']
            audio.save()
        elif suffix == '.wv':
            from mutagen.wavpack import WavPack

            audio = WavPack(path)
            _scrub_vorbis_rg_keys(audio)
            audio['REPLAYGAIN_TRACK_GAIN'] = [f'{values.track_gain_db:.2f} dB']
            audio['REPLAYGAIN_TRACK_PEAK'] = [f'{values.track_peak:.6f}']
            if values.album_gain_db is not None:
                audio['REPLAYGAIN_ALBUM_GAIN'] = [f'{values.album_gain_db:.2f} dB']
            if values.album_peak is not None:
                audio['REPLAYGAIN_ALBUM_PEAK'] = [f'{values.album_peak:.6f}']
            audio.save()
        elif suffix == '.mp3':
            from mutagen.id3 import ID3, TXXX
            from mutagen.mp3 import MP3

            audio = MP3(path, ID3=ID3)
            if audio.tags is None:
                audio.add_tags()
            assert audio.tags is not None
            _scrub_id3_rg_txxx(audio.tags)
            audio.tags.add(
                TXXX(
                    encoding=3,
                    desc='REPLAYGAIN_TRACK_GAIN',
                    text=[f'{values.track_gain_db:.2f} dB'],
                )
            )
            audio.tags.add(
                TXXX(
                    encoding=3,
                    desc='REPLAYGAIN_TRACK_PEAK',
                    text=[f'{values.track_peak:.6f}'],
                )
            )
            if values.album_gain_db is not None:
                audio.tags.add(
                    TXXX(
                        encoding=3,
                        desc='REPLAYGAIN_ALBUM_GAIN',
                        text=[f'{values.album_gain_db:.2f} dB'],
                    )
                )
            if values.album_peak is not None:
                audio.tags.add(
                    TXXX(
                        encoding=3,
                        desc='REPLAYGAIN_ALBUM_PEAK',
                        text=[f'{values.album_peak:.6f}'],
                    )
                )
            audio.save(v2_version=4)
        elif suffix in {'.m4a', '.mp4', '.aac'}:
            from mutagen.mp4 import MP4

            audio = MP4(path)
            _scrub_mp4_rg_keys(audio)
            audio['----:com.apple.iTunes:REPLAYGAIN_TRACK_GAIN'] = [
                f'{values.track_gain_db:.2f} dB'.encode()
            ]
            audio['----:com.apple.iTunes:REPLAYGAIN_TRACK_PEAK'] = [
                f'{values.track_peak:.6f}'.encode()
            ]
            if values.album_gain_db is not None:
                audio['----:com.apple.iTunes:REPLAYGAIN_ALBUM_GAIN'] = [
                    f'{values.album_gain_db:.2f} dB'.encode()
                ]
            if values.album_peak is not None:
                audio['----:com.apple.iTunes:REPLAYGAIN_ALBUM_PEAK'] = [
                    f'{values.album_peak:.6f}'.encode()
                ]
            audio.save()
        elif suffix == '.opus':
            # RFC 7845: R128_* @ −23 LUFS (Q7.8); do not keep REPLAYGAIN_*.
            from mutagen.oggopus import OggOpus

            audio = OggOpus(path)
            _scrub_vorbis_rg_keys(audio)
            audio['R128_TRACK_GAIN'] = [str(rg2_db_to_r128_q78(values.track_gain_db))]
            if values.album_gain_db is not None:
                audio['R128_ALBUM_GAIN'] = [str(rg2_db_to_r128_q78(values.album_gain_db))]
            audio.save()
        elif suffix in {'.ogg'}:
            from mutagen.oggvorbis import OggVorbis

            audio = OggVorbis(path)
            _scrub_vorbis_rg_keys(audio)
            audio['REPLAYGAIN_TRACK_GAIN'] = [f'{values.track_gain_db:.2f} dB']
            audio['REPLAYGAIN_TRACK_PEAK'] = [f'{values.track_peak:.6f}']
            if values.album_gain_db is not None:
                audio['REPLAYGAIN_ALBUM_GAIN'] = [f'{values.album_gain_db:.2f} dB']
            if values.album_peak is not None:
                audio['REPLAYGAIN_ALBUM_PEAK'] = [f'{values.album_peak:.6f}']
            audio.save()
        elif suffix in {'.wav', '.aiff', '.aif'}:
            self._write_id3_replaygain(path, values, container=suffix)
        else:
            log.debug('No ReplayGain writer for %s', path)

    def embed_artwork(
        self,
        path: Path,
        image_bytes: bytes,
        mime: str = 'image/jpeg',
    ) -> None:
        if not image_bytes:
            return
        # Defense in depth: tags always get baseline JPEG Q90, never PNG /
        # progressive / raw folder-cover bytes that slipped past prep.
        image_bytes, mime = _ensure_jpeg_embed_bytes(image_bytes, mime)
        if not image_bytes:
            return
        suffix = path.suffix.lower()
        if suffix == '.flac':
            from mutagen.flac import FLAC, Picture

            audio = FLAC(path)
            audio.clear_pictures()
            pic = Picture()
            pic.type = 3  # front cover
            pic.mime = mime
            pic.desc = 'Cover'
            pic.data = image_bytes
            width, height = _image_size(image_bytes)
            if width and height:
                pic.width = width
                pic.height = height
            audio.add_picture(pic)
            audio.save()
        elif suffix == '.wv':
            from mutagen.apev2 import APEBinaryValue
            from mutagen.wavpack import WavPack

            audio = WavPack(path)
            # APEv2 cover: ``filename\\0`` + image bytes.
            payload = b'cover.jpg\x00' + image_bytes
            audio['Cover Art (front)'] = APEBinaryValue(payload)
            audio.save()
        elif suffix == '.mp3':
            from mutagen.id3 import APIC, ID3
            from mutagen.mp3 import MP3

            audio = MP3(path, ID3=ID3)
            if audio.tags is None:
                audio.add_tags()
            assert audio.tags is not None
            audio.tags.delall('APIC')
            audio.tags.add(
                APIC(
                    encoding=3,
                    mime=mime,
                    type=3,
                    desc='Cover',
                    data=image_bytes,
                )
            )
            audio.save()
        elif suffix in {'.m4a', '.mp4', '.aac'}:
            from mutagen.mp4 import MP4, MP4Cover

            audio = MP4(path)
            audio['covr'] = [MP4Cover(image_bytes, imageformat=MP4Cover.FORMAT_JPEG)]
            audio.save()
        elif suffix in {'.aiff', '.aif', '.wav'}:
            self._embed_id3_artwork(path, image_bytes, mime, container=suffix)
        elif suffix in {'.opus', '.ogg'}:
            import base64

            from mutagen.flac import Picture
            from mutagen.oggopus import OggOpus

            try:
                audio = OggOpus(path)
            except Exception:
                from mutagen.oggvorbis import OggVorbis

                audio = OggVorbis(path)
            pic = Picture()
            pic.type = 3
            pic.mime = mime
            pic.desc = 'Cover'
            pic.data = image_bytes
            width, height = _image_size(image_bytes)
            if width and height:
                pic.width = width
                pic.height = height
            audio['metadata_block_picture'] = [base64.b64encode(pic.write()).decode('ascii')]
            audio.save()
        else:
            log.debug('Artwork not embedded for %s', path)

    @staticmethod
    def _open_id3_container(path: Path, *, container: str):
        """Open WAVE or AIFF with an ID3 tag bag."""
        from mutagen.id3 import ID3

        if container == '.wav':
            from mutagen.wave import WAVE

            audio = WAVE(path)
        else:
            from mutagen.aiff import AIFF

            audio = AIFF(path)
        if audio.tags is None:
            audio.add_tags()
        if audio.tags is None or not isinstance(audio.tags, ID3):
            raise RuntimeError(f'No ID3 tags on {path}')
        return audio

    def _write_id3_replaygain(
        self,
        path: Path,
        values: ReplayGainValues,
        *,
        container: str,
    ) -> None:
        from mutagen.id3 import TXXX

        audio = self._open_id3_container(path, container=container)
        tags = audio.tags
        assert tags is not None
        _scrub_id3_rg_txxx(tags)
        for desc, text in (
            ('REPLAYGAIN_TRACK_GAIN', f'{values.track_gain_db:.2f} dB'),
            ('REPLAYGAIN_TRACK_PEAK', f'{values.track_peak:.6f}'),
        ):
            tags.add(TXXX(encoding=3, desc=desc, text=[text]))
        if values.album_gain_db is not None:
            tags.add(
                TXXX(
                    encoding=3,
                    desc='REPLAYGAIN_ALBUM_GAIN',
                    text=[f'{values.album_gain_db:.2f} dB'],
                )
            )
        if values.album_peak is not None:
            tags.add(
                TXXX(
                    encoding=3,
                    desc='REPLAYGAIN_ALBUM_PEAK',
                    text=[f'{values.album_peak:.6f}'],
                )
            )
        audio.save()

    def _embed_id3_artwork(
        self,
        path: Path,
        image_bytes: bytes,
        mime: str,
        *,
        container: str,
    ) -> None:
        from mutagen.id3 import APIC

        audio = self._open_id3_container(path, container=container)
        tags = audio.tags
        assert tags is not None
        tags.delall('APIC')
        tags.add(
            APIC(
                encoding=3,
                mime=mime or 'image/jpeg',
                type=3,
                desc='Cover',
                data=image_bytes,
            )
        )
        audio.save()

    def _tag_aiff(self, path: Path, values: TagValues) -> None:
        """AIFF ID3 tags — same fields as WAV."""
        self._tag_id3_pcm_container(path, values, container='.aiff')

    def _tag_flac(self, path: Path, values: TagValues) -> None:
        from mutagen.flac import FLAC

        audio = FLAC(path)
        _write_vorbis(audio, values)
        audio.save()

    def _tag_wavpack(self, path: Path, values: TagValues) -> None:
        from mutagen.wavpack import WavPack

        audio = WavPack(path)
        _write_vorbis(audio, values, Format.APE)
        audio.save()

    def _tag_ogg(self, path: Path, values: TagValues) -> None:
        from mutagen.oggopus import OggOpus

        try:
            audio = OggOpus(path)
        except Exception:
            from mutagen.oggvorbis import OggVorbis

            audio = OggVorbis(path)
        _write_vorbis(audio, values)
        audio.save()

    def _tag_mp4(self, path: Path, values: TagValues) -> None:
        from mutagen.mp4 import MP4

        audio = MP4(path)
        _write_mp4(audio, values)
        audio.save()
        # iTunes-style gapless tag for AAC, derived from the file's own edit list.
        write_aac_itunsmpb(path)

    def _tag_mp3(self, path: Path, values: TagValues) -> None:
        from mutagen.id3 import ID3
        from mutagen.mp3 import MP3

        audio = MP3(path, ID3=ID3)
        if audio.tags is None:
            audio.add_tags()
        assert audio.tags is not None
        _write_id3(audio.tags, values)
        # ID3v2.4 keeps multi-artist TPE1/TPE2 as separate values.
        audio.save(v2_version=4)

    def _tag_wav(self, path: Path, values: TagValues) -> None:
        self._tag_id3_pcm_container(path, values, container='.wav')

    def _tag_id3_pcm_container(self, path: Path, values: TagValues, *, container: str) -> None:
        """Shared ID3 tagging for WAV and AIFF."""
        audio = self._open_id3_container(path, container=container)
        assert audio.tags is not None
        _write_id3(audio.tags, values)
        audio.save(v2_version=4)


def tag_values(
    album: AlbumMetadata,
    track_number: int,
    *,
    total_tracks: int | None = None,
    artist_style: str | None = DEFAULT_ARTIST_STYLE,
    image: bool = False,
    encoder: str | None = None,
    encoded_by: str | None = None,
    embed_lyrics: bool = True,
    rich_credits: bool = True,
) -> TagValues:
    """The value of every ``TAG_TABLE`` row for one file (see ``write_album_tags``)."""
    style = normalize_artist_style(artist_style)
    album_title = album.title or 'Unknown Album'
    raw_album_artist = normalize_artists(album.artist or 'Unknown Artist')
    album_artists = _people_tag_values(_artist_names_for_tags(raw_album_artist, style=style))
    track = None
    if image:
        title = album_title
        artists = album_artists
        track_number = 0
        total = None
    else:
        track = track_meta_for(album, track_number)
        title = track.title if track and track.title else f'Track {track_number:02d}'
        # UI / paths keep "A; B; C"; tags use native multi-value, or a single
        # "A feat. B & C" artist string when style is feat.
        raw_artist = normalize_artists(
            (track.artist if track and track.artist else None) or album.artist or 'Unknown Artist'
        )
        artists = _people_tag_values(_artist_names_for_tags(raw_artist, style=style))
        total = (
            total_tracks
            if total_tracks is not None
            else (len(album.tracks) if album.tracks else None)
        )
    lyrics = embed_lyrics_text(track) if embed_lyrics else ''
    synced = synced_lyrics_text(track) if embed_lyrics else ''
    disc, disc_total = _disc_numbers(album)
    values: TagValues = {
        'title': (title,),
        'artist': tuple(artists),
        'album': (album_title,),
        'album_artist': tuple(album_artists),
        'track_number': _number(track_number),
        # An unknown track count removes an earlier total, as in every format.
        'track_total': _number(total or 0) if track_number > 0 else (),
        'disc_number': (str(disc),),
        'disc_total': (str(disc_total),),
        'genre': _one(album.genre),
        'label': _one(album.label),
        'catalog_number': _one(_album_catalog(album)),
        'date': _one(_album_date(album)),
        'barcode': _one(_album_barcode(album)),
        'isrc': _one(track_isrc(album, track_number)) if track_number > 0 else (),
        'compilation': _flag(_is_compilation(album)),
        **{name: _one(value) for name, value in release_tag_values(album).items()},
        **asdict(musicbrainz_tags(album, track_number, style=style)),
        **_credit_values(track, album),
        'encoder': _one((encoder or '').strip()),
        'encoded_by': _one((encoded_by or '').strip()),
        'lyrics': _one(lyrics),
        'synced_lyrics': _one(synced),
    }
    if not rich_credits:
        values.update({row.name: () for row in TAG_TABLE if row.rich_credits})
    return values


def _credit_values(track: TrackMetadata | None, album: AlbumMetadata) -> TagValues:
    """Composer, style and the Detailed Credits rows (``tag_values`` gates them)."""
    from ready2rip.metadata.mb_credits import merge_album_track_credits

    def text(attr: str) -> str:
        return (getattr(track, attr) or '').strip() if track is not None else ''

    work = text('work')
    movement = text('movement')
    values: TagValues = {
        'composer': _people(text('composer')),
        'lyricist': _people(text('lyricist')),
        'conductor': _people(text('conductor')),
        'performer': _people(text('performer')),
        'style': tuple(split_artists(album.style)),
        'work': _one(work),
        'movement': _one(movement),
        'movement_number': _number(int(track.movementnumber or 0) if track else 0),
        'movement_total': _number(int(track.movementtotal or 0) if track else 0),
        'show_movement': _flag(bool(track and track.showmovement and work and movement)),
    }
    # Album-level production / group credits fill the track's gaps.
    for attr in ('producer', 'engineer', 'mixer', 'ensemble', 'orchestra'):
        values[attr] = _people(merge_album_track_credits(text(attr), getattr(album, attr) or ''))
    return values


def _one(value: str | None) -> tuple[str, ...]:
    return (value,) if value else ()


def _number(value: int) -> tuple[str, ...]:
    return (str(value),) if value > 0 else ()


def _flag(on: bool) -> tuple[str, ...]:
    return ('1',) if on else ()


def _people(value: str) -> tuple[str, ...]:
    """One name per value; nothing for a blank credit."""
    return tuple(_people_tag_values(value)) if value.strip() else ()


# —— Writers: one loop over TAG_TABLE per format ——


# The rows written to one key of a format, each with its values.
_KeyRows = list[tuple[TagRow, tuple[str, ...]]]


def _write_vorbis(audio, values: TagValues, fmt: Format = Format.VORBIS) -> None:
    """Vorbis comments (FLAC, Ogg), or WavPack's APEv2 with ``Format.APE``."""
    for row in TAG_TABLE:
        found = values[row.name]
        for key in row.keys(fmt):
            if found:
                audio[key] = list(found)
            else:
                audio.pop(key, None)


# No longer written, still removed: TCMP's old TXXX stand-in, and the TXXX
# stand-ins for MVNM / MVIN on mutagen versions without those frames.
_ID3_LEGACY_FRAMES = ('TXXX:COMPILATION', 'TXXX:MOVEMENTNAME', 'TXXX:MOVEMENT')


def _write_id3(tags, values: TagValues) -> None:
    """The ID3v2.4 tag set shared by MP3, WAV and AIFF."""
    for key in _ID3_LEGACY_FRAMES:
        tags.delall(key)
    for key, rows in _values_by_key(values, Format.ID3).items():
        tags.delall(key)
        text = _id3_pair_text(rows) if len(rows) == 2 else rows[0][1]
        if text:
            tags.add(_id3_frame(key, text))


def _id3_pair_text(rows: _KeyRows) -> tuple[str, ...]:
    """``number/total`` in one frame (TRCK, TPOS, MVIN); ``0/total`` without a number."""
    number, total = (found[0] if found else '' for _row, found in rows)
    if total:
        return (f'{number or 0}/{total}',)
    return (number,) if number else ()


def _id3_frame(key: str, text: tuple[str, ...]):
    from mutagen import id3

    frame_id, _, arg = key.partition(':')
    if frame_id == 'TXXX':
        return id3.TXXX(encoding=3, desc=arg, text=list(text))
    if frame_id == 'UFID':
        return id3.UFID(owner=arg, data=text[0].encode('ascii'))
    if frame_id == 'USLT':
        return id3.USLT(encoding=3, lang='eng', desc='', text=text[0])
    return getattr(id3, frame_id)(encoding=3, text=list(text))


def _write_mp4(audio, values: TagValues) -> None:
    """MP4 / M4A (AAC, ALAC): native atoms and ``com.apple.iTunes`` freeform atoms."""
    for key, rows in _values_by_key(values, Format.MP4).items():
        value = _mp4_value(key, rows)
        if value:
            audio[key] = value
        elif key in audio:
            del audio[key]


def _mp4_value(key: str, rows: _KeyRows) -> list:
    from mutagen.mp4 import MP4FreeForm

    if len(rows) == 2:  # trkn / disk: (number, total)
        number, total = (int(found[0]) if found else 0 for _row, found in rows)
        return [(number, total)] if number or total else []
    ((row, found),) = rows
    if not found:
        return []
    if row.kind is Kind.INT_PAIR:
        return [int(found[0])]
    if row.kind is Kind.BOOL:
        return [1]
    if key.startswith(MP4_FREEFORM_PREFIX):
        return [MP4FreeForm(value.encode('utf-8')) for value in found]
    return list(found)


def _values_by_key(values: TagValues, fmt: Format) -> dict[str, _KeyRows]:
    """Each key of *fmt* in table order, with the rows written to it and their values."""
    by_key: dict[str, _KeyRows] = {}
    for row in TAG_TABLE:
        for key in row.keys(fmt):
            by_key.setdefault(key, []).append((row, values[row.name]))
    return by_key


def _people_tag_values(names: list[str] | str | None) -> list[str]:
    """Flatten to one artist name per list entry (never ``A; B`` in one string)."""
    if names is None:
        return ['Unknown Artist']
    if isinstance(names, str):
        return split_artists(names) or ['Unknown Artist']
    out: list[str] = []
    for name in names:
        parts = split_artists(name)
        if parts:
            out.extend(parts)
        else:
            text = str(name).strip()
            if text:
                out.append(text)
    return out or ['Unknown Artist']


def _artist_names_for_tags(value: str, *, style: str) -> list[str]:
    """Artist names for tags.

    Semicolon / slash → native multi-value. feat. → one value
    ``Primary feat. Guest & Other`` (title stays clean).
    """
    if normalize_artist_style(style) == ARTIST_STYLE_FEAT:
        formatted = format_artists(value, ARTIST_STYLE_FEAT)
        return [formatted] if formatted else ['Unknown Artist']
    names = split_artists(value)
    return names or ['Unknown Artist']


def _is_compilation(album_meta: AlbumMetadata | None) -> bool:
    """Various Artists, the user's choice, or detected (see compilation_effective)."""
    from ready2rip.metadata.release_details import compilation_effective

    return compilation_effective(album_meta)[0]


def _album_catalog(album: AlbumMetadata) -> str:
    return (album.catalog_number or '').strip()


def _image_size(image_bytes: bytes) -> tuple[int, int]:
    try:
        from io import BytesIO

        from PIL import Image

        with Image.open(BytesIO(image_bytes)) as img:
            return int(img.width), int(img.height)
    except Exception:
        return 0, 0


def _ensure_jpeg_embed_bytes(image_bytes: bytes, mime: str) -> tuple[bytes, str]:
    """Ensure tag artwork is JPEG; convert PNG/etc. to baseline JPEG Q90.

    Prep already emits JPEG Q90 — trust those bytes. Only re-encode when the
    payload is clearly not JPEG so folder-cover PNG never lands in tags.
    """
    mime_l = (mime or '').strip().lower()
    if mime_l in {'image/jpeg', 'image/jpg'} and image_bytes[:3] == b'\xff\xd8\xff':
        return image_bytes, 'image/jpeg'

    from ready2rip.artwork.fetch import ArtworkFetcher, ArtworkImage

    width, height = _image_size(image_bytes)
    src = ArtworkImage(
        data=image_bytes,
        mime=mime or 'application/octet-stream',
        width=width or 1,
        height=height or 1,
        source='embed',
    )
    try:
        # max_edge=0 → keep pixel size; encode baseline JPEG Q90.
        out = ArtworkFetcher().resize(src, 0)
    except ValueError:
        log.warning('Skipping artwork embed: could not encode JPEG', exc_info=True)
        return b'', 'image/jpeg'
    return out.data, 'image/jpeg'


def _disc_numbers(album: AlbumMetadata) -> tuple[int, int]:
    """(disc, total) for tagging; at least 1/1 so players get consistent multi-disc fields."""
    return max(1, int(album.medium_position or 0)), max(1, int(album.medium_count or 0))


def _album_date(album: AlbumMetadata) -> str:
    return normalize_release_date((album.date or '').strip())


def _album_barcode(album: AlbumMetadata) -> str:
    digits = ''.join(ch for ch in (album.barcode or '') if ch.isdigit())
    return digits if len(digits) >= 12 else ''
