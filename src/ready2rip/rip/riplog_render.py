# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure rip-log formatting: header, settings, tracks, and summary."""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ready2rip import config
from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult
from ready2rip.disc.probe import DiscInfo
from ready2rip.metadata.models import AlbumMetadata
from ready2rip.paths import track_meta_for
from ready2rip.rip.encode import encode_command_summary
from ready2rip.rip.logcrc import append_log_checksum
from ready2rip.settings_defs import (
    rip_log_aac_quality,
    rip_log_mp3_quality,
    rip_log_vorbis_quality,
)

if TYPE_CHECKING:
    from ready2rip.rip.riplog_model import TrackLogEntry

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
    if lower == 'failed':
        return f'Copy {status}'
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


def _render_header(log) -> list[str]:
    """Banner, album identity, drive, and offset lines."""
    lines: list[str] = []
    app = 'Ready to Rip'
    ver = config.APPLICATION_VERSION
    started = _format_log_time(log.started_at)
    if log.finished_at is not None:
        finished = _format_log_time(log.finished_at)
        elapsed = _format_elapsed_short((log.finished_at - log.started_at).total_seconds())
        lines.append(f'{app} {ver} — {started} → {finished} ({elapsed})')
    else:
        lines.append(f'{app} {ver} — {started}')
    lines.append('')

    artist = (log.album.artist if log.album else '') or 'Unknown Artist'
    album = (log.album.title if log.album else '') or 'Unknown Album'
    lines.append(f'{artist} / {album}')
    meta_bits: list[str] = []
    if log.album and log.album.date:
        meta_bits.append(log.album.date)
    if log.album and log.album.musicbrainz_release_id:
        meta_bits.append(f'MB release {log.album.musicbrainz_release_id}')
    if meta_bits:
        lines.append(' · '.join(meta_bits))
    id_bits: list[str] = []
    if log.freedb_id:
        id_bits.append(f'FreeDB {log.freedb_id}')
    if log.musicbrainz_discid:
        id_bits.append(f'MB disc {log.musicbrainz_discid}')
    if log.accuraterip_disc_id:
        id_bits.append(f'AccurateRip {log.accuraterip_disc_id}')
    if id_bits:
        lines.append(' · '.join(id_bits))
    catalog = _disc_catalog(log.disc, log.album)
    if catalog:
        lines.append(f'Catalog: {catalog}')
    lines.append('')

    if log.drive_model:
        lines.append(f'Drive: {log.device or "unknown"} ({log.drive_model})')
    else:
        lines.append(f'Drive: {log.device or "unknown"}')
    offset_note = (
        'calibrated' if log.offset_configured else 'NOT CALIBRATED — AccurateRip may mismatch'
    )
    lines.append(
        f'Offset: {log.sample_offset} ({offset_note}) · '
        f'Overread: {_overread_log_text(log.overread_label)}'
    )
    lines.append('')
    return lines


def _render_settings(log) -> list[str]:
    """Read mode, encode/tags/DB options, TOC, and disc-image block."""
    lines: list[str] = []
    # Reflect what was actually used for the final audio, not only intent.
    final_modes = [(t.extract_mode or '').lower() for t in log.tracks if t.number > 0]
    any_burst = any('burst' in m for m in final_modes)
    all_burst = bool(final_modes) and all('burst' in m for m in final_modes)
    rip_mode = (getattr(log, 'rip_mode', '') or '').strip().lower()
    if log.burst_mode or all_burst or rip_mode == 'burst':
        read_mode = 'Burst (no error recovery)'
        read_cmd = log._read_command(mode='burst')
    elif rip_mode == 'recovery':
        read_mode = 'Recovery'
        read_cmd = log._read_command(mode='recovery')
    elif any_burst:
        read_mode = 'Secure + burst'
        read_cmd = log._read_command(mode='secure', burst_also=True)
    else:
        read_mode = 'Secure'
        read_cmd = log._read_command(mode='secure')
    read_bits = [read_mode]
    if log.burst_mode or rip_mode in ('burst', 'recovery'):
        read_bits.append('no test&copy')
    elif log.test_and_copy:
        read_bits.append(f'test&copy (max {max(0, log.test_copy_max_retries)} CRC retry)')
    else:
        read_bits.append('no test&copy')
    if rip_mode == 'recovery':
        if log.recovery_timeout_minutes <= 0:
            read_bits.append('no per-track time limit')
        else:
            read_bits.append(f'per-track time limit {log.recovery_timeout_minutes} min')
    if log.fast_first_pass_disabled:
        read_bits.append('fast first pass disabled after AccurateRip misses')
    elif log.fast_first_pass_active:
        read_bits.append('fast first pass on')
    if rip_mode == 'archival' and log.always_test_and_copy:
        read_bits.append('always test & copy')
    if rip_mode == 'archival' and log.stop_on_failed_track:
        read_bits.append('stop on failed track')
    if log.defeat_audio_cache:
        read_bits.append('defeat cache')
    else:
        read_bits.append('no defeat cache')
    if not log.rip_htoa:
        read_bits.append('no HTOA')
    if not log.rip_data_tracks:
        read_bits.append('no data tracks')
    lines.append(' · '.join(read_bits))
    lines.extend(log._render_read_commands(read_cmd))

    gap_bits = ['gaps kept in the disc image' if log.copy_image else 'append to previous track']
    if log.disc is not None:
        src = (getattr(log.disc, 'pregap_source', '') or '').strip()
        if src:
            gap_bits.append(src)
        gap_tracks = sum(
            1 for t in log.disc.tracks if int(getattr(t, 'pregap_sectors', 0) or 0) > 0
        )
        if gap_tracks:
            gap_bits.append(f'{gap_tracks} track(s) with INDEX 00')
    lines.append('Gaps: ' + ' · '.join(gap_bits))
    lines.append('')

    fmt = (log.encode_format or '').strip().lower()
    encode_bits = [fmt.upper() or 'UNKNOWN']
    if fmt == 'flac':
        encode_bits.append(f'level {log.flac_compression}')
        encode_bits.append('lossless')
    elif fmt == 'wavpack':
        from ready2rip.settings_defs import rip_log_wavpack_level

        encode_bits.append(rip_log_wavpack_level(log.wavpack_compression))
        encode_bits.append('lossless')
    elif fmt == 'alac':
        encode_bits.append('lossless')
    elif fmt == 'mp3':
        encode_bits.append(rip_log_mp3_quality(log.mp3_quality))
    elif fmt == 'aac':
        encode_bits.append(rip_log_aac_quality(log.aac_quality))
    elif fmt == 'opus':
        encode_bits.append(f'{log.opus_bitrate} kBit/s VBR')
    elif fmt == 'vorbis':
        encode_bits.append(rip_log_vorbis_quality(log.vorbis_quality))
    else:
        encode_bits.append('PCM')
    lines.append(' · '.join(encode_bits))
    lines.append(
        'Encoder: '
        + encode_command_summary(
            log.encode_format,
            flac_compression=log.flac_compression,
            wavpack_compression=log.wavpack_compression,
            mp3_quality=log.mp3_quality,
            aac_quality=log.aac_quality,
            opus_bitrate=log.opus_bitrate,
            vorbis_quality=log.vorbis_quality,
        )
    )
    if log.also_encode:
        also_fmt = (log.also_encode_format or 'mp3').strip().lower()
        also_label = {
            'mp3': 'MP3',
            'aac': 'AAC',
            'opus': 'Opus',
            'vorbis': 'Ogg Vorbis',
        }.get(also_fmt, also_fmt.upper())
        layout = log.also_encode_folder or 'format_subdir'
        if layout == 'custom_folder' and log.also_encode_directory:
            layout_note = f'custom → {log.also_encode_directory}'
        else:
            layout_note = layout
        also_bits = [also_label, layout_note]
        if also_fmt == 'aac':
            also_bits.append(rip_log_aac_quality(log.aac_quality))
        elif also_fmt == 'mp3':
            also_bits.append(rip_log_mp3_quality(log.mp3_quality))
        elif also_fmt == 'opus':
            also_bits.append(f'{log.opus_bitrate} kBit/s VBR')
        elif also_fmt == 'vorbis':
            also_bits.append(rip_log_vorbis_quality(log.vorbis_quality))
        lines.append(f'Portable copy: {" · ".join(also_bits)}')
        lines.append(
            'Portable encoder: '
            + encode_command_summary(
                log.also_encode_format,
                flac_compression=log.flac_compression,
                mp3_quality=log.mp3_quality,
                aac_quality=log.aac_quality,
                opus_bitrate=log.opus_bitrate,
                vorbis_quality=log.vorbis_quality,
            )
        )

    tag_bits = [
        # Encoded by = Ready to Rip version; Encoder = codec tool string.
        f'Encoded by (ripper) {"yes" if log.add_ripper_tag else "no"}',
        'Encoder (codec) yes',
    ]
    if not log.embed_lyrics:
        tag_bits.append('lyrics no')
    else:
        mode = (log.lyrics_save_mode or 'both').strip().lower()
        lyrics_label = {
            'embed': 'lyrics embed',
            'sidecar': 'lyrics sidecar',
            'both': 'lyrics embed+sidecar',
        }.get(mode, f'lyrics {mode}')
        tag_bits.append(lyrics_label)
    if log.embed_artwork and log.embed_artwork_lossless:
        tag_bits.append('art lossy+lossless')
    elif log.embed_artwork:
        tag_bits.append('art lossy')
    elif log.embed_artwork_lossless:
        tag_bits.append('art lossless')
    else:
        tag_bits.append('art no')
    tag_bits.append(f'RG {"yes" if log.apply_replaygain else "no"}')
    lines.append('Tags: ' + ' · '.join(tag_bits))

    db_bits = [
        f'AccurateRip {"yes" if log.verify_accuraterip else "no"}',
    ]
    if log.ar_status:
        db_bits.append(_ar_status_log_text(log.ar_status))
    lines.append(' · '.join(db_bits))
    lines.append(f'CUE: {"yes" if log.write_cue_file else "no"}')
    lines.append('')

    if log.disc and log.disc.tracks:
        lines.append('TOC')
        lines.append('     Track |   Start  |  Length  |   Pregap | Start sector | End sector')
        lines.append('    ------------------------------------------------------------------')
        pregaps_known = _pregaps_known(log.disc)
        for t in log.disc.tracks:
            end = t.start_sector + t.length_sectors - 1
            start_lab = _msf_from_sectors(t.start_sector)
            len_lab = _msf_from_sectors(t.length_sectors)
            gap_lab = _pregap_column(t.pregap_sectors, known=pregaps_known)
            lines.append(
                f'       {t.number:2d}  | {start_lab:>8s} | {len_lab:>8s} | '
                f'{gap_lab:>8s} | {t.start_sector:9d}    | {end:8d}'
            )
        for d in getattr(log.disc, 'data_tracks', None) or []:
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
        log.image_path is not None
        or log.image_extract_mode
        or log.image_copy_crc
        or log.image_test_crc
    ):
        lines.append('Disc image')
        if log.image_path is not None:
            lines.append(f'     Filename {log._log_filename(log.image_path)}')
        if log.image_extract_mode:
            lines.append(f'     Extract  {log.image_extract_mode}')
        if log.image_test_crc and log.image_copy_crc:
            lines.append(f'     Test CRC {log.image_test_crc.upper()}')
            lines.append(f'     Copy CRC {log.image_copy_crc.upper()}')
            if getattr(log, 'image_sector_repaired', False):
                lines.append('     Verified by sector repair')
            elif log.image_crc_matched is True:
                lines.append('     CRCs matched')
            elif log.image_crc_matched is False:
                lines.append('     WARNING: Test and Copy CRCs differ')
        elif log.image_copy_crc:
            lines.append(f'     Audio CRC {log.image_copy_crc.upper()}')
        for line in log.image_attempt_log:
            if line.startswith('Sector repair'):
                lines.append(f'     {line}')
            else:
                lines.append(f'     Attempt: {line}')
        lines.append('')
    return lines


def _read_command(log, *, mode: str, burst_also: bool = False) -> str:
    """Backend name, version, and the flags this rip actually uses."""
    from ready2rip.rip.paranoia_cmd import build_paranoia_argv
    from ready2rip.rip.secure import SECURE_RETRY_SPEEDS

    binary = log.read_binary
    version = log.read_binary_version
    if not binary:
        binary, version = _detect_read_backend()
        log.read_binary = binary
        log.read_binary_version = version
    argv = build_paranoia_argv(
        binary or 'cd-paranoia',
        log.device or '/dev/sr0',
        mode=mode,
        sample_offset=log.sample_offset if log.offset_configured else 0,
        force_overread=log.force_overread,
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
    elif not log.offset_configured:
        text += ' (-O when calibrated)'
    if mode == 'recovery':
        from ready2rip.rip.secure import RECOVERY_RETRY_SPEEDS

        speeds = ', '.join(str(speed) for speed in RECOVERY_RETRY_SPEEDS)
        text += f'; retries add -S {speeds}'
    elif mode != 'burst' and SECURE_RETRY_SPEEDS:
        speeds = ', '.join(str(speed) for speed in SECURE_RETRY_SPEEDS)
        text += f'; retries add -S {speeds}'
    return text


def _fast_first_pass_usage(log) -> str:
    """``kept`` when every ripped track stayed on the fast pass, else ``fallback``."""
    rip_mode = (log.rip_mode or '').strip().lower()
    if log.copy_image or log.burst_mode or rip_mode in ('burst', 'recovery'):
        return ''
    kept = False
    fallback = False
    for track in log.tracks:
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


def _render_read_commands(log, default_cmd: str) -> list[str]:
    """Read command lines, including Fast First Pass and Secure fallback."""
    usage = log._fast_first_pass_usage()
    if usage == 'kept':
        return [f'Read: fast first pass: {log._read_command(mode="burst")}']
    if usage == 'fallback':
        return [
            f'Read: fast first pass: {log._read_command(mode="burst")}',
            f'Secure fallback: {log._read_command(mode="secure")}',
        ]
    return [f'Read: {default_cmd}']


def _log_filename(log, path: Path) -> str:
    """Path relative to the log directory, or the basename on another root."""
    base = log.log_directory
    if base is None and log.log_path is not None:
        base = log.log_path.parent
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


def _track_pre_emphasis(log, number: int) -> bool:
    if log.disc is None:
        return False
    for track in log.disc.tracks:
        if track.number == number:
            return bool(track.pre_emphasis)
    return False


def _render_track(log, entry: TrackLogEntry) -> list[str]:
    """Per-track Filename / CRC / AccurateRip / Copy status block."""
    lines: list[str] = []
    lines.append(f'Track {entry.number:2d}')
    if entry.output_path is not None:
        lines.append(f'     Filename {log._log_filename(entry.output_path)}')
    elif entry.filename:
        lines.append(f'     Filename {entry.filename}')
    elif log.image_path is not None:
        lines.append(f'     Source   disc image ({log.image_path.name})')
    for extra in entry.extra_outputs:
        lines.append(f'     Also     {log._log_filename(extra)}')
    if entry.title:
        lines.append(f'     Title    {entry.title}')
    isrc = _track_isrc(log.album, entry.number)
    if isrc:
        lines.append(f'     ISRC {isrc}')
    if log._track_pre_emphasis(entry.number):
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
                f'     WAV {entry.wav_bytes} B (expected ~{entry.expected_wav_bytes}, Δ {delta:+d})'
            )
    # Dual-pass CRC only when a real test pass was performed.
    if entry.crc_verified is not None:
        if entry.test_crc:
            lines.append(f'     Test CRC {entry.test_crc.upper()}')
        if entry.copy_crc:
            lines.append(f'     Copy CRC {entry.copy_crc.upper()}')
        if getattr(entry, 'sector_repaired', False):
            lines.append('     Verified by sector repair')
        elif entry.crc_verified:
            lines.append('     CRCs matched')
        else:
            lines.append('     WARNING: Test and Copy CRCs differ')
    elif entry.copy_crc:
        lines.append(f'     Audio CRC {entry.copy_crc.upper()} (single-pass)')
    if entry.accuraterip is not None:
        lines.append(f'     {_format_ar_line(entry.accuraterip)}')
    elif log.verify_accuraterip and _expect_accuraterip_result(entry):
        lines.append('     AccurateRip result missing')
    # Error correction block (skip duplicate quality line).
    for ec in entry.error_correction_lines:
        if ec.lower().startswith('track quality'):
            continue
        lines.append(f'     {ec}')
    for line in entry.attempt_log:
        if line.startswith('Sector repair'):
            lines.append(f'     {line}')
        else:
            lines.append(f'     Attempt: {line}')
    for note in entry.notes:
        lines.append(f'     Note: {note}')
    lines.append(f'     {_format_copy_status(entry)}')
    lines.append('')
    return lines


def render(log) -> str:
    lines: list[str] = []
    lines.extend(log._render_header())
    lines.extend(log._render_settings())
    for entry in log.tracks:
        lines.extend(log._render_track(entry))

    # Summary
    ar_checked = [t for t in log.tracks if t.accuraterip is not None]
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

    burst = [t.number for t in log.tracks if 'burst' in (t.extract_mode or '').lower()]
    if burst:
        intentional = bool(log.burst_mode) or (log.rip_mode or '').strip().lower() == 'burst'
        if intentional:
            lines.append(
                f'Burst (no error recovery) on track(s) {", ".join(str(n) for n in burst)} '
                '— paranoia disabled'
            )
        else:
            lines.append(
                f'WARNING: Burst (-Z) recovery on track(s) '
                f'{", ".join(str(n) for n in burst)} — not Secure-grade'
            )
        lines.append('')

    crc_ok = [
        t.number
        for t in log.tracks
        if t.crc_verified is True and not getattr(t, 'sector_repaired', False)
    ]
    crc_bad = [
        t.number
        for t in log.tracks
        if t.crc_verified is False and not getattr(t, 'sector_repaired', False)
    ]
    repaired = [t.number for t in log.tracks if getattr(t, 'sector_repaired', False)]
    if crc_bad:
        lines.append(f'Test & copy CRC MISMATCH on track(s): {", ".join(str(n) for n in crc_bad)}')
        lines.append('')
    elif crc_ok and not repaired:
        lines.append('Test & copy CRC matched on all dual-pass tracks')
        lines.append('')
    if repaired:
        lines.append('Sector repair verified track(s): ' + ', '.join(str(n) for n in repaired))
        lines.append('')

    errored = [t.number for t in log.tracks if t.had_errors]
    if errored:
        lines.append(f'There were errors on track(s): {", ".join(str(n) for n in errored)}')
        lines.append('')

    if log.history:
        lines.append('Session history:')
        for n in log.history:
            lines.append(f'  {n}')
        lines.append('')

    if log.replaygain_notes:
        lines.append('ReplayGain:')
        for n in log.replaygain_notes:
            lines.append(f'  {n}')
        lines.append('')

    if log.notes:
        lines.append('Notes:')
        for n in log.notes:
            lines.append(f'  {n}')
        lines.append('')

    # Overall Pass first, then extract/DB tiers — avoids “No errors”
    # sitting above a Pass FAIL (or the reverse skim confusion).
    if log.outcome_archival_ok is not None:
        arch = 'OK' if log.outcome_archival_ok else 'FAIL'
        rip_mode = (log.rip_mode or '').strip().lower()
        if log.outcome_secure_ok:
            secure = 'Secure OK'
        elif log.burst_mode or rip_mode == 'burst':
            secure = 'Burst (no error recovery)'
        elif rip_mode == 'recovery':
            secure = 'Recovery'
        else:
            secure = 'not Secure OK'
        if log.outcome_db_verified:
            db = 'DB verified'
        elif log.verify_accuraterip:
            db = 'not DB-verified'
        else:
            db = 'DB checks off'
        outcome = f'Outcome: Pass {arch} · {secure} · {db}'
        extra = _outcome_summary_extra(log.outcome_summary, outcome)
        if extra:
            outcome = f'{outcome} ({extra})'
        lines.append(outcome)

    intentional_burst = bool(log.burst_mode) or (log.rip_mode or '').strip().lower() == 'burst'
    recovery_burst = bool(burst) and not intentional_burst
    if log.cancelled:
        lines.append('Extraction cancelled by user')
    elif log.error:
        lines.append(f'Errors occurred: {log.error}')
    elif any(t.had_errors for t in log.tracks) or crc_bad or recovery_burst:
        lines.append(
            'Extraction completed with corrections and/or CRC issues (see per-track details)'
        )
    elif intentional_burst and burst:
        lines.append('Burst (no error recovery) extract completed (paranoia disabled)')
    elif log.outcome_archival_ok is False:
        lines.append('Secure checks failed (see Outcome and notes above)')
    else:
        lines.append('No errors occurred')

    lines.append('')
    lines.append('End of status report')
    lines.append('')
    # Interchangeable log signature (Rijndael-256 CBC XOR).
    return append_log_checksum('\n'.join(lines))
