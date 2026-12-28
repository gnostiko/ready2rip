# SPDX-License-Identifier: GPL-3.0-or-later
"""Verifier methods for :class:`~ready2rip.rip.engine.RipEngine`."""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from ready2rip.accuraterip import (
    AccurateRipConfidence,
    AccurateRipResult,
    local_verify_ok,
)
from ready2rip.i18n import _
from ready2rip.rip.engine_state import EngineCollaborator
from ready2rip.rip.engine_types import RipState
from ready2rip.rip.pcm_io import (
    image_track_pcm_from_view,
    load_cdda_pcm,
    open_cdda_wav_mmap,
)
from ready2rip.rip.riplog import (
    analyze_pcm_for_log,
    title_for_track,
)
from ready2rip.util import subprocess_env_for

log = logging.getLogger('ready2rip.rip.engine')

if TYPE_CHECKING:
    from ready2rip.accuraterip import AccurateRipVerifier
    from ready2rip.disc.probe import DiscInfo
    from ready2rip.rip.engine_types import RipJob, TrackReportFn
    from ready2rip.rip.paranoia_stats import ParanoiaStats
    from ready2rip.rip.riplog import RipLog, TrackLogEntry


class Verifier(EngineCollaborator):
    def _fast_first_pass_confirmed(
        self,
        ar_verifier: AccurateRipVerifier | None,
        wav_path: Path,
        track_no: int,
    ) -> AccurateRipResult | None:
        """AccurateRip result for this fast-read WAV, or None when the check failed."""
        if ar_verifier is None or not wav_path.is_file():
            return None
        try:
            return ar_verifier.verify_wav(wav_path, track_no)
        except Exception:
            log.warning('Fast first pass AccurateRip check failed for track %s', track_no)
            return None

    def _reuse_fast_pass_accuraterip(
        self,
        *,
        track_no: int,
        ar_result: AccurateRipResult,
        ar_results: list[AccurateRipResult],
        log_entry: TrackLogEntry | None,
        idx: float,
        report: TrackReportFn,
    ) -> None:
        """Apply the fast-pass AccurateRip result without hashing the PCM again."""
        from ready2rip.verify_mark import attach_crc_verified

        ar_results.append(ar_result)
        if log_entry is not None:
            log_entry.accuraterip = ar_result
            attach_crc_verified(ar_result, log_entry.crc_verified)
        else:
            attach_crc_verified(ar_result, None)
        report(
            track_no,
            RipState.VERIFYING,
            index=idx,
            sub=0.85,
            message=ar_result.message,
            verify_result=ar_result,
        )

    @staticmethod
    def _record_image_verify_load_failure(
        disc: DiscInfo,
        *,
        message: str,
        extract_mode: str,
        ar_verifier: AccurateRipVerifier | None,
        ar_results: list[AccurateRipResult],
        rip_log: RipLog | None,
        crc_verified: bool | None = None,
    ) -> None:
        """Append per-track ERROR results when Copy Image PCM cannot be loaded."""
        from ready2rip.verify_mark import attach_crc_verified

        mode_label = f'{extract_mode} (copy image)'
        for track in disc.tracks:
            entry = None
            if rip_log is not None:
                entry = rip_log.begin_track(
                    track.number,
                    title=title_for_track(rip_log.album, track.number),
                )
                entry.extract_mode = mode_label
                entry.status = 'verify failed'
                entry.had_errors = True
            if ar_verifier is not None:
                ar = AccurateRipResult(
                    track.number,
                    AccurateRipConfidence.ERROR,
                    message=message,
                )
                attach_crc_verified(ar, crc_verified)
                ar_results.append(ar)
                if entry is not None:
                    entry.accuraterip = ar

    def _verify_image_databases(
        self,
        wav_path: Path,
        disc: DiscInfo,
        *,
        file_start: int,
        extract_mode: str,
        image_stats: ParanoiaStats | None = None,
        ar_verifier: AccurateRipVerifier | None,
        ar_results: list[AccurateRipResult],
        notes: list[str],
        rip_log: RipLog | None,
        report: TrackReportFn,
        crc_verified: bool | None = None,
    ) -> None:
        """TOC-split a continuous image WAV; AccurateRip and/or local Verify icons."""
        from ready2rip.verify_mark import attach_crc_verified

        if not disc.tracks:
            return
        # AccurateRip off: still emit local OK per track once the image is readable.
        if ar_verifier is None:
            report(RipState.VERIFYING, 0.72, _('Confirming disc image tracks…'))
            for track in disc.tracks:
                if self._cancelled:
                    break
                ar = local_verify_ok(track.number, message=_('Image track ripped OK'))
                attach_crc_verified(ar, crc_verified)
                report(
                    RipState.VERIFYING,
                    0.75,
                    ar.message,
                    track_number=track.number,
                    verify_result=ar,
                )
            return

        report(RipState.VERIFYING, 0.70, _('Opening disc image for verification…'))

        try:
            image_view_cm = open_cdda_wav_mmap(wav_path)
        except Exception as exc:
            msg = f'Image PCM load failed: {exc}'
            log.warning('%s', msg)
            notes.append(msg)
            ui_msg = _('Image PCM load failed: {error}').format(error=exc)
            # Fail closed: empty results would otherwise skip archival checks.
            self._record_image_verify_load_failure(
                disc,
                message=msg,
                extract_mode=extract_mode,
                ar_verifier=ar_verifier,
                ar_results=ar_results,
                rip_log=rip_log,
                crc_verified=crc_verified,
            )
            for track in disc.tracks:
                ar = AccurateRipResult(
                    track.number,
                    AccurateRipConfidence.ERROR,
                    message=msg,
                )
                attach_crc_verified(ar, crc_verified)
                report(
                    RipState.VERIFYING,
                    0.72,
                    ui_msg,
                    track_number=track.number,
                    verify_result=ar,
                )
            return

        mode_label = f'{extract_mode} (copy image)'
        image_quality: float | None = None
        image_had_errors = False
        intentional_burst = bool(
            rip_log is not None
            and (rip_log.burst_mode or (rip_log.rip_mode or '').strip().lower() == 'burst')
        )
        if image_stats is not None:
            total_secs = sum(int(t.length_sectors) for t in disc.tracks)
            image_quality = image_stats.quality_percent(total_secs)
            recovered_burst = extract_mode == 'burst' and not intentional_burst
            image_had_errors = bool(image_stats.had_errors) or recovered_burst
        n = max(1, len(disc.tracks))
        with image_view_cm as image_view:
            for i, track in enumerate(disc.tracks):
                if self._cancelled:
                    break
                frac = 0.70 + 0.05 * ((i + 1) / n)
                report(
                    RipState.VERIFYING,
                    frac,
                    _('Verifying image track {n}…').format(n=track.number),
                )
                expected = max(0, int(track.length_sectors)) * 2352
                pcm = image_track_pcm_from_view(
                    image_view,
                    start_sector=track.start_sector,
                    length_sectors=track.length_sectors,
                    file_start=file_start,
                )
                log_entry: TrackLogEntry | None = None
                if rip_log is not None:
                    log_entry = rip_log.begin_track(
                        track.number,
                        title=title_for_track(rip_log.album, track.number),
                    )
                    log_entry.extract_mode = mode_label
                    log_entry.quality_percent = image_quality
                    log_entry.had_errors = image_had_errors
                if not pcm:
                    msg = (
                        f'Track {track.number}: empty PCM slice in image '
                        f'(start={track.start_sector}, file_start={file_start})'
                    )
                    notes.append(msg)
                    if log_entry is not None:
                        log_entry.status = 'ERROR'
                        log_entry.had_errors = True
                        log_entry.notes.append(msg)
                    ar = AccurateRipResult(
                        track.number,
                        AccurateRipConfidence.ERROR,
                        message=msg,
                    )
                    attach_crc_verified(ar, crc_verified)
                    ar_results.append(ar)
                    if log_entry is not None:
                        log_entry.accuraterip = ar
                    report(
                        RipState.VERIFYING,
                        frac,
                        # Translators: {n} is the track number; {start} and {file_start} are LBAs.
                        _(
                            'Track {n}: empty PCM slice in image '
                            '(start={start}, file_start={file_start})'
                        ).format(
                            n=track.number,
                            start=track.start_sector,
                            file_start=file_start,
                        ),
                        track_number=track.number,
                        verify_result=ar,
                    )
                    continue
                if expected and len(pcm) < expected:
                    msg = (
                        f'Track {track.number}: short PCM slice in image '
                        f'({len(pcm)} < {expected} bytes) — verification may fail'
                    )
                    notes.append(msg)
                    if log_entry is not None:
                        log_entry.notes.append(msg)
                        log_entry.had_errors = True

                if log_entry is not None:
                    _crc, peak = analyze_pcm_for_log(pcm)
                    if peak is not None:
                        log_entry.peak_percent = peak
                    if _crc:
                        log_entry.copy_crc = _crc

                ar = ar_verifier.verify_pcm(pcm, track.number)
                attach_crc_verified(ar, crc_verified)
                if log_entry is not None:
                    log_entry.crc_verified = crc_verified
                ar_results.append(ar)
                notes.append(f'Track {track.number} AR: {ar.message}')
                if log_entry is not None:
                    log_entry.accuraterip = ar
                report(
                    RipState.VERIFYING,
                    frac,
                    ar.message,
                    track_number=track.number,
                    verify_result=ar,
                )

    def _reverify_existing_track(
        self,
        *,
        job: RipJob,
        track_no: int,
        tmp_path: Path,
        ar_verifier: AccurateRipVerifier | None,
        ar_results: list[AccurateRipResult],
        log_entry: TrackLogEntry | None,
        idx: float,
        report: TrackReportFn,
        outputs: list[Path],
        track_output_pairs: list[tuple[int, Path]],
        notes: list[str],
        decoded_wav: Path | None = None,
    ) -> bool:
        """Decode an existing primary encode and run AccurateRip when possible.

        Returns True when the track was re-verified (or verify is off).
        """
        existing = self._probe_destinations_for_track(job, track_no)
        if not existing:
            return not job.verify_accuraterip
        primary = next((d for d in existing if d.primary), existing[0])
        if not primary.out_path.is_file():
            return False
        extras: list[Path] = []
        for dest in existing:
            if not dest.out_path.is_file():
                continue
            if dest.out_path not in outputs:
                outputs.append(dest.out_path)
            if not dest.primary:
                extras.append(dest.out_path)
        if primary.primary:
            track_output_pairs.append((track_no, primary.out_path))
        if log_entry is not None:
            log_entry.output_path = primary.out_path
            log_entry.filename = primary.out_path.name
            log_entry.extra_outputs = extras

        if ar_verifier is None:
            return True

        wav = decoded_wav or tmp_path / f'track{track_no:02d}_existing.wav'
        try:
            if decoded_wav is None and not self._decode_existing(primary.out_path, wav):
                notes.append(
                    f'Could not decode existing {primary.out_path.name} '
                    f'for track {track_no} re-verify'
                )
                return False
            self._verify_track_databases(
                wav,
                track_no,
                ar_verifier=ar_verifier,
                ar_results=ar_results,
                log_entry=log_entry,
                idx=idx,
                report=report,
            )
            return True
        except Exception as exc:
            log.warning('Re-verify existing track %s failed: %s', track_no, exc)
            notes.append(f'Re-verify failed for existing track {track_no}: {exc}')
            return False
        finally:
            if decoded_wav is None:
                self._unlink_quiet(wav)

    @staticmethod
    def _m4a_is_alac(path: Path) -> bool:
        """True when *path* is ALAC (lossless); False for AAC / unknown."""
        try:
            from mutagen.mp4 import MP4

            info = MP4(path).info
            for entry in getattr(info, 'codec_list', None) or ():
                name = str(entry).lower()
                if 'alac' in name:
                    return True
                if 'aac' in name or name in {'mp4a', 'mp4a-40-2'}:
                    return False
            codec = str(getattr(info, 'codec', '') or '').lower()
            if 'alac' in codec:
                return True
            if 'aac' in codec:
                return False
            return False
        except Exception as exc:
            log.debug('ALAC probe failed for %s: %s', path, exc)
            return False

    def _decode_existing(self, src: Path, dest: Path) -> bool:
        """Cancellable decode of an existing lossless file."""

        def run(cmd: list[str]) -> tuple[int, str]:
            return self._run_capture(cmd, what='decode existing file', timeout=600)

        return self._decode_existing_to_wav(src, dest, run=run)

    @staticmethod
    def _decode_existing_to_wav(src: Path, dest: Path, *, run=None) -> bool:
        """Decode a lossless (or WAV) file to 16-bit stereo 44.1 kHz WAV."""
        suffix = src.suffix.lower()
        if suffix == '.wav':
            try:
                shutil.copy2(src, dest)
                return dest.is_file() and dest.stat().st_size > 1000
            except OSError:
                return False
        if suffix in {'.flac', '.aiff', '.aif', '.wv'}:
            ffmpeg = shutil.which('ffmpeg')
            if not ffmpeg:
                return False
            cmd = [
                ffmpeg,
                '-y',
                '-nostdin',
                '-i',
                str(src),
                '-acodec',
                'pcm_s16le',
                '-ar',
                '44100',
                '-ac',
                '2',
                str(dest),
            ]
        elif suffix == '.m4a':
            # Only ALAC is archival; AAC .m4a must not count as re-verified.
            if not Verifier._m4a_is_alac(src):
                return False
            ffmpeg = shutil.which('ffmpeg')
            if not ffmpeg:
                return False
            cmd = [
                ffmpeg,
                '-y',
                '-nostdin',
                '-i',
                str(src),
                '-acodec',
                'pcm_s16le',
                '-ar',
                '44100',
                '-ac',
                '2',
                str(dest),
            ]
        else:
            # Lossy companions (mp3/opus/vorbis/aac) — cannot re-verify for archival.
            return False
        try:
            if run is not None:
                code, stderr = run(cmd)
            else:
                completed = subprocess.run(
                    cmd,
                    check=False,
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    timeout=600,
                    env=subprocess_env_for(cmd),
                )
                code, stderr = completed.returncode, completed.stderr or completed.stdout
        except (OSError, subprocess.TimeoutExpired, RuntimeError) as exc:
            log.debug('Decode existing failed (%s): %s', src, exc)
            return False
        if code != 0 or not dest.is_file() or dest.stat().st_size < 1000:
            detail = (stderr or '').strip()
            log.debug('Decode existing failed (%s): %s', src, detail[:200])
            return False
        return True

    def _verify_track_databases(
        self,
        wav_path: Path,
        track_no: int,
        *,
        ar_verifier: AccurateRipVerifier | None,
        ar_results: list[AccurateRipResult],
        log_entry: TrackLogEntry | None,
        idx: float,
        report: TrackReportFn,
    ) -> None:
        """One PCM load for peak/CRC log fields + AccurateRip."""
        need_peak = log_entry is not None and log_entry.peak_percent is None
        if ar_verifier is None and not need_peak:
            return

        report(
            track_no,
            RipState.VERIFYING,
            index=idx,
            sub=0.82,
            message=_('Verifying track {n}…').format(n=track_no),
        )
        pcm: bytes | None = None
        try:
            pcm = load_cdda_pcm(wav_path)
        except Exception as exc:
            log.warning('PCM load failed for track %s: %s', track_no, exc)

        if pcm is not None and log_entry is not None:
            crc, peak = analyze_pcm_for_log(pcm)
            if crc:
                log_entry.copy_crc = crc
            if peak is not None:
                log_entry.peak_percent = peak

        if ar_verifier is not None:
            if pcm is not None:
                ar = ar_verifier.verify_pcm(pcm, track_no)
            else:
                ar = ar_verifier.verify_wav(wav_path, track_no)
            ar_results.append(ar)
            if log_entry is not None:
                log_entry.accuraterip = ar
            from ready2rip.verify_mark import attach_crc_verified

            attach_crc_verified(ar, log_entry.crc_verified if log_entry is not None else None)
            report(
                track_no,
                RipState.VERIFYING,
                index=idx,
                sub=0.85,
                message=ar.message,
                verify_result=ar,
            )
