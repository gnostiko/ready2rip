# SPDX-License-Identifier: GPL-3.0-or-later
"""PCM CRC and peak analysis for rip logs."""

from __future__ import annotations

import array
import sys
import wave
import zlib
from pathlib import Path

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
