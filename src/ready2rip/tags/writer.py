# SPDX-License-Identifier: GPL-3.0-or-later
"""Write tags, ReplayGain, and embedded pictures via mutagen."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from ready2rip.config import APPLICATION_NAME, APPLICATION_VERSION
from ready2rip.metadata.lyrics import embed_lyrics_text
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.paths import track_meta_for
from ready2rip.tags.artists import (
    ARTIST_STYLE_FEAT,
    DEFAULT_ARTIST_STYLE,
    artist_style_for_container,
    format_artists,
    normalize_artist_style,
    normalize_artists,
    split_artists,
)
from ready2rip.tags.mp4_gapless import write_aac_itunsmpb
from ready2rip.util import normalize_release_date

log = logging.getLogger(__name__)


def ripper_tag_value() -> str:
    """Encoded-by string for the optional Ripper tag: ``Ready2Rip <version>``."""
    return f'{APPLICATION_NAME} {APPLICATION_VERSION}'


def _apply_id3_encoder_tags(
    tags,
    *,
    encoder: str | None,
    encoded_by: str | None,
) -> None:
    """Write TSSE (Encoder) + TENC (Encoded by); leave COMM alone."""
    from mutagen.id3 import TENC, TSSE

    tags.delall('TSSE')
    tags.delall('TENC')
    if encoder:
        tags.add(TSSE(encoding=3, text=encoder))
    if encoded_by:
        tags.add(TENC(encoding=3, text=encoded_by))


def _apply_vorbis_release(audio, album_meta: AlbumMetadata | None) -> None:
    """Release Details tags (Picard names): country, status, type, edition, MBIDs."""
    from ready2rip.metadata.release_details import RELEASE_TAGS, release_tag_values

    values = release_tag_values(album_meta)
    for attr, tag in RELEASE_TAGS.items():
        if values[attr]:
            audio[tag.vorbis] = [values[attr]]
        else:
            audio.pop(tag.vorbis, None)


def _apply_mp4_release(audio, album_meta: AlbumMetadata | None) -> None:
    from mutagen.mp4 import MP4FreeForm

    from ready2rip.metadata.release_details import RELEASE_TAGS, release_tag_values

    values = release_tag_values(album_meta)
    for attr, tag in RELEASE_TAGS.items():
        key = f'----:com.apple.iTunes:{tag.mp4}'
        if values[attr]:
            audio[key] = [MP4FreeForm(values[attr].encode('utf-8'))]
        elif key in audio:
            del audio[key]


def _apply_id3_release(tags, album_meta: AlbumMetadata | None) -> None:
    from mutagen.id3 import TXXX

    from ready2rip.metadata.release_details import RELEASE_TAGS, release_tag_values

    values = release_tag_values(album_meta)
    for attr, tag in RELEASE_TAGS.items():
        tags.delall(f'TXXX:{tag.id3_txxx}')
        if values[attr]:
            tags.add(TXXX(encoding=3, desc=tag.id3_txxx, text=[values[attr]]))


def _apply_id3_compilation(tags, album_meta: AlbumMetadata | None) -> None:
    """Write TCMP (or TXXX:COMPILATION) for Various Artists; clear otherwise."""
    from mutagen.id3 import TXXX

    tags.delall('TCMP')
    tags.delall('TXXX:COMPILATION')
    if not _is_compilation(album_meta):
        return
    try:
        from mutagen.id3 import TCMP

        tags.add(TCMP(encoding=3, text='1'))
    except ImportError:
        tags.add(TXXX(encoding=3, desc='COMPILATION', text=['1']))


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
        always written when set.
        *m4a_feat_artists* is ignored (Multiple artists applies to all formats).
        """
        del m4a_feat_artists
        suffix = path.suffix.lower()
        style = artist_style_for_container(artist_style, suffix=suffix)
        album_title = album.title or 'Unknown Album'
        raw_album_artist = normalize_artists(album.artist or 'Unknown Artist')
        album_artists = _people_tag_values(_artist_names_for_tags(raw_album_artist, style=style))

        lyrics = ''
        synced_lyrics = ''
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
                (track.artist if track and track.artist else None)
                or album.artist
                or 'Unknown Artist'
            )
            artists = _people_tag_values(_artist_names_for_tags(raw_artist, style=style))
            total = (
                total_tracks
                if total_tracks is not None
                else (len(album.tracks) if album.tracks else None)
            )
            if embed_lyrics:
                lyrics = embed_lyrics_text(track)
                synced_lyrics = (track.lyrics_synced or '').strip() if track is not None else ''
        credits = _track_credit_kwargs(
            None if image else track,
            album=album,
            rich_credits=rich_credits,
        )
        kw = dict(
            title=title,
            artists=artists,
            album=album_title,
            album_artists=album_artists,
            track_number=track_number,
            total_tracks=total,
            album_meta=album,
            encoder=(encoder or '').strip() or None,
            encoded_by=(encoded_by or '').strip() or None,
            lyrics=lyrics,
            synced_lyrics=synced_lyrics,
            rich_credits=bool(rich_credits),
            **credits,
        )

        if suffix == '.flac':
            self._tag_flac(path, **kw)
        elif suffix == '.wv':
            self._tag_wavpack(path, **kw)
        elif suffix == '.mp3':
            self._tag_mp3(path, **kw)
        elif suffix in {'.m4a', '.mp4', '.aac'}:
            self._tag_mp4(path, **kw)
        elif suffix in {'.opus', '.ogg'}:
            self._tag_ogg(path, **kw)
        elif suffix == '.wav':
            self._tag_wav(path, **kw)
        elif suffix in {'.aiff', '.aif'}:
            self._tag_aiff(path, **kw)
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

    def _tag_aiff(self, path: Path, **kw) -> None:
        """AIFF ID3 tags — same fields as WAV."""
        self._tag_id3_pcm_container(path, container='.aiff', **kw)

    def _tag_flac(self, path: Path, **kw) -> None:
        from mutagen.flac import FLAC

        audio = FLAC(path)
        self._apply_vorbis(audio, **kw)
        audio.save()

    def _tag_wavpack(self, path: Path, **kw) -> None:
        """WavPack APEv2 tags (same field names as Vorbis comments)."""
        from mutagen.wavpack import WavPack

        audio = WavPack(path)
        self._apply_vorbis(audio, **kw)
        audio.save()

    def _tag_ogg(self, path: Path, **kw) -> None:
        from mutagen.oggopus import OggOpus

        try:
            audio = OggOpus(path)
        except Exception:
            from mutagen.oggvorbis import OggVorbis

            audio = OggVorbis(path)
        self._apply_vorbis(audio, **kw)
        audio.save()

    def _apply_vorbis(
        self,
        audio,
        *,
        title: str,
        artists: list[str],
        album: str,
        album_artists: list[str],
        track_number: int,
        total_tracks: int | None,
        album_meta: AlbumMetadata | None = None,
        encoder: str | None = None,
        encoded_by: str | None = None,
        lyrics: str = '',
        synced_lyrics: str = '',
        composer: str = '',
        lyricist: str = '',
        conductor: str = '',
        work: str = '',
        movement: str = '',
        movementnumber: int = 0,
        movementtotal: int = 0,
        showmovement: bool = False,
        producer: str = '',
        engineer: str = '',
        mixer: str = '',
        performer: str = '',
        ensemble: str = '',
        orchestra: str = '',
        style: str = '',
        rich_credits: bool = True,
    ) -> None:
        audio['TITLE'] = [title]
        # Vorbis comments: one ARTIST=/ALBUMARTIST= field per name.
        audio['ARTIST'] = _people_tag_values(artists)
        audio['ALBUM'] = [album]
        audio['ALBUMARTIST'] = _people_tag_values(album_artists)
        if track_number > 0:
            audio['TRACKNUMBER'] = [str(track_number)]
            if total_tracks and total_tracks > 0:
                audio['TRACKTOTAL'] = [str(total_tracks)]
        else:
            audio.pop('TRACKNUMBER', None)
            audio.pop('TRACKTOTAL', None)
        disc_num, disc_total = _disc_numbers(album_meta)
        if disc_num is not None:
            audio['DISCNUMBER'] = [str(disc_num)]
            if disc_total and disc_total > 0:
                audio['DISCTOTAL'] = [str(disc_total)]
        if album_meta and album_meta.genre:
            audio['GENRE'] = [album_meta.genre]
        else:
            audio.pop('GENRE', None)
        if album_meta and album_meta.label:
            audio['LABEL'] = [album_meta.label]
        else:
            audio.pop('LABEL', None)
        catalog = _album_catalog(album_meta)
        if catalog:
            audio['CATALOGNUMBER'] = [catalog]
        else:
            audio.pop('CATALOGNUMBER', None)
        date = _album_date(album_meta)
        if date:
            audio['DATE'] = [date]
        else:
            audio.pop('DATE', None)
        barcode = _album_barcode(album_meta)
        if barcode:
            audio['BARCODE'] = [barcode]
        else:
            audio.pop('BARCODE', None)
        if track_number > 0:
            isrc = _track_isrc(album_meta, track_number)
            if isrc:
                audio['ISRC'] = [isrc]
            else:
                audio.pop('ISRC', None)
        else:
            audio.pop('ISRC', None)
        if _is_compilation(album_meta):
            audio['COMPILATION'] = ['1']
        else:
            audio.pop('COMPILATION', None)
        _apply_vorbis_release(audio, album_meta)
        _apply_vorbis_people(audio, 'COMPOSER', composer)
        _apply_vorbis_rich_credits(
            audio,
            rich_credits=rich_credits,
            lyricist=lyricist,
            conductor=conductor,
            work=work,
            movement=movement,
            movementnumber=movementnumber,
            movementtotal=movementtotal,
            showmovement=showmovement,
            producer=producer,
            engineer=engineer,
            mixer=mixer,
            performer=performer,
            ensemble=ensemble,
            orchestra=orchestra,
            style=style,
        )
        if encoder:
            audio['ENCODER'] = [encoder]
        else:
            audio.pop('ENCODER', None)
        if encoded_by:
            audio['ENCODED-BY'] = [encoded_by]
        else:
            audio.pop('ENCODED-BY', None)
        _apply_vorbis_lyrics(audio, lyrics=lyrics, synced_lyrics=synced_lyrics)

    def _tag_mp4(
        self,
        path: Path,
        *,
        title: str,
        artists: list[str],
        album: str,
        album_artists: list[str],
        track_number: int,
        total_tracks: int | None,
        album_meta: AlbumMetadata | None = None,
        encoder: str | None = None,
        encoded_by: str | None = None,
        lyrics: str = '',
        synced_lyrics: str = '',
        composer: str = '',
        lyricist: str = '',
        conductor: str = '',
        work: str = '',
        movement: str = '',
        movementnumber: int = 0,
        movementtotal: int = 0,
        showmovement: bool = False,
        producer: str = '',
        engineer: str = '',
        mixer: str = '',
        performer: str = '',
        ensemble: str = '',
        orchestra: str = '',
        style: str = '',
        rich_credits: bool = True,
    ) -> None:
        from mutagen.mp4 import MP4, MP4FreeForm

        audio = MP4(path)
        people = _people_tag_values(artists)
        album_people = _people_tag_values(album_artists)
        audio['\xa9nam'] = [title]
        # Native MP4 multi-value artist atoms (one string per artist).
        audio['\xa9ART'] = people
        audio['\xa9alb'] = [album]
        audio['aART'] = album_people
        if track_number > 0:
            total = total_tracks if total_tracks and total_tracks > 0 else 0
            audio['trkn'] = [(track_number, total)]
        elif 'trkn' in audio:
            del audio['trkn']
        disc_num, disc_total = _disc_numbers(album_meta)
        if disc_num is not None:
            audio['disk'] = [(disc_num, disc_total if disc_total else 0)]
        if album_meta and album_meta.genre:
            audio['\xa9gen'] = [album_meta.genre]
        elif '\xa9gen' in audio:
            del audio['\xa9gen']
        label_key = '----:com.apple.iTunes:LABEL'
        if album_meta and album_meta.label:
            audio['\xa9pub'] = [album_meta.label]
            # Picard reads the label from the LABEL freeform atom.
            audio[label_key] = [MP4FreeForm(album_meta.label.encode('utf-8'))]
        else:
            if '\xa9pub' in audio:
                del audio['\xa9pub']
            if label_key in audio:
                del audio[label_key]
        date = _album_date(album_meta)
        if date:
            audio['\xa9day'] = [date]
        elif '\xa9day' in audio:
            del audio['\xa9day']
        barcode = _album_barcode(album_meta)
        barcode_key = '----:com.apple.iTunes:BARCODE'
        if barcode:
            audio[barcode_key] = [MP4FreeForm(barcode.encode('utf-8'))]
        elif barcode_key in audio:
            del audio[barcode_key]
        catalog = _album_catalog(album_meta)
        catalog_key = '----:com.apple.iTunes:CATALOGNUMBER'
        if catalog:
            audio[catalog_key] = [MP4FreeForm(catalog.encode('utf-8'))]
        elif catalog_key in audio:
            del audio[catalog_key]
        isrc_key = '----:com.apple.iTunes:ISRC'
        if track_number > 0:
            isrc = _track_isrc(album_meta, track_number)
            if isrc:
                audio[isrc_key] = [MP4FreeForm(isrc.encode('utf-8'))]
            elif isrc_key in audio:
                del audio[isrc_key]
        elif isrc_key in audio:
            del audio[isrc_key]
        if _is_compilation(album_meta):
            audio['cpil'] = [True]
        elif 'cpil' in audio:
            del audio['cpil']
        _apply_mp4_release(audio, album_meta)
        _apply_mp4_people(audio, '\xa9wrt', composer)
        _apply_mp4_rich_credits(
            audio,
            rich_credits=rich_credits,
            lyricist=lyricist,
            conductor=conductor,
            work=work,
            movement=movement,
            movementnumber=movementnumber,
            movementtotal=movementtotal,
            showmovement=showmovement,
            producer=producer,
            engineer=engineer,
            mixer=mixer,
            performer=performer,
            ensemble=ensemble,
            orchestra=orchestra,
            style=style,
        )
        # ©too = Encoding Tool (Encoder); ©enc = Encoded By.
        if encoder:
            audio['\xa9too'] = [encoder]
        elif '\xa9too' in audio:
            del audio['\xa9too']
        if encoded_by:
            audio['\xa9enc'] = [encoded_by]
        elif '\xa9enc' in audio:
            del audio['\xa9enc']
        text = (lyrics or '').strip() or (synced_lyrics or '').strip()
        if text:
            audio['\xa9lyr'] = [text]
        elif '\xa9lyr' in audio:
            del audio['\xa9lyr']
        audio.save()
        # iTunes-style gapless tag for AAC, derived from the file's own edit list.
        write_aac_itunsmpb(path)

    def _tag_mp3(
        self,
        path: Path,
        *,
        title: str,
        artists: list[str],
        album: str,
        album_artists: list[str],
        track_number: int,
        total_tracks: int | None,
        album_meta: AlbumMetadata | None = None,
        encoder: str | None = None,
        encoded_by: str | None = None,
        lyrics: str = '',
        synced_lyrics: str = '',
        composer: str = '',
        lyricist: str = '',
        conductor: str = '',
        work: str = '',
        movement: str = '',
        movementnumber: int = 0,
        movementtotal: int = 0,
        showmovement: bool = False,
        producer: str = '',
        engineer: str = '',
        mixer: str = '',
        performer: str = '',
        ensemble: str = '',
        orchestra: str = '',
        style: str = '',
        rich_credits: bool = True,
    ) -> None:
        from mutagen.id3 import (
            ID3,
            TALB,
            TCON,
            TDRC,
            TIT2,
            TPE1,
            TPE2,
            TPOS,
            TPUB,
            TRCK,
            TSRC,
            TXXX,
            USLT,
        )
        from mutagen.mp3 import MP3

        audio = MP3(path, ID3=ID3)
        if audio.tags is None:
            audio.add_tags()
        tags = audio.tags
        assert tags is not None
        for frame in (
            'TIT2',
            'TPE1',
            'TALB',
            'TPE2',
            'TRCK',
            'TPOS',
            'TCON',
            'TPUB',
            'TCMP',
            'TDRC',
            'TSRC',
            'TCOM',
            'TEXT',
            'TPE3',
            'TIT1',
            'MVNM',
            'MVIN',
        ):
            tags.delall(frame)
        tags.delall('TXXX:BARCODE')
        tags.delall('TXXX:CATALOGNUMBER')
        _clear_id3_rich_credit_frames(tags)
        people = _people_tag_values(artists)
        album_people = _people_tag_values(album_artists)
        tags.add(TIT2(encoding=3, text=title))
        # ID3v2.4 null-separated multi-value (one name per value).
        tags.add(TPE1(encoding=3, text=people))
        tags.add(TALB(encoding=3, text=album))
        tags.add(TPE2(encoding=3, text=album_people))
        if track_number > 0:
            if total_tracks and total_tracks > 0:
                tags.add(TRCK(encoding=3, text=f'{track_number}/{total_tracks}'))
            else:
                tags.add(TRCK(encoding=3, text=str(track_number)))
        disc_num, disc_total = _disc_numbers(album_meta)
        if disc_num is not None:
            total = disc_total if disc_total and disc_total > 0 else 1
            tags.add(TPOS(encoding=3, text=f'{disc_num}/{total}'))
        if album_meta and album_meta.genre:
            tags.add(TCON(encoding=3, text=album_meta.genre))
        if album_meta and album_meta.label:
            tags.add(TPUB(encoding=3, text=album_meta.label))
        date = _album_date(album_meta)
        if date:
            tags.add(TDRC(encoding=3, text=date))
        barcode = _album_barcode(album_meta)
        if barcode:
            tags.add(TXXX(encoding=3, desc='BARCODE', text=[barcode]))
        catalog = _album_catalog(album_meta)
        if catalog:
            tags.add(TXXX(encoding=3, desc='CATALOGNUMBER', text=[catalog]))
        if track_number > 0:
            isrc = _track_isrc(album_meta, track_number)
            if isrc:
                tags.add(TSRC(encoding=3, text=isrc))
        _apply_id3_compilation(tags, album_meta)
        _apply_id3_release(tags, album_meta)
        _apply_id3_credits_classical(
            tags,
            composer=composer,
            rich_credits=rich_credits,
            lyricist=lyricist,
            conductor=conductor,
            work=work,
            movement=movement,
            movementnumber=movementnumber,
            movementtotal=movementtotal,
            showmovement=showmovement,
            producer=producer,
            engineer=engineer,
            mixer=mixer,
            performer=performer,
            ensemble=ensemble,
            orchestra=orchestra,
            style=style,
        )
        _apply_id3_encoder_tags(tags, encoder=encoder, encoded_by=encoded_by)
        tags.delall('USLT')
        uslt_text = (lyrics or '').strip() or (synced_lyrics or '').strip()
        if uslt_text:
            tags.add(USLT(encoding=3, lang='eng', desc='', text=uslt_text))
        audio.save(v2_version=4)

    def _tag_wav(self, path: Path, **kw) -> None:
        self._tag_id3_pcm_container(path, container='.wav', **kw)

    def _tag_id3_pcm_container(
        self,
        path: Path,
        *,
        container: str,
        title: str,
        artists: list[str],
        album: str,
        album_artists: list[str],
        track_number: int,
        total_tracks: int | None,
        album_meta: AlbumMetadata | None = None,
        encoder: str | None = None,
        encoded_by: str | None = None,
        lyrics: str = '',
        synced_lyrics: str = '',
        composer: str = '',
        lyricist: str = '',
        conductor: str = '',
        work: str = '',
        movement: str = '',
        movementnumber: int = 0,
        movementtotal: int = 0,
        showmovement: bool = False,
        producer: str = '',
        engineer: str = '',
        mixer: str = '',
        performer: str = '',
        ensemble: str = '',
        orchestra: str = '',
        style: str = '',
        rich_credits: bool = True,
    ) -> None:
        """Shared ID3 tagging for WAV and AIFF."""
        try:
            from mutagen.id3 import (
                TALB,
                TCON,
                TDRC,
                TIT2,
                TPE1,
                TPE2,
                TPOS,
                TPUB,
                TRCK,
                TSRC,
                TXXX,
                USLT,
            )

            audio = self._open_id3_container(path, container=container)
            tags = audio.tags
            assert tags is not None
            for frame in (
                'TIT2',
                'TPE1',
                'TALB',
                'TPE2',
                'TRCK',
                'TPOS',
                'TCON',
                'TPUB',
                'TCMP',
                'TDRC',
                'TSRC',
                'TCOM',
                'TEXT',
                'TPE3',
                'TIT1',
                'MVNM',
                'MVIN',
            ):
                tags.delall(frame)
            tags.delall('TXXX:BARCODE')
            tags.delall('TXXX:CATALOGNUMBER')
            _clear_id3_rich_credit_frames(tags)
            people = _people_tag_values(artists)
            album_people = _people_tag_values(album_artists)
            tags.add(TIT2(encoding=3, text=title))
            tags.add(TPE1(encoding=3, text=people))
            tags.add(TALB(encoding=3, text=album))
            tags.add(TPE2(encoding=3, text=album_people))
            if track_number > 0:
                if total_tracks and total_tracks > 0:
                    tags.add(TRCK(encoding=3, text=f'{track_number}/{total_tracks}'))
                else:
                    tags.add(TRCK(encoding=3, text=str(track_number)))
            disc_num, disc_total = _disc_numbers(album_meta)
            if disc_num is not None:
                total = disc_total if disc_total and disc_total > 0 else 1
                tags.add(TPOS(encoding=3, text=f'{disc_num}/{total}'))
            if album_meta and album_meta.genre:
                tags.add(TCON(encoding=3, text=album_meta.genre))
            if album_meta and album_meta.label:
                tags.add(TPUB(encoding=3, text=album_meta.label))
            date = _album_date(album_meta)
            if date:
                tags.add(TDRC(encoding=3, text=date))
            barcode = _album_barcode(album_meta)
            if barcode:
                tags.add(TXXX(encoding=3, desc='BARCODE', text=[barcode]))
            catalog = _album_catalog(album_meta)
            if catalog:
                tags.add(TXXX(encoding=3, desc='CATALOGNUMBER', text=[catalog]))
            if track_number > 0:
                isrc = _track_isrc(album_meta, track_number)
                if isrc:
                    tags.add(TSRC(encoding=3, text=isrc))
            _apply_id3_compilation(tags, album_meta)
            _apply_id3_release(tags, album_meta)
            _apply_id3_credits_classical(
                tags,
                composer=composer,
                rich_credits=rich_credits,
                lyricist=lyricist,
                conductor=conductor,
                work=work,
                movement=movement,
                movementnumber=movementnumber,
                movementtotal=movementtotal,
                showmovement=showmovement,
                producer=producer,
                engineer=engineer,
                mixer=mixer,
                performer=performer,
                ensemble=ensemble,
                orchestra=orchestra,
                style=style,
            )
            _apply_id3_encoder_tags(tags, encoder=encoder, encoded_by=encoded_by)
            tags.delall('USLT')
            uslt_text = (lyrics or '').strip() or (synced_lyrics or '').strip()
            if uslt_text:
                tags.add(USLT(encoding=3, lang='eng', desc='', text=uslt_text))
            # ID3v2.4 keeps multi-artist TPE1/TPE2 as separate values.
            audio.save(v2_version=4)
        except Exception:
            log.debug(
                '%s tagging failed for %s',
                container.lstrip('.').upper(),
                path,
                exc_info=True,
            )


def _apply_vorbis_lyrics(audio, *, lyrics: str, synced_lyrics: str) -> None:
    plain = (lyrics or '').strip()
    synced = (synced_lyrics or '').strip()
    if plain:
        audio['LYRICS'] = [plain]
        audio['UNSYNCEDLYRICS'] = [plain]
    else:
        audio.pop('LYRICS', None)
        audio.pop('UNSYNCEDLYRICS', None)
    if synced:
        audio['SYNCEDLYRICS'] = [synced]
    else:
        audio.pop('SYNCEDLYRICS', None)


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


def _album_catalog(album_meta: AlbumMetadata | None) -> str:
    if album_meta is None:
        return ''
    return (album_meta.catalog_number or '').strip()


def _empty_rich_credit_kwargs() -> dict[str, object]:
    return {
        'composer': '',
        'lyricist': '',
        'conductor': '',
        'work': '',
        'movement': '',
        'movementnumber': 0,
        'movementtotal': 0,
        'showmovement': False,
        'producer': '',
        'engineer': '',
        'mixer': '',
        'performer': '',
        'ensemble': '',
        'orchestra': '',
        'style': '',
    }


def _track_credit_kwargs(
    track: TrackMetadata | None,
    *,
    album: AlbumMetadata | None = None,
    rich_credits: bool = True,
) -> dict[str, object]:
    from ready2rip.metadata.mb_credits import merge_album_track_credits

    out = _empty_rich_credit_kwargs()
    if track is not None:
        out['composer'] = (track.composer or '').strip()
    if album is not None:
        # Style is shown in Release Details regardless of Detailed credits.
        out['style'] = (album.style or '').strip()
    if not rich_credits:
        return out
    if track is not None:
        out.update(
            {
                'lyricist': (track.lyricist or '').strip(),
                'conductor': (track.conductor or '').strip(),
                'work': (track.work or '').strip(),
                'movement': (track.movement or '').strip(),
                'movementnumber': int(track.movementnumber or 0),
                'movementtotal': int(track.movementtotal or 0),
                'showmovement': bool(track.showmovement),
                'producer': (track.producer or '').strip(),
                'engineer': (track.engineer or '').strip(),
                'mixer': (track.mixer or '').strip(),
                'performer': (track.performer or '').strip(),
                'ensemble': (track.ensemble or '').strip(),
                'orchestra': (track.orchestra or '').strip(),
            }
        )
    if album is not None:
        for key in ('producer', 'engineer', 'mixer', 'ensemble', 'orchestra'):
            out[key] = merge_album_track_credits(
                str(out.get(key) or ''),
                str(getattr(album, key, '') or ''),
            )
    return out


def _apply_vorbis_people(audio, key: str, value: str) -> None:
    # _people_tag_values returns ['Unknown Artist'] for empty — treat blank specially.
    if not (value or '').strip():
        audio.pop(key, None)
        return
    audio[key] = _people_tag_values(value)


def _apply_vorbis_style(audio, style: str) -> None:
    text = (style or '').strip()
    if not text:
        audio.pop('STYLE', None)
        return
    from ready2rip.tags.artists import split_artists

    values = [v.strip() for v in split_artists(text) if v.strip()]
    if values:
        audio['STYLE'] = values
    else:
        audio.pop('STYLE', None)


def _apply_vorbis_rich_credits(
    audio,
    *,
    rich_credits: bool,
    lyricist: str,
    conductor: str,
    work: str,
    movement: str,
    movementnumber: int,
    movementtotal: int,
    showmovement: bool,
    producer: str,
    engineer: str,
    mixer: str,
    performer: str,
    ensemble: str,
    orchestra: str,
    style: str,
) -> None:
    if not rich_credits:
        lyricist = conductor = work = movement = ''
        movementnumber = movementtotal = 0
        showmovement = False
        producer = engineer = mixer = performer = ''
        ensemble = orchestra = ''  # STYLE is a genre, not a credit
    _apply_vorbis_people(audio, 'LYRICIST', lyricist)
    _apply_vorbis_people(audio, 'CONDUCTOR', conductor)
    _apply_vorbis_people(audio, 'PRODUCER', producer)
    _apply_vorbis_people(audio, 'ENGINEER', engineer)
    _apply_vorbis_people(audio, 'MIXER', mixer)
    _apply_vorbis_people(audio, 'PERFORMER', performer)
    _apply_vorbis_people(audio, 'ENSEMBLE', ensemble)
    _apply_vorbis_people(audio, 'ORCHESTRA', orchestra)
    _apply_vorbis_style(audio, style)
    if (work or '').strip():
        audio['WORK'] = [work.strip()]
    else:
        audio.pop('WORK', None)
    if (movement or '').strip():
        audio['MOVEMENTNAME'] = [movement.strip()]
    else:
        audio.pop('MOVEMENTNAME', None)
    if int(movementnumber or 0) > 0:
        audio['MOVEMENT'] = [str(int(movementnumber))]
    else:
        audio.pop('MOVEMENT', None)
    if int(movementtotal or 0) > 0:
        audio['MOVEMENTTOTAL'] = [str(int(movementtotal))]
    else:
        audio.pop('MOVEMENTTOTAL', None)
    if showmovement and (work or '').strip() and (movement or '').strip():
        audio['SHOWMOVEMENT'] = ['1']
    else:
        audio.pop('SHOWMOVEMENT', None)


def _apply_mp4_people(audio, key: str, value: str) -> None:
    if not (value or '').strip():
        if key in audio:
            del audio[key]
        return
    audio[key] = _people_tag_values(value)


def _apply_mp4_freeform_people(audio, key: str, value: str) -> None:
    from mutagen.mp4 import MP4FreeForm

    if not (value or '').strip():
        if key in audio:
            del audio[key]
        return
    names = _people_tag_values(value)
    audio[key] = [MP4FreeForm(name.encode('utf-8')) for name in names]


def _apply_mp4_freeform_style(audio, style: str) -> None:
    from mutagen.mp4 import MP4FreeForm

    key = '----:com.apple.iTunes:STYLE'
    text = (style or '').strip()
    if not text:
        if key in audio:
            del audio[key]
        return
    from ready2rip.tags.artists import split_artists

    values = [v.strip() for v in split_artists(text) if v.strip()]
    if not values:
        if key in audio:
            del audio[key]
        return
    audio[key] = [MP4FreeForm(v.encode('utf-8')) for v in values]


def _apply_mp4_rich_credits(
    audio,
    *,
    rich_credits: bool,
    lyricist: str,
    conductor: str,
    work: str,
    movement: str,
    movementnumber: int,
    movementtotal: int,
    showmovement: bool,
    producer: str,
    engineer: str,
    mixer: str,
    performer: str,
    ensemble: str,
    orchestra: str,
    style: str,
) -> None:
    if not rich_credits:
        lyricist = conductor = work = movement = ''
        movementnumber = movementtotal = 0
        showmovement = False
        producer = engineer = mixer = performer = ''
        ensemble = orchestra = ''  # STYLE is a genre, not a credit
    prefix = '----:com.apple.iTunes:'
    _apply_mp4_freeform_people(audio, f'{prefix}LYRICIST', lyricist)
    _apply_mp4_freeform_people(audio, f'{prefix}CONDUCTOR', conductor)
    _apply_mp4_freeform_people(audio, f'{prefix}PRODUCER', producer)
    _apply_mp4_freeform_people(audio, f'{prefix}ENGINEER', engineer)
    _apply_mp4_freeform_people(audio, f'{prefix}MIXER', mixer)
    _apply_mp4_freeform_people(audio, f'{prefix}PERFORMER', performer)
    _apply_mp4_freeform_people(audio, f'{prefix}ENSEMBLE', ensemble)
    _apply_mp4_freeform_people(audio, f'{prefix}ORCHESTRA', orchestra)
    _apply_mp4_freeform_style(audio, style)
    if (work or '').strip():
        audio['\xa9wrk'] = [work.strip()]
    elif '\xa9wrk' in audio:
        del audio['\xa9wrk']
    if (movement or '').strip():
        audio['\xa9mvn'] = [movement.strip()]
    elif '\xa9mvn' in audio:
        del audio['\xa9mvn']
    if int(movementnumber or 0) > 0:
        audio['\xa9mvi'] = [int(movementnumber)]
    elif '\xa9mvi' in audio:
        del audio['\xa9mvi']
    if int(movementtotal or 0) > 0:
        audio['\xa9mvc'] = [int(movementtotal)]
    elif '\xa9mvc' in audio:
        del audio['\xa9mvc']
    if showmovement and (work or '').strip() and (movement or '').strip():
        audio['shwm'] = [1]
    elif 'shwm' in audio:
        del audio['shwm']


def _clear_id3_rich_credit_frames(tags) -> None:
    for desc in (
        'WORK',
        'SHOWMOVEMENT',
        'PRODUCER',
        'ENGINEER',
        'MIXER',
        'PERFORMER',
        'ENSEMBLE',
        'ORCHESTRA',
        'STYLE',
        'MOVEMENTNAME',
        'MOVEMENT',
    ):
        tags.delall(f'TXXX:{desc}')


def _apply_id3_txxx_people(tags, desc: str, value: str) -> None:
    from mutagen.id3 import TXXX

    if not (value or '').strip():
        return
    tags.add(TXXX(encoding=3, desc=desc, text=_people_tag_values(value)))


def _apply_id3_txxx_style(tags, style: str) -> None:
    from mutagen.id3 import TXXX

    from ready2rip.tags.artists import split_artists

    text = (style or '').strip()
    if not text:
        return
    values = [v.strip() for v in split_artists(text) if v.strip()]
    if values:
        tags.add(TXXX(encoding=3, desc='STYLE', text=values))


def _apply_id3_credits_classical(
    tags,
    *,
    composer: str,
    rich_credits: bool = True,
    lyricist: str = '',
    conductor: str = '',
    work: str = '',
    movement: str = '',
    movementnumber: int = 0,
    movementtotal: int = 0,
    showmovement: bool = False,
    producer: str = '',
    engineer: str = '',
    mixer: str = '',
    performer: str = '',
    ensemble: str = '',
    orchestra: str = '',
    style: str = '',
) -> None:
    from mutagen.id3 import TCOM, TEXT, TIT1, TPE3, TXXX

    try:
        from mutagen.id3 import MVIN, MVNM
    except ImportError:  # pragma: no cover - older mutagen
        MVIN = None  # type: ignore[misc, assignment]
        MVNM = None  # type: ignore[misc, assignment]

    if (composer or '').strip():
        tags.add(TCOM(encoding=3, text=_people_tag_values(composer)))
    # STYLE is a genre (Release Details), written regardless of Detailed credits.
    _apply_id3_txxx_style(tags, style)
    if not rich_credits:
        return
    if (lyricist or '').strip():
        tags.add(TEXT(encoding=3, text=_people_tag_values(lyricist)))
    if (conductor or '').strip():
        tags.add(TPE3(encoding=3, text=_people_tag_values(conductor)))
    _apply_id3_txxx_people(tags, 'PRODUCER', producer)
    _apply_id3_txxx_people(tags, 'ENGINEER', engineer)
    _apply_id3_txxx_people(tags, 'MIXER', mixer)
    _apply_id3_txxx_people(tags, 'PERFORMER', performer)
    _apply_id3_txxx_people(tags, 'ENSEMBLE', ensemble)
    _apply_id3_txxx_people(tags, 'ORCHESTRA', orchestra)
    work_text = (work or '').strip()
    if work_text:
        tags.add(TIT1(encoding=3, text=work_text))
        tags.add(TXXX(encoding=3, desc='WORK', text=[work_text]))
    movement_text = (movement or '').strip()
    if movement_text:
        if MVNM is not None:
            tags.add(MVNM(encoding=3, text=movement_text))
        else:
            tags.add(TXXX(encoding=3, desc='MOVEMENTNAME', text=[movement_text]))
    num = int(movementnumber or 0)
    total = int(movementtotal or 0)
    if num > 0 or total > 0:
        text = (
            f'{num}/{total}' if num > 0 and total > 0 else (str(num) if num > 0 else f'0/{total}')
        )
        if MVIN is not None:
            tags.add(MVIN(encoding=3, text=text))
        else:
            tags.add(TXXX(encoding=3, desc='MOVEMENT', text=[text]))
    if showmovement and work_text and movement_text:
        tags.add(TXXX(encoding=3, desc='SHOWMOVEMENT', text=['1']))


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


def _disc_numbers(
    album_meta: AlbumMetadata | None,
) -> tuple[int | None, int | None]:
    """Return (disc_number, total_discs) for tagging, or (None, None)."""
    if album_meta is None:
        return None, None
    disc = int(album_meta.medium_position or 0)
    total = int(album_meta.medium_count or 0)
    if disc < 1:
        disc = 1
    if total < 1:
        total = 1
    # Always write at least disc 1/1 so players get consistent multi-disc fields.
    return disc, total


def _album_date(album_meta: AlbumMetadata | None) -> str:
    if album_meta is None:
        return ''
    return normalize_release_date((album_meta.date or '').strip())


def _album_barcode(album_meta: AlbumMetadata | None) -> str:
    if album_meta is None:
        return ''
    digits = ''.join(ch for ch in (album_meta.barcode or '') if ch.isdigit())
    return digits if len(digits) >= 12 else ''


def _track_isrc(album_meta: AlbumMetadata | None, track_number: int) -> str:
    if album_meta is None:
        return ''
    meta: TrackMetadata | None = track_meta_for(album_meta, track_number)
    raw = (meta.isrc if meta is not None else '') or ''
    cleaned = ''.join(ch for ch in raw.upper() if ch.isalnum())
    return cleaned if len(cleaned) == 12 else ''
