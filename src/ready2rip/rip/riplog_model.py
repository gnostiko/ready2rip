# SPDX-License-Identifier: GPL-3.0-or-later
"""Rip log data structures."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ready2rip.accuraterip import AccurateRipResult
from ready2rip.disc.probe import DiscInfo
from ready2rip.metadata.models import AlbumMetadata
from ready2rip.paths import sanitize_component
from ready2rip.rip.riplog_render import _detect_read_backend

log = logging.getLogger(__name__)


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
    # True when the accepted copy was recovered by targeted sector repair.
    sector_repaired: bool = False
    # Expected CDDA size (WAV header + PCM) vs actual file size.
    expected_wav_bytes: int = 0
    wav_bytes: int = 0
    # Recovery accepted a WAV shorter than the TOC length.
    truncated: bool = False
    accuraterip: AccurateRipResult | None = None
    status: str = 'OK'
    notes: list[str] = field(default_factory=list)
    # Chronological attempt history (retries, CRC mismatches, mode switches).
    attempt_log: list[str] = field(default_factory=list)
    # Pre-rendered error-correction lines (quality, counters, spot-check times).
    error_correction_lines: list[str] = field(default_factory=list)
    had_errors: bool = False
    hard_errors: int = 0
    repair: int = 0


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
        self.image_sector_repaired: bool = False
        self.image_attempt_log: list[str] = []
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
        self.always_test_and_copy: bool = False
        self.stop_on_failed_track: bool = False
        # True only when Fast First Pass actually ran for this disc.
        self.fast_first_pass_active: bool = False
        # True when Fast First Pass was turned off after AccurateRip misses.
        self.fast_first_pass_disabled: bool = False
        self.recovery_timeout_minutes: int = 20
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
        # When set, write() merges this pass into an existing album log.
        self.retry_pass: bool = False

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
        self.always_test_and_copy = bool(getattr(job, 'always_test_and_copy', False))
        self.stop_on_failed_track = bool(getattr(job, 'stop_on_failed_track', False))
        self.recovery_timeout_minutes = int(getattr(job, 'recovery_timeout_minutes', 20) or 0)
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
        self.retry_pass = bool(getattr(job, 'retry_pass', False))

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
        # Resolve through the riplog shim so tests can patch atomic writes.
        from ready2rip.rip import riplog
        from ready2rip.rip.riplog_merge import find_prior_rip_log, merge_retry_rip_log

        prior = find_prior_rip_log(directory) if self.retry_pass else None
        if prior is not None:
            try:
                prior_text = prior.read_text(encoding='utf-8')
            except OSError:
                prior_text = ''
            if prior_text.strip():
                riplog.atomic_write_text(prior, merge_retry_rip_log(prior_text, self))
                self.log_path = prior
                return prior
        riplog.atomic_write_text(path, self.render())
        self.log_path = path
        return path

    def _render_header(self) -> list[str]:
        from ready2rip.rip.riplog_render import _render_header

        return _render_header(self)

    def _render_settings(self) -> list[str]:
        from ready2rip.rip.riplog_render import _render_settings

        return _render_settings(self)

    def _read_command(self, *, mode: str, burst_also: bool = False) -> str:
        from ready2rip.rip.riplog_render import _read_command

        return _read_command(self, mode=mode, burst_also=burst_also)

    def _fast_first_pass_usage(self) -> str:
        from ready2rip.rip.riplog_render import _fast_first_pass_usage

        return _fast_first_pass_usage(self)

    def _render_read_commands(self, default_cmd: str) -> list[str]:
        from ready2rip.rip.riplog_render import _render_read_commands

        return _render_read_commands(self, default_cmd)

    def _log_filename(self, path: Path) -> str:
        from ready2rip.rip.riplog_render import _log_filename

        return _log_filename(self, path)

    def _track_pre_emphasis(self, number: int) -> bool:
        from ready2rip.rip.riplog_render import _track_pre_emphasis

        return _track_pre_emphasis(self, number)

    def _render_track(self, entry: TrackLogEntry) -> list[str]:
        from ready2rip.rip.riplog_render import _render_track

        return _render_track(self, entry)

    def render(self) -> str:
        from ready2rip.rip.riplog_render import render

        return render(self)
