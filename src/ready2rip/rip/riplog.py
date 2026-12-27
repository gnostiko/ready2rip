# SPDX-License-Identifier: GPL-3.0-or-later
"""Detailed rip status log."""

from __future__ import annotations

import array
import logging
import os
import re
import sys
import wave
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ready2rip import config
from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult
from ready2rip.disc.probe import DiscInfo
from ready2rip.metadata.models import AlbumMetadata
from ready2rip.paths import atomic_write_text, sanitize_component, track_meta_for
from ready2rip.rip.encode import encode_command_summary
from ready2rip.rip.logcrc import append_log_checksum
from ready2rip.settings_defs import (
    rip_log_aac_quality,
    rip_log_mp3_quality,
    rip_log_vorbis_quality,
)

log = logging.getLogger(__name__)

_ENGLISH_MONTHS = (
    'January',
    'February',
    'March',
    'April',
    'May',
    'June',
    'July',
    'August',
    'September',
    'October',
    'November',
    'December',
)


# First dotted numeric token, optionally with a +suffix (e.g. 10.2+2.0.2).
# Architecture triplets such as x86_64-pc-linux-gnu have no dotted number.
_READ_VERSION_RE = re.compile(r'(?<![A-Za-z0-9_.])\d+\.\d+(?:\.\d+)*(?:\+[0-9A-Za-z.]+)?')


def _parse_read_version(blob: str) -> str:
    """Return the reader version from ``--version`` output, or ``''``."""
    match = _READ_VERSION_RE.search(blob or '')
    return match.group(0) if match else ''


def _detect_read_backend() -> tuple[str, str]:
    """Return ``(binary path or name, version)`` for the paranoia reader."""
    try:
        from ready2rip.util import find_cdparanoia

        binary = find_cdparanoia() or ''
    except Exception:
        binary = ''
    if not binary:
        return 'cd-paranoia', ''
    version = ''
    try:
        import subprocess

        completed = subprocess.run(
            [binary, '--version'],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
        blob = (completed.stdout or '') + '\n' + (completed.stderr or '')
        version = _parse_read_version(blob)
    except Exception:
        version = ''
    return binary, version


def _format_elapsed_short(seconds: float) -> str:
    total = max(0, round(float(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f'{hours}h {minutes}m {secs}s'
    return f'{minutes}m {secs}s'


def _disc_catalog(disc: DiscInfo | None, album: AlbumMetadata | None) -> str:
    for value in (
        getattr(disc, 'mcn', '') if disc is not None else '',
        getattr(album, 'barcode', '') if album is not None else '',
    ):
        text = str(value or '').strip()
        if text:
            return text
    return ''


def _track_isrc(album: AlbumMetadata | None, number: int) -> str:
    meta = track_meta_for(album, number)
    if meta is None:
        return ''
    return (meta.isrc or '').strip()


def _format_log_time(when: datetime) -> str:
    """Local wall time with timezone offset; English month for portable logs."""
    aware = when.astimezone() if when.tzinfo is None else when
    month = _ENGLISH_MONTHS[aware.month - 1]
    return f'{aware.day}. {month} {aware.year}, {aware.strftime("%H:%M %z")}'


@dataclass
class TrackLogEntry:
    number: int
    title: str = ''
    filename: str = ''
    output_path: Path | None = None
    # Secondary encodes (also-encode / extra formats); not the primary Filename.
    extra_outputs: list[Path] = field(default_factory=list)
    # Human mode: e.g. "secure (test & copy)", "burst (full-disc after CRC mismatch)"
    extract_mode: str = 'secure'
    extract_seconds: float | None = None
    extract_speed_x: float | None = None
    peak_percent: float | None = None
    # Quality 0–100 from paranoia fixups / skips; None when not measured (burst).
    quality_percent: float | None = None
    # PCM CRC32 of the test pass (empty when no dual-pass test).
    test_crc: str = ''
    # PCM CRC32 of the audio that was encoded (copy or single-pass).
    copy_crc: str = ''
    # True/False only when a real dual-pass test&copy was performed.
    crc_verified: bool | None = None
    # Expected CDDA size (WAV header + PCM) vs actual file size.
    expected_wav_bytes: int = 0
    wav_bytes: int = 0
    accuraterip: AccurateRipResult | None = None
    status: str = 'OK'
    notes: list[str] = field(default_factory=list)
    # Chronological attempt history (retries, CRC mismatches, mode switches).
    attempt_log: list[str] = field(default_factory=list)
    # Pre-rendered error-correction lines (quality, counters, suspicious MSF).
    error_correction_lines: list[str] = field(default_factory=list)
    had_errors: bool = False


class RipLog:
    """Builds a human-readable extraction log for secure rips."""

    def __init__(self) -> None:
        self.started_at = datetime.now().astimezone()
        self.finished_at: datetime | None = None
        self.device: str = ''
        # Vendor + model from udev/sysfs when available (path alone is weak).
        self.drive_model: str = ''
        self.freedb_id: str = ''
        self.musicbrainz_discid: str = ''
        self.accuraterip_disc_id: str = ''
        # Copy Image session block (path after encode; CRCs from extract WAV).
        self.image_path: Path | None = None
        self.image_extract_mode: str = ''
        self.image_test_crc: str = ''
        self.image_copy_crc: str = ''
        self.image_crc_matched: bool | None = None
        self.sample_offset: int = 0
        self.offset_configured: bool = False
        self.overread_label: str = 'No'
        self.overread = None
        self.force_overread: bool = False
        self.read_binary: str = ''
        self.read_binary_version: str = ''
        self.log_directory: Path | None = None
        self.encode_format: str = 'flac'
        self.flac_compression: int = 5
        self.wavpack_compression: str = 'high'
        self.mp3_quality: str = 'v0'
        self.aac_quality: str = 'cbr256'
        self.aac_bitrate: int = 256
        self.opus_bitrate: int = 160
        self.vorbis_quality: str = 'q5'
        self.also_encode: bool = False
        self.also_encode_format: str = 'mp3'
        self.also_encode_folder: str = 'format_subdir'
        self.also_encode_directory: str = ''
        self.rip_mode: str = 'archival'
        self.burst_mode: bool = False
        self.burst_fallback: bool = False
        self.adaptive_secure: bool = False
        self.copy_image: bool = False
        self.verify_accuraterip: bool = True
        self.apply_replaygain: bool = True
        # Filled by finish_result before write.
        self.outcome_secure_ok: bool | None = None
        self.outcome_db_verified: bool | None = None
        self.outcome_archival_ok: bool | None = None
        self.outcome_summary: str = ''
        self.add_ripper_tag: bool = True
        self.embed_lyrics: bool = True
        self.lyrics_save_mode: str = 'both'
        self.embed_artwork: bool = True
        self.embed_artwork_lossless: bool = False
        self.test_and_copy: bool = True
        self.write_cue_file: bool = True
        self.defeat_audio_cache: bool = True
        self.rip_htoa: bool = True
        self.rip_data_tracks: bool = True
        self.album: AlbumMetadata | None = None
        self.disc: DiscInfo | None = None
        self.ar_status: str = ''
        self.tracks: list[TrackLogEntry] = []
        self.notes: list[str] = []
        # Session-level archival history (e.g. superseded secure rips before
        # a full-disc burst re-rip). Always printed in the log.
        self.history: list[str] = []
        self.error: str | None = None
        self.cancelled: bool = False
        self.replaygain_notes: list[str] = []
        self.log_path: Path | None = None
        # Max secure test&copy retries configured for this job.
        self.test_copy_max_retries: int = 3

    def configure_from_job(self, job) -> None:
        self.device = job.device
        self.drive_model = ''
        try:
            from ready2rip.disc.drive_info import probe_drive

            # udev/sysfs only — never cdparanoia on configure.
            drive = probe_drive(job.device, allow_optical=False)
            if drive.display_name and drive.display_name != drive.device:
                self.drive_model = drive.display_name
        except Exception:
            log.debug('Could not probe drive model for rip log', exc_info=True)
        self.freedb_id = ''
        self.musicbrainz_discid = ''
        self.accuraterip_disc_id = ''
        disc = job.disc_info
        if disc is not None:
            try:
                from ready2rip.accuraterip import disc_ids_from_info
                from ready2rip.disc.discid_util import identifiers_from_disc

                ids = identifiers_from_disc(disc)
                self.freedb_id = (ids.freedb_id or disc.freedb_id or '') or ''
                self.musicbrainz_discid = (ids.musicbrainz_discid or '') or ''
                ar_ids = disc_ids_from_info(disc)
                if ar_ids is not None:
                    self.accuraterip_disc_id = ar_ids.disc_id_string
            except Exception:
                self.freedb_id = (getattr(disc, 'freedb_id', None) or '') or ''
        self.sample_offset = job.sample_offset
        self.offset_configured = bool(getattr(job, 'offset_configured', False))
        overread = getattr(job, 'overread', None)
        self.overread = overread
        self.overread_label = overread.log_label if overread is not None else 'No'
        try:
            from ready2rip.rip.paranoia_cmd import want_force_overread

            self.force_overread = want_force_overread(self.sample_offset, overread)
        except Exception:
            self.force_overread = False
        self.read_binary, self.read_binary_version = _detect_read_backend()
        self.encode_format = job.encode_format
        self.flac_compression = job.flac_compression
        self.wavpack_compression = getattr(job, 'wavpack_compression', None) or 'high'
        self.mp3_quality = job.mp3_quality or 'v0'
        self.aac_quality = getattr(job, 'aac_quality', '') or (
            f'cbr{int(job.aac_bitrate)}' if getattr(job, 'aac_bitrate', 0) else 'cbr256'
        )
        self.aac_bitrate = job.aac_bitrate
        self.opus_bitrate = job.opus_bitrate
        self.vorbis_quality = getattr(job, 'vorbis_quality', '') or 'q5'
        self.also_encode = bool(getattr(job, 'also_encode', False))
        self.also_encode_format = getattr(job, 'also_encode_format', None) or 'mp3'
        self.also_encode_folder = getattr(job, 'also_encode_folder', None) or 'format_subdir'
        self.also_encode_directory = getattr(job, 'also_encode_directory', None) or ''
        self.rip_mode = (getattr(job, 'rip_mode', None) or 'archival').strip().lower()
        self.burst_mode = bool(getattr(job, 'burst_mode', False))
        self.burst_fallback = job.burst_fallback
        self.adaptive_secure = bool(getattr(job, 'adaptive_secure', False))
        self.copy_image = bool(getattr(job, 'copy_image', False))
        self.verify_accuraterip = job.verify_accuraterip
        self.apply_replaygain = job.apply_replaygain
        self.add_ripper_tag = bool(getattr(job, 'add_ripper_tag', True))
        self.embed_lyrics = bool(getattr(job, 'embed_lyrics', True))
        self.lyrics_save_mode = getattr(job, 'lyrics_save_mode', None) or 'both'
        self.embed_artwork = job.embed_artwork
        self.embed_artwork_lossless = bool(getattr(job, 'embed_artwork_lossless', False))
        self.test_and_copy = getattr(job, 'test_and_copy', True)
        self.write_cue_file = getattr(job, 'write_cue_file', True)
        self.defeat_audio_cache = getattr(job, 'defeat_audio_cache', True)
        self.rip_htoa = getattr(job, 'rip_htoa', True)
        self.rip_data_tracks = getattr(job, 'rip_data_tracks', True)
        self.album = job.album
        self.disc = job.disc_info
        self.test_copy_max_retries = int(getattr(job, 'test_copy_max_retries', 3) or 0)

    def begin_track(
        self,
        number: int,
        *,
        title: str = '',
    ) -> TrackLogEntry:
        entry = TrackLogEntry(number=number, title=title)
        self.tracks.append(entry)
        return entry

    def set_outcome(
        self,
        *,
        secure_ok: bool,
        db_verified: bool,
        archival_ok: bool,
        summary: str = '',
    ) -> None:
        """Record archival tiers for the session footer."""
        self.outcome_secure_ok = bool(secure_ok)
        self.outcome_db_verified = bool(db_verified)
        self.outcome_archival_ok = bool(archival_ok)
        self.outcome_summary = (summary or '').strip()

    def finish(self, *, error: str | None = None, cancelled: bool = False) -> None:
        self.finished_at = datetime.now().astimezone()
        self.error = error
        self.cancelled = cancelled

    def _render_header(self) -> list[str]:
        """Banner, album identity, drive, and offset lines."""
        lines: list[str] = []
        app = 'Ready to Rip'
        ver = config.APPLICATION_VERSION
        started = _format_log_time(self.started_at)
        if self.finished_at is not None:
            finished = _format_log_time(self.finished_at)
            elapsed = _format_elapsed_short((self.finished_at - self.started_at).total_seconds())
            lines.append(f'{app} {ver} — {started} → {finished} ({elapsed})')
        else:
            lines.append(f'{app} {ver} — {started}')
        lines.append('')

        artist = (self.album.artist if self.album else '') or 'Unknown Artist'
        album = (self.album.title if self.album else '') or 'Unknown Album'
        lines.append(f'{artist} / {album}')
        meta_bits: list[str] = []
        if self.album and self.album.date:
            meta_bits.append(self.album.date)
        if self.album and self.album.musicbrainz_release_id:
            meta_bits.append(f'MB release {self.album.musicbrainz_release_id}')
        if meta_bits:
            lines.append(' · '.join(meta_bits))
        id_bits: list[str] = []
        if self.freedb_id:
            id_bits.append(f'FreeDB {self.freedb_id}')
        if self.musicbrainz_discid:
            id_bits.append(f'MB disc {self.musicbrainz_discid}')
        if self.accuraterip_disc_id:
            id_bits.append(f'AccurateRip {self.accuraterip_disc_id}')
        if id_bits:
            lines.append(' · '.join(id_bits))
        catalog = _disc_catalog(self.disc, self.album)
        if catalog:
            lines.append(f'Catalog: {catalog}')
        lines.append('')

        if self.drive_model:
            lines.append(f'Drive: {self.device or "unknown"} ({self.drive_model})')
        else:
            lines.append(f'Drive: {self.device or "unknown"}')
        offset_note = (
            'calibrated' if self.offset_configured else 'NOT CALIBRATED — AccurateRip may mismatch'
        )
        lines.append(
            f'Offset: {self.sample_offset} ({offset_note}) · '
            f'Overread: {_overread_log_text(self.overread_label)}'
        )
        lines.append('')
        return lines

    def _render_settings(self) -> list[str]:
        """Read mode, encode/tags/DB options, TOC, and disc-image block."""
        lines: list[str] = []
        # Reflect what was actually used for the final audio, not only intent.
        final_modes = [(t.extract_mode or '').lower() for t in self.tracks if t.number > 0]
        any_burst = any('burst' in m for m in final_modes)
        all_burst = bool(final_modes) and all('burst' in m for m in final_modes)
        rip_mode = (getattr(self, 'rip_mode', '') or '').strip().lower()
        if self.burst_mode or all_burst or rip_mode == 'burst':
            read_mode = 'Burst (-Z)'
            read_cmd = self._read_command(mode='burst')
        elif any_burst:
            read_mode = 'Secure + burst fallback'
            read_cmd = self._read_command(mode='secure', burst_also=True)
        else:
            read_mode = 'Secure'
            read_cmd = self._read_command(mode='secure')
        read_bits = [read_mode]
        if self.burst_mode or rip_mode == 'burst':
            read_bits.append('no test&copy')
        elif self.test_and_copy:
            read_bits.append(f'test&copy (max {max(0, self.test_copy_max_retries)} CRC retry)')
        else:
            read_bits.append('no test&copy')
        if self.burst_fallback and not self.burst_mode and rip_mode != 'burst':
            read_bits.append('salvage failed tracks')
        if self.adaptive_secure and rip_mode == 'archival' and not self.copy_image:
            read_bits.append('fast first pass on')
        if self.defeat_audio_cache:
            read_bits.append('defeat cache')
        else:
            read_bits.append('no defeat cache')
        if not self.rip_htoa:
            read_bits.append('no HTOA')
        if not self.rip_data_tracks:
            read_bits.append('no data tracks')
        lines.append(' · '.join(read_bits))
        lines.extend(self._render_read_commands(read_cmd))

        gap_bits = [
            'gaps kept in the disc image' if self.copy_image else 'append to previous track'
        ]
        if self.disc is not None:
            src = (getattr(self.disc, 'pregap_source', '') or '').strip()
            if src:
                gap_bits.append(src)
            gap_tracks = sum(
                1 for t in self.disc.tracks if int(getattr(t, 'pregap_sectors', 0) or 0) > 0
            )
            if gap_tracks:
                gap_bits.append(f'{gap_tracks} track(s) with INDEX 00')
        lines.append('Gaps: ' + ' · '.join(gap_bits))
        lines.append('')

        fmt = (self.encode_format or '').strip().lower()
        encode_bits = [fmt.upper() or 'UNKNOWN']
        if fmt == 'flac':
            encode_bits.append(f'level {self.flac_compression}')
            encode_bits.append('lossless')
        elif fmt == 'wavpack':
            from ready2rip.settings_defs import rip_log_wavpack_level

            encode_bits.append(rip_log_wavpack_level(self.wavpack_compression))
            encode_bits.append('lossless')
        elif fmt == 'alac':
            encode_bits.append('lossless')
        elif fmt == 'mp3':
            encode_bits.append(rip_log_mp3_quality(self.mp3_quality))
        elif fmt == 'aac':
            encode_bits.append(rip_log_aac_quality(self.aac_quality))
        elif fmt == 'opus':
            encode_bits.append(f'{self.opus_bitrate} kBit/s VBR')
        elif fmt == 'vorbis':
            encode_bits.append(rip_log_vorbis_quality(self.vorbis_quality))
        else:
            encode_bits.append('PCM')
        lines.append(' · '.join(encode_bits))
        lines.append(
            'Encoder: '
            + encode_command_summary(
                self.encode_format,
                flac_compression=self.flac_compression,
                wavpack_compression=self.wavpack_compression,
                mp3_quality=self.mp3_quality,
                aac_quality=self.aac_quality,
                opus_bitrate=self.opus_bitrate,
                vorbis_quality=self.vorbis_quality,
            )
        )
        if self.also_encode:
            also_fmt = (self.also_encode_format or 'mp3').strip().lower()
            also_label = {
                'mp3': 'MP3',
                'aac': 'AAC',
                'opus': 'Opus',
                'vorbis': 'Ogg Vorbis',
            }.get(also_fmt, also_fmt.upper())
            layout = self.also_encode_folder or 'format_subdir'
            if layout == 'custom_folder' and self.also_encode_directory:
                layout_note = f'custom → {self.also_encode_directory}'
            else:
                layout_note = layout
            also_bits = [also_label, layout_note]
            if also_fmt == 'aac':
                also_bits.append(rip_log_aac_quality(self.aac_quality))
            elif also_fmt == 'mp3':
                also_bits.append(rip_log_mp3_quality(self.mp3_quality))
            elif also_fmt == 'opus':
                also_bits.append(f'{self.opus_bitrate} kBit/s VBR')
            elif also_fmt == 'vorbis':
                also_bits.append(rip_log_vorbis_quality(self.vorbis_quality))
            lines.append(f'Portable copy: {" · ".join(also_bits)}')
            lines.append(
                'Portable encoder: '
                + encode_command_summary(
                    self.also_encode_format,
                    flac_compression=self.flac_compression,
                    mp3_quality=self.mp3_quality,
                    aac_quality=self.aac_quality,
                    opus_bitrate=self.opus_bitrate,
                    vorbis_quality=self.vorbis_quality,
                )
            )

        tag_bits = [
            # Encoded by = Ready to Rip version; Encoder = codec tool string.
            f'Encoded by (ripper) {"yes" if self.add_ripper_tag else "no"}',
            'Encoder (codec) yes',
        ]
        if not self.embed_lyrics:
            tag_bits.append('lyrics no')
        else:
            mode = (self.lyrics_save_mode or 'both').strip().lower()
            lyrics_label = {
                'embed': 'lyrics embed',
                'sidecar': 'lyrics sidecar',
                'both': 'lyrics embed+sidecar',
            }.get(mode, f'lyrics {mode}')
            tag_bits.append(lyrics_label)
        if self.embed_artwork and self.embed_artwork_lossless:
            tag_bits.append('art lossy+lossless')
        elif self.embed_artwork:
            tag_bits.append('art lossy')
        elif self.embed_artwork_lossless:
            tag_bits.append('art lossless')
        else:
            tag_bits.append('art no')
        tag_bits.append(f'RG {"yes" if self.apply_replaygain else "no"}')
        lines.append('Tags: ' + ' · '.join(tag_bits))

        db_bits = [
            f'AccurateRip {"yes" if self.verify_accuraterip else "no"}',
        ]
        if self.ar_status:
            db_bits.append(_ar_status_log_text(self.ar_status))
        lines.append(' · '.join(db_bits))
        lines.append(f'CUE: {"yes" if self.write_cue_file else "no"}')
        lines.append('')

        if self.disc and self.disc.tracks:
            lines.append('TOC')
            lines.append('     Track |   Start  |  Length  |   Pregap | Start sector | End sector')
            lines.append('    ------------------------------------------------------------------')
            pregaps_known = _pregaps_known(self.disc)
            for t in self.disc.tracks:
                end = t.start_sector + t.length_sectors - 1
                start_lab = _msf_from_sectors(t.start_sector)
                len_lab = _msf_from_sectors(t.length_sectors)
                gap_lab = _pregap_column(t.pregap_sectors, known=pregaps_known)
                lines.append(
                    f'       {t.number:2d}  | {start_lab:>8s} | {len_lab:>8s} | '
                    f'{gap_lab:>8s} | {t.start_sector:9d}    | {end:8d}'
                )
            for d in getattr(self.disc, 'data_tracks', None) or []:
                end = d.start_sector + d.length_sectors - 1
                start_lab = _msf_from_sectors(d.start_sector)
                len_lab = _msf_from_sectors(d.length_sectors)
                gap_lab = _pregap_column(d.pregap_sectors, known=pregaps_known)
                lines.append(
                    f'       {d.number:2d}  | {start_lab:>8s} | {len_lab:>8s} | '
                    f'{gap_lab:>8s} | {d.start_sector:9d}    | {end:8d}  '
                    f'{d.cue_mode} session {d.session}'
                )
            lines.append('')

        if (
            self.image_path is not None
            or self.image_extract_mode
            or self.image_copy_crc
            or self.image_test_crc
        ):
            lines.append('Disc image')
            if self.image_path is not None:
                lines.append(f'     Filename {self._log_filename(self.image_path)}')
            if self.image_extract_mode:
                lines.append(f'     Extract  {self.image_extract_mode}')
            if self.image_test_crc and self.image_copy_crc:
                lines.append(f'     Test CRC {self.image_test_crc.upper()}')
                lines.append(f'     Copy CRC {self.image_copy_crc.upper()}')
                if self.image_crc_matched is True:
                    lines.append('     CRCs matched')
                elif self.image_crc_matched is False:
                    lines.append('     WARNING: Test and Copy CRCs differ')
            elif self.image_copy_crc:
                lines.append(f'     Audio CRC {self.image_copy_crc.upper()}')
            lines.append('')
        return lines

    def _read_command(self, *, mode: str, burst_also: bool = False) -> str:
        """Backend name, version, and the flags this rip actually uses."""
        from ready2rip.rip.paranoia_cmd import build_paranoia_argv
        from ready2rip.rip.secure import SECURE_RETRY_SPEEDS

        binary = self.read_binary
        version = self.read_binary_version
        if not binary:
            binary, version = _detect_read_backend()
            self.read_binary = binary
            self.read_binary_version = version
        argv = build_paranoia_argv(
            binary or 'cd-paranoia',
            self.device or '/dev/sr0',
            mode=mode,
            sample_offset=self.sample_offset if self.offset_configured else 0,
            force_overread=self.force_overread,
        )
        # Drop the device selector; the Drive line already names it.
        flags: list[str] = []
        skip_next = False
        for token in argv[1:]:
            if skip_next:
                skip_next = False
                continue
            if token == '-d':
                skip_next = True
                continue
            flags.append(token)
        name = Path(binary).name if binary else 'cd-paranoia'
        head = f'{name} {version}'.strip() if version else name
        text = f'{head} {" ".join(flags)}'.strip()
        if burst_also:
            text += ' (burst: -Z)'
        elif not self.offset_configured:
            text += ' (-O when calibrated)'
        if mode != 'burst' and SECURE_RETRY_SPEEDS:
            speeds = ', '.join(str(speed) for speed in SECURE_RETRY_SPEEDS)
            text += f'; retries add -S {speeds}'
        return text

    def _fast_first_pass_usage(self) -> str:
        """``kept`` when every ripped track stayed on the fast pass, else ``fallback``."""
        if self.copy_image or self.burst_mode or (self.rip_mode or '').strip().lower() == 'burst':
            return ''
        kept = False
        fallback = False
        for track in self.tracks:
            mode = (track.extract_mode or '').strip().lower()
            if 'after fast first pass' in mode:
                fallback = True
            elif 'fast first pass' in mode:
                kept = True
        if fallback:
            return 'fallback'
        if kept:
            return 'kept'
        return ''

    def _render_read_commands(self, default_cmd: str) -> list[str]:
        """Read command lines, including Fast First Pass and Secure fallback."""
        usage = self._fast_first_pass_usage()
        if usage == 'kept':
            return [f'Read: fast first pass: {self._read_command(mode="burst")}']
        if usage == 'fallback':
            return [
                f'Read: fast first pass: {self._read_command(mode="burst")}',
                f'Secure fallback: {self._read_command(mode="secure")}',
            ]
        return [f'Read: {default_cmd}']

    def _log_filename(self, path: Path) -> str:
        """Path relative to the log directory, or the basename on another root."""
        base = self.log_directory
        if base is None and self.log_path is not None:
            base = self.log_path.parent
        if base is None:
            return path.name
        try:
            resolved = path if path.is_absolute() else (base / path)
            base_resolved = base if base.is_absolute() else base.resolve()
            if resolved.anchor != base_resolved.anchor:
                return path.name
            return str(resolved.resolve().relative_to(base_resolved.resolve()))
        except (OSError, ValueError):
            try:
                if path.anchor and base.anchor and path.anchor != base.anchor:
                    return path.name
                return Path(os.path.relpath(path, base)).as_posix()
            except ValueError:
                return path.name

    def _track_pre_emphasis(self, number: int) -> bool:
        if self.disc is None:
            return False
        for track in self.disc.tracks:
            if track.number == number:
                return bool(track.pre_emphasis)
        return False

    def _render_track(self, entry: TrackLogEntry) -> list[str]:
        """Per-track Filename / CRC / AccurateRip / Copy status block."""
        lines: list[str] = []
        lines.append(f'Track {entry.number:2d}')
        if entry.output_path is not None:
            lines.append(f'     Filename {self._log_filename(entry.output_path)}')
        elif entry.filename:
            lines.append(f'     Filename {entry.filename}')
        elif self.image_path is not None:
            lines.append(f'     Source   disc image ({self.image_path.name})')
        for extra in entry.extra_outputs:
            lines.append(f'     Also     {self._log_filename(extra)}')
        if entry.title:
            lines.append(f'     Title    {entry.title}')
        isrc = _track_isrc(self.album, entry.number)
        if isrc:
            lines.append(f'     ISRC {isrc}')
        if self._track_pre_emphasis(entry.number):
            lines.append('     Pre-emphasis')
        stats: list[str] = []
        if entry.peak_percent is not None:
            stats.append(f'peak {entry.peak_percent:.1f}%')
        if entry.extract_speed_x is not None:
            stats.append(f'{entry.extract_speed_x:.1f}x')
        if entry.extract_seconds is not None:
            stats.append(f'{entry.extract_seconds:.1f}s')
        quality_line = ''
        if entry.quality_percent is not None:
            quality_line = f'Track quality {entry.quality_percent:.1f} %'
        else:
            for ec in entry.error_correction_lines:
                if ec.lower().startswith('track quality'):
                    quality_line = ec
                    break
        if quality_line:
            stats.append(quality_line.replace('Track quality ', 'quality ', 1))
        stats.append(entry.extract_mode or 'secure')
        if stats:
            lines.append('     ' + ' · '.join(stats))
        if entry.expected_wav_bytes > 0 and entry.wav_bytes > 0:
            delta = entry.wav_bytes - entry.expected_wav_bytes
            if delta != 0:
                lines.append(
                    f'     WAV {entry.wav_bytes} B '
                    f'(expected ~{entry.expected_wav_bytes}, Δ {delta:+d})'
                )
        # Dual-pass CRC only when a real test pass was performed.
        if entry.crc_verified is not None:
            if entry.test_crc:
                lines.append(f'     Test CRC {entry.test_crc.upper()}')
            if entry.copy_crc:
                lines.append(f'     Copy CRC {entry.copy_crc.upper()}')
            if entry.crc_verified:
                lines.append('     CRCs matched')
            else:
                lines.append('     WARNING: Test and Copy CRCs differ')
        elif entry.copy_crc:
            lines.append(f'     Audio CRC {entry.copy_crc.upper()} (single-pass)')
        if entry.accuraterip is not None:
            lines.append(f'     {_format_ar_line(entry.accuraterip)}')
        elif self.verify_accuraterip and _expect_accuraterip_result(entry):
            lines.append('     AccurateRip result missing')
        # Error correction block (skip duplicate quality line).
        for ec in entry.error_correction_lines:
            if ec.lower().startswith('track quality'):
                continue
            lines.append(f'     {ec}')
        for line in entry.attempt_log:
            lines.append(f'     Attempt: {line}')
        for note in entry.notes:
            lines.append(f'     Note: {note}')
        lines.append(f'     {_format_copy_status(entry)}')
        lines.append('')
        return lines

    def render(self) -> str:
        lines: list[str] = []
        lines.extend(self._render_header())
        lines.extend(self._render_settings())
        for entry in self.tracks:
            lines.extend(self._render_track(entry))

        # Summary
        ar_checked = [t for t in self.tracks if t.accuraterip is not None]
        if ar_checked:
            matches = sum(
                1
                for t in ar_checked
                if t.accuraterip and t.accuraterip.confidence == AccurateRipConfidence.MATCH
            )
            if matches == len(ar_checked):
                lines.append('All tracks accurately ripped')
            elif matches == 0:
                lines.append('No tracks could be verified as accurate')
            else:
                lines.append(f'{matches} of {len(ar_checked)} tracks accurately ripped')
            lines.append('')

        burst = [t.number for t in self.tracks if 'burst' in (t.extract_mode or '').lower()]
        if burst:
            intentional = bool(self.burst_mode) or (self.rip_mode or '').strip().lower() == 'burst'
            if intentional:
                lines.append(
                    f'Burst mode (-Z) on track(s) {", ".join(str(n) for n in burst)} '
                    '— paranoia disabled'
                )
            else:
                lines.append(
                    f'WARNING: Burst (-Z) recovery on track(s) '
                    f'{", ".join(str(n) for n in burst)} — not Secure-grade'
                )
            lines.append('')

        crc_ok = [t.number for t in self.tracks if t.crc_verified is True]
        crc_bad = [t.number for t in self.tracks if t.crc_verified is False]
        if crc_bad:
            lines.append(
                f'Test & copy CRC MISMATCH on track(s): {", ".join(str(n) for n in crc_bad)}'
            )
            lines.append('')
        elif crc_ok:
            lines.append('Test & copy CRC matched on all dual-pass tracks')
            lines.append('')

        errored = [t.number for t in self.tracks if t.had_errors]
        if errored:
            lines.append(f'There were errors on track(s): {", ".join(str(n) for n in errored)}')
            lines.append('')

        if self.history:
            lines.append('Session history:')
            for n in self.history:
                lines.append(f'  {n}')
            lines.append('')

        if self.replaygain_notes:
            lines.append('ReplayGain:')
            for n in self.replaygain_notes:
                lines.append(f'  {n}')
            lines.append('')

        if self.notes:
            lines.append('Notes:')
            for n in self.notes:
                lines.append(f'  {n}')
            lines.append('')

        # Overall Pass first, then extract/DB tiers — avoids “No errors”
        # sitting above a Pass FAIL (or the reverse skim confusion).
        if self.outcome_archival_ok is not None:
            arch = 'OK' if self.outcome_archival_ok else 'FAIL'
            rip_mode = (self.rip_mode or '').strip().lower()
            if self.outcome_secure_ok:
                secure = 'Secure OK'
            elif self.burst_mode or rip_mode == 'burst':
                secure = 'Burst mode'
            else:
                secure = 'not Secure OK'
            if self.outcome_db_verified:
                db = 'DB verified'
            elif self.verify_accuraterip:
                db = 'not DB-verified'
            else:
                db = 'DB checks off'
            outcome = f'Outcome: Pass {arch} · {secure} · {db}'
            extra = _outcome_summary_extra(self.outcome_summary, outcome)
            if extra:
                outcome = f'{outcome} ({extra})'
            lines.append(outcome)

        intentional_burst = (
            bool(self.burst_mode) or (self.rip_mode or '').strip().lower() == 'burst'
        )
        recovery_burst = bool(burst) and not intentional_burst
        if self.cancelled:
            lines.append('Extraction cancelled by user')
        elif self.error:
            lines.append(f'Errors occurred: {self.error}')
        elif any(t.had_errors for t in self.tracks) or crc_bad or recovery_burst:
            lines.append(
                'Extraction completed with corrections, burst fallback, '
                'and/or CRC issues (see per-track details)'
            )
        elif intentional_burst and burst:
            lines.append('Burst mode extract completed (paranoia disabled)')
        elif self.outcome_archival_ok is False:
            lines.append('Secure checks failed (see Outcome and notes above)')
        else:
            lines.append('No errors occurred')

        lines.append('')
        lines.append('End of status report')
        lines.append('')
        # Interchangeable log signature (Rijndael-256 CBC XOR).
        return append_log_checksum('\n'.join(lines))

    def default_log_filename(self) -> str:
        artist = sanitize_component((self.album.artist if self.album else '') or 'Unknown Artist')
        album = sanitize_component((self.album.title if self.album else '') or 'Unknown Album')
        stamp = self.started_at.strftime('%Y-%m-%d')
        return f'{artist} - {album} ({stamp}).log'

    def write(self, directory: Path, filename: str | None = None) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        name = filename or self.default_log_filename()
        path = directory / name
        self.log_directory = directory
        atomic_write_text(path, self.render())
        self.log_path = path
        return path


_PCM_CHUNK_FRAMES = 131072  # 256 KiB of 16-bit stereo


def _pcm_crc_from_raw(path: Path) -> str:
    raw = path.read_bytes()
    pcm = raw[44:] if len(raw) > 44 and raw[:4] == b'RIFF' else raw
    return f'{zlib.crc32(pcm) & 0xFFFFFFFF:08x}'


def wav_pcm_crc(wav_path: Path) -> str:
    """PCM CRC32 of a CDDA WAV (no peak scan). Fast path for the test pass."""
    crc = 0
    try:
        with wave.open(str(wav_path), 'rb') as wf:
            remaining = wf.getnframes()
            while remaining > 0:
                take = min(_PCM_CHUNK_FRAMES, remaining)
                data = wf.readframes(take)
                if not data:
                    break
                remaining -= take
                crc = zlib.crc32(data, crc)
        return f'{crc & 0xFFFFFFFF:08x}'
    except Exception:
        try:
            return _pcm_crc_from_raw(wav_path)
        except OSError:
            return ''


def analyze_pcm_for_log(pcm: bytes) -> tuple[str, float | None]:
    """Return ``(crc32_hex, peak_percent)`` from interleaved LE 16-bit stereo PCM."""
    if not pcm:
        return '', None
    crc = zlib.crc32(pcm) & 0xFFFFFFFF
    if len(pcm) % 2 != 0:
        return f'{crc:08x}', None
    samples = array.array('h')
    samples.frombytes(pcm if len(pcm) % 2 == 0 else pcm[:-1])
    if sys.byteorder != 'little':
        samples.byteswap()
    if not samples:
        return f'{crc:08x}', 0.0
    peak = max(abs(min(samples)), abs(max(samples)))
    peak_pct = (peak / 32767.0) * 100.0 if peak else 0.0
    return f'{crc:08x}', peak_pct


def analyze_wav_for_log(wav_path: Path) -> tuple[str, float | None]:
    """Return ``(crc32_hex, peak_percent)`` for a CDDA WAV file.

    PCM is read in ``_PCM_CHUNK_FRAMES`` chunks so a full-disc image does not
    have to sit in memory at once.
    """
    try:
        with wave.open(str(wav_path), 'rb') as wf:
            width = wf.getsampwidth()
            remaining = wf.getnframes()
            crc = 0
            peak = 0
            saw_pcm = False
            while remaining > 0:
                take = min(_PCM_CHUNK_FRAMES, remaining)
                data = wf.readframes(take)
                if not data:
                    break
                remaining -= take
                saw_pcm = True
                crc = zlib.crc32(data, crc)
                if width == 2 and len(data) % 2 == 0:
                    samples = array.array('h')
                    samples.frombytes(data)
                    if sys.byteorder != 'little':
                        samples.byteswap()
                    if samples:
                        peak = max(peak, abs(min(samples)), abs(max(samples)))
            if not saw_pcm:
                return '', None
            crc_hex = f'{crc & 0xFFFFFFFF:08x}'
            if width != 2:
                return crc_hex, None
            peak_pct = (peak / 32767.0) * 100.0 if peak else 0.0
            return crc_hex, peak_pct
    except Exception:
        try:
            return _pcm_crc_from_raw(wav_path), None
        except OSError:
            return '', None


def extraction_speed_x(length_sectors: int, elapsed_seconds: float) -> float | None:
    if elapsed_seconds <= 0 or length_sectors <= 0:
        return None
    # Realtime audio duration at 75 sectors/sec
    audio_seconds = length_sectors / 75.0
    return audio_seconds / elapsed_seconds


def title_for_track(album: AlbumMetadata | None, number: int) -> str:
    meta = track_meta_for(album, number)
    if meta and meta.title:
        return meta.title
    return f'Track {number:02d}'


def _overread_log_text(label: str) -> str:
    """Overread capability without repeating the capability name."""
    text = (label or '').strip() or 'No'
    if text == 'Yes':
        return 'Yes'
    if text == 'No':
        return 'No (silence fill)'
    if text == 'Lead-In only':
        return 'Lead-In only (silence fill on lead-out)'
    if text == 'Lead-Out only':
        return 'Lead-Out only (silence fill on lead-in)'
    return text


def _ar_status_log_text(status: str) -> str:
    """Drop a repeated AccurateRip prefix from the lookup status."""
    text = (status or '').strip()
    prefix = 'AccurateRip: '
    if text.startswith(prefix):
        return text[len(prefix) :]
    return text


def _pregaps_known(disc: DiscInfo) -> bool:
    source = (getattr(disc, 'pregap_source', '') or '').strip().lower()
    return bool(source) and source != 'none'


def _pregap_column(sectors: int, *, known: bool) -> str:
    if not known:
        return '—'
    return _msf_from_sectors(sectors)


_REDUNDANT_OUTCOME_SUMMARY = frozenset(
    {
        'pass fail',
        'pass ok',
        'secure ok',
        'burst mode',
        'db verified',
        'not db-verified',
        'db checks off',
        'secure extract',
        'not secure ok',
        'done',
    }
)


def _outcome_summary_extra(summary: str, outcome: str) -> str:
    """Return summary text that is not already printed on the Outcome line."""
    shown = (outcome or '').casefold()
    kept: list[str] = []
    for part in (summary or '').split('·'):
        token = part.strip()
        if not token:
            continue
        folded = token.casefold()
        if folded in shown or folded in _REDUNDANT_OUTCOME_SUMMARY:
            continue
        kept.append(token)
    return ' · '.join(kept)


def _msf_from_sectors(sectors: int) -> str:
    if sectors < 0:
        sectors = 0
    frames = sectors % 75
    total_sec = sectors // 75
    minutes, seconds = divmod(total_sec, 60)
    return f'{minutes:2d}:{seconds:02d}.{frames:02d}'


def _expect_accuraterip_result(entry: TrackLogEntry) -> bool:
    """True when a missing AR line would be a real omission (not skip/raw/data)."""
    mode = (entry.extract_mode or '').strip().lower()
    status = (entry.status or '').strip().lower()
    if mode.startswith('raw') or 'data' in mode:
        return False
    if 'skip' in status or 'silence' in status:
        return False
    return not status.startswith('verify failed')


def _format_copy_status(entry: TrackLogEntry) -> str:
    """Normalize Copy status wording for the per-track footer."""
    status = (entry.status or '').strip()
    lower = status.lower()
    if entry.had_errors or 'error' in lower:
        return 'Copy finished with errors'
    if 'skip' in lower:
        return f'Copy {status}'
    if lower in ('ok', 'finished', ''):
        return 'Copy OK'
    return f'Copy {status}'


def _format_ar_line(ar: AccurateRipResult) -> str:
    if ar.confidence == AccurateRipConfidence.MATCH:
        return (
            f'Accurately ripped (confidence {ar.confidence_count})  '
            f'[{ar.matched_version} CRC {ar.crc_v1 if ar.matched_version == "v1" else ar.crc_v2}]'
        )
    if ar.confidence == AccurateRipConfidence.MISMATCH:
        return (
            f'Cannot be verified as accurate (confidence {ar.confidence_count})  '
            f'[v1 {ar.crc_v1}  v2 {ar.crc_v2}]'
        )
    if ar.confidence == AccurateRipConfidence.NOT_IN_DB:
        return 'Track not present in AccurateRip database'
    if ar.confidence == AccurateRipConfidence.ERROR:
        return f'AccurateRip error: {ar.message}'
    return f'AccurateRip: {ar.message or "unknown"}'
