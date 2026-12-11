# SPDX-License-Identifier: GPL-3.0-or-later
"""One steady status line while a background encode overlaps the next track (gi-free)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

SEPARATOR = ' · '


def compose_status(
    drive: str, drive_track: int | None, encode: str, encode_track: int | None
) -> str:
    """Join the drive-side status with the background encode status.

    While the encode belongs to an earlier track, both are shown on one line
    ("Testing track 3 · Encoding track 2 to FLAC…"). Once the drive side has
    moved on to that same track's encode ("Finishing encode for track 2…"),
    only the drive-side line is kept so the two never alternate.
    """
    if not encode:
        return drive
    if not drive:
        return encode
    if drive_track is not None and encode_track is not None and drive_track == encode_track:
        return drive
    head = drive[:-1] if drive.endswith('…') else drive
    return f'{head}{SEPARATOR}{encode}'


class OverlapStatus:
    """Wrap the track ``report`` callback so overlapping stages share one line.

    The per-track pipeline encodes track N on a worker thread while the drive
    thread extracts track N+1. Both post to the same status label, so without
    this the label flips between "Encoding track N…" and "Testing track N+1…"
    several times a second. Drive-side updates remember their text; background
    encode heartbeats (:meth:`background`) are merged into it instead of
    replacing it. Fractions, states, and verify results pass through unchanged.
    """

    def __init__(self, report: Callable[..., None]) -> None:
        self._report = report
        self._lock = threading.Lock()
        self._drive_message = ''
        self._drive_track: int | None = None
        self._encode_message = ''
        self._encode_track: int | None = None
        self._encode_active = False

    def __call__(self, track_number: int, state: Any, **kwargs: Any) -> None:
        """Drive-thread (or post-rip) update: remember it, then forward."""
        message = kwargs.get('message') or ''
        with self._lock:
            if message:
                self._drive_message = message
                self._drive_track = int(track_number)
            if message and self._encode_active:
                kwargs['message'] = compose_status(
                    message,
                    self._drive_track,
                    self._encode_message,
                    self._encode_track,
                )
        self._report(track_number, state, **kwargs)

    def background(self, track_number: int, state: Any, **kwargs: Any) -> None:
        """Heartbeat from the background encoder for *track_number*."""
        message = kwargs.get('message') or ''
        with self._lock:
            self._encode_active = True
            self._encode_track = int(track_number)
            if message:
                self._encode_message = message
            kwargs['message'] = compose_status(
                self._drive_message,
                self._drive_track,
                self._encode_message,
                self._encode_track,
            )
        self._report(track_number, state, **kwargs)

    def encode_started(self, track_number: int, message: str) -> None:
        """Background encode of *track_number* was queued with status *message*."""
        with self._lock:
            self._encode_active = True
            self._encode_track = int(track_number)
            self._encode_message = message

    def encode_finished(self, track_number: int) -> None:
        """Background encode of *track_number* ended; drop it from the line."""
        with self._lock:
            if self._encode_track is not None and self._encode_track != int(track_number):
                return
            self._encode_active = False
            self._encode_message = ''
            self._encode_track = None
