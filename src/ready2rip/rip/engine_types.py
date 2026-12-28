# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared rip engine types."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path

from ready2rip.accuraterip import (
    AccurateRipResult,
)
from ready2rip.artwork.fetch import ArtworkImage
from ready2rip.disc.overread import (
    OverreadCapability,
)
from ready2rip.disc.probe import DiscInfo
from ready2rip.metadata.models import AlbumMetadata
from ready2rip.paths import (
    DEFAULT_ALBUM_FOLDER_TEMPLATE,
    DEFAULT_FILENAME_TEMPLATE,
)
from ready2rip.rip.encode_dest import (
    is_lossless_format,
    is_lossy_format,
)
from ready2rip.rip.paranoia_stats import ParanoiaStats
from ready2rip.rip.plan import (
    EncodeDest,
)
from ready2rip.rip.riplog import (
    TrackLogEntry,
)
from ready2rip.rip.secure import (
    SECURE_MIN_WAV_RATIO,
    SECURE_TEST_COPY_RETRIES,
)
from ready2rip.settings_defs import (
    DEFAULT_EXISTING_FILES_POLICY,
)
from ready2rip.tags.artists import DEFAULT_ARTIST_STYLE


class RipState(Enum):
    PREPARING = auto()
    RIPPING = auto()
    VERIFYING = auto()
    ENCODING = auto()
    REPLAYGAIN = auto()
    DONE = auto()


@dataclass
class RipProgress:
    track_number: int
    state: RipState
    fraction: float = 0.0  # overall 0..1
    message: str = ''
    # Optional per-track Verify icon update (AccurateRip or local rip OK/fail).
    verify_result: AccurateRipResult | None = None


@dataclass
class RipResult:
    success: bool
    output_files: list[Path] = field(default_factory=list)
    album_dir: Path | None = None
    error: str | None = None
    cancelled: bool = False
    accuraterip: list[AccurateRipResult] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    burst_tracks: list[int] = field(default_factory=list)
    log_path: Path | None = None
    cover_path: Path | None = None
    htoa_ripped: bool = False
    test_copy_mismatches: list[int] = field(default_factory=list)
    # Tiered outcome: secure CRC ≠ online DB confirm ≠ archival pass.
    secure_ok: bool = True
    db_verified: bool = False
    archival_ok: bool = True
    outcome_summary: str = ''
    # Primary CD audio tracks ripped. Copy Image writes one file for the disc.
    track_count: int = 0
    # Mode used for this run: archival (Secure), recovery, or burst.
    rip_mode: str = 'archival'
    copy_image: bool = False
    # Tracks requested for this run, and tracks that failed or were left unread.
    requested_tracks: list[int] = field(default_factory=list)
    failed_tracks: list[int] = field(default_factory=list)
    # Per-track badge records filled when the rip finishes.
    track_statuses: list = field(default_factory=list)
    # Existing tracks skipped without a successful re-verify.
    skipped_unverified: list[int] = field(default_factory=list)
    # AccurateRip lookup failure from this run, if the database could not be reached.
    ar_lookup_error: str | None = None
    # Primary output file written for each audio track.
    track_outputs: dict[int, Path] = field(default_factory=dict)
    # Audio files encoded by this rip, excluding files kept by Skip.
    encoded_outputs: list[Path] = field(default_factory=list)
    # Tracks whose kept primary could not be decoded for a companion encode.
    undecodable_tracks: list[int] = field(default_factory=list)
    # Companion output files for each audio track.
    track_companions: dict[int, list[Path]] = field(default_factory=dict)
    # HTOA or data-track work that a retry still has to finish.
    pending_htoa: bool = False
    # True once a per-track run got far enough to report its progress.
    run_finished: bool = False
    # Disc tracks in a Recovery Copy Image that came out shorter than the TOC.
    image_truncated_tracks: list[int] = field(default_factory=list)
    pending_data: bool = False


@dataclass
class RipJob:
    """Description of a full-disc or multi-track rip."""

    device: str
    track_numbers: list[int]
    output_directory: Path
    encode_format: str = 'flac'  # flac | wav | aiff | wavpack | alac (+ lossy via also-encode)
    flac_compression: int = 5
    wavpack_compression: str = 'high'  # fast | normal | high | veryhigh | extra
    mp3_quality: str = 'v0'  # v6/v4/v2/v0 or cbr128/192/256/320
    aac_quality: str = 'cbr256'  # VBR 1–5 or cbr128/160/192/256/320
    aac_bitrate: int = 256  # legacy; prefer aac_quality
    opus_bitrate: int = 160
    vorbis_quality: str = 'q5'  # libvorbis q3–q10
    # Optional second (lossy) encode from the same verified WAV.
    also_encode: bool = False
    also_encode_format: str = 'mp3'
    also_encode_folder: str = 'format_subdir'
    # Used when also_encode_folder == 'custom_folder' (second output root).
    also_encode_directory: str = ''
    apply_replaygain: bool = True
    # Embed cover into MP3 / M4A / Opus / Ogg Vorbis.
    embed_artwork: bool = True
    # Embed cover into FLAC / WAV / AIFF.
    embed_artwork_lossless: bool = False
    # Lossy embed-sized preview (MP3 / M4A / Opus / Ogg Vorbis); prepare re-encodes JPEG Q90.
    artwork: ArtworkImage | None = None
    # Lossless embed-sized preview (FLAC / WAV / AIFF); prepare re-encodes JPEG Q90.
    artwork_lossless: ArtworkImage | None = None
    # Full-resolution original for folder cover (lossless dirs; never re-encoded).
    folder_artwork: ArtworkImage | None = None
    album: AlbumMetadata | None = None
    filename_template: str = DEFAULT_FILENAME_TEMPLATE
    album_folder_template: str = DEFAULT_ALBUM_FOLDER_TEMPLATE
    artist_style: str = DEFAULT_ARTIST_STYLE
    # Retained for older call sites; Multiple artists applies to all formats.
    m4a_feat_artists: bool = False
    save_cover_file: bool = True
    verify_accuraterip: bool = True
    sample_offset: int = 0
    # True after Detect or manual save in drive setup (offset may still be 0).
    offset_configured: bool = False
    # Drive can READ CD into lead-in / lead-out (for offset edge samples).
    overread: OverreadCapability = field(default_factory=OverreadCapability)
    disc_info: DiscInfo | None = None
    # Total tracks on the disc (for AR first/last sample skip), not just selected.
    disc_track_count: int = 0
    # archival | recovery | burst — drives extract flags below.
    rip_mode: str = 'archival'
    # Full-rip -Z (paranoia off). Skips secure passes and test & copy.
    burst_mode: bool = False
    # Secure: skip Fast First Pass and always run dual-pass Test & Copy.
    always_test_and_copy: bool = False
    # Secure: stop remaining tracks after a failed extract or verification.
    stop_on_failed_track: bool = False
    # Recovery: per-track time limit in minutes; 0 means no limit.
    recovery_timeout_minutes: int = 20
    # Expected minimum WAV size as a fraction of ideal CDDA size (near complete).
    min_wav_size_ratio: float = SECURE_MIN_WAV_RATIO
    # Write a detailed status log next to the ripped files.
    write_rip_log: bool = True
    # Write multi-file (or image) CUE sheet after a secure rip (lossless only).
    write_cue_file: bool = True
    # Write Ready2Rip + version into Encoded by (Ripper tag preference).
    # Encoder / ENCODER / TSSE / ©too always records the codec tool + version.
    add_ripper_tag: bool = True
    # Write MusicBrainz artist / album / composer sort names when available.
    write_sort_names: bool = True
    # Tag Detail: standard or complete (Sort Names is separate).
    tag_detail: str = 'standard'
    # Save lyrics with lossless encodes (master); mode chooses tags / sidecar / both.
    embed_lyrics: bool = True
    lyrics_save_mode: str = 'both'
    # Double-rip each track and require matching CRCs (test & copy).
    # Ignored when burst_mode is True (single -Z pass).
    test_and_copy: bool = True
    # Extra secure test+copy cycles after a CRC mismatch.
    # Each mismatch may try targeted sector repair. A failed repair does not
    # stop the remaining slower-speed retries (8x, then 4x).
    test_copy_max_retries: int = SECURE_TEST_COPY_RETRIES
    # Always seek/read elsewhere between test and copy to defeat drive audio cache.
    defeat_audio_cache: bool = True
    # Handle extended track-1 pregap as HTOA (track 00); never
    # prepend that pregap onto track 1. Standard 2s pause is ignored.
    rip_htoa: bool = True
    # Raw MODE1/2352 or MODE2/2352 .bin for mixed-mode / CD-Extra data.
    rip_data_tracks: bool = True
    # Copy Image: one continuous image (instead of per-track files).
    # Pair with write_cue_file for a matching image CUE sheet.
    copy_image: bool = False
    # overwrite | ask | skip | version — ask is resolved in the UI before run.
    existing_files: str = DEFAULT_EXISTING_FILES_POLICY
    # Longest edge for embeds when preparing from folder art.
    artwork_max_size: int = 600  # lossy embed edge; match settings default
    artwork_max_size_lossless: int = 600
    # Targeted retry of failed tracks; merge into the existing album log.
    retry_pass: bool = False
    # Tracks from the album pass being retried, used to rebuild CUE/ReplayGain siblings.
    retry_album_tracks: list[int] = field(default_factory=list)
    # Retry tracks whose existing files must be replaced even when Skip is on.
    retry_rewrite_tracks: list[int] = field(default_factory=list)
    # Files the earlier pass encoded; only these may be replaced under Skip.
    retry_encoded_outputs: list[Path] = field(default_factory=list)
    # Files written by the album pass being retried.
    retry_previous_outputs: list[Path] | None = None
    retry_previous_tracks: dict[int, Path] = field(default_factory=dict)
    retry_previous_companions: dict[int, list[Path]] = field(default_factory=dict)


@dataclass(frozen=True)
class EmbedArtworkSet:
    """Per-format-family embed images (lossy vs lossless sizes)."""

    lossy: ArtworkImage | None = None
    lossless: ArtworkImage | None = None

    def for_format(self, fmt: str, job: RipJob) -> ArtworkImage | None:
        if is_lossy_format(fmt):
            return self.lossy if job.embed_artwork else None
        if is_lossless_format(fmt):
            return self.lossless if job.embed_artwork_lossless else None
        return None


ProgressCallback = Callable[[RipProgress], None]


TrackReportFn = Callable[..., None]


@dataclass
class _TrackExtract:
    """Result of extracting one track to WAV (secure test&copy or burst)."""

    mode: str  # final encode path: secure | burst | fast-first-pass
    test_crc: str
    copy_crc: str
    peak: float | None
    elapsed: float  # total wall time (all passes / retries)
    stats: ParanoiaStats
    matched: bool  # dual-pass accepted when dual_pass (CRC match or sector repair)
    copy_wav: Path
    test_wav: Path
    error: str | None = None
    dual_pass: bool = False  # True only when real test&copy was done
    test_mode: str = ''  # mode of the successful test pass
    copy_mode: str = ''  # mode of the successful copy pass
    attempt_log: list[str] = field(default_factory=list)
    expected_wav_bytes: int = 0
    # True when a fast first pass was discarded and Secure test & copy ran.
    fast_pass_fallback: bool = False
    # AccurateRip result from the fast first-pass confirmation, when kept.
    ar_result: AccurateRipResult | None = None
    # Recovery accepted a WAV shorter than the TOC length (still ≥ 90%).
    truncated: bool = False
    # True when dual-pass accepted the copy after targeted sector-repair consensus.
    sector_repaired: bool = False


@dataclass
class _PendingEncode:
    """Background encode overlapping the next track's extraction."""

    future: Future[list[Path]]
    track_no: int
    idx: float
    dests: list[EncodeDest]
    extracted: _TrackExtract
    test_wav: Path
    copy_wav: Path
    log_entry: TrackLogEntry | None


class _CrcMismatch(Exception):
    """Secure test&copy failed after retries with no recovered copy WAV."""

    def __init__(self, track_number: int, message: str) -> None:
        super().__init__(message)
        self.track_number = track_number
        self.message = message
