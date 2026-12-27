# SPDX-License-Identifier: GPL-3.0-or-later
"""Best-effort rip status via the XDG Background portal.

``org.freedesktop.portal.Background.SetStatus`` shows a short message in
GNOME Quick Settings while the app is in the background. Calls no-op when
the session bus or portal is missing, including host and headless runs.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

PORTAL_BUS = 'org.freedesktop.portal.Desktop'
PORTAL_PATH = '/org/freedesktop/portal/desktop'
PORTAL_INTERFACE = 'org.freedesktop.portal.Background'
STATUS_LIMIT = 96
_MIN_INTERVAL_S = 0.5

EmitFn = Callable[[str], None]
ClockFn = Callable[[], float]


def sanitize_status_message(message: str) -> str:
    """Single-line status, truncated to the portal's 96-character limit."""
    text = ' '.join((message or '').split())
    if len(text) <= STATUS_LIMIT:
        return text
    return text[:STATUS_LIMIT]


def rip_status_message(track: int, total: int, fraction: float) -> str:
    """Short Quick Settings status for an active rip."""
    try:
        pct = round(max(0.0, min(1.0, float(fraction))) * 100)
    except (TypeError, ValueError):
        pct = 0
    track_n = int(track or 0)
    total_n = int(total or 0)
    if track_n > 0 and total_n > 0:
        text = f'Ripping track {track_n} of {total_n} ({pct}%)'
    else:
        text = f'Ripping ({pct}%)'
    return sanitize_status_message(text)


def emit_background_status(message: str) -> None:
    """Call Background.SetStatus. Never raises."""
    if not Path('/.flatpak-info').is_file():
        return
    text = sanitize_status_message(message)
    try:
        import gi

        gi.require_version('Gio', '2.0')
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        if bus is None:
            return
        options = {'message': GLib.Variant('s', text)}
        try:
            bus.call_sync(
                PORTAL_BUS,
                PORTAL_PATH,
                PORTAL_INTERFACE,
                'SetStatus',
                GLib.Variant('(a{sv})', (options,)),
                None,
                Gio.DBusCallFlags.NONE,
                250,
                None,
            )
        except Exception:
            # Some portals still expect the parent-window argument.
            bus.call_sync(
                PORTAL_BUS,
                PORTAL_PATH,
                PORTAL_INTERFACE,
                'SetStatus',
                GLib.Variant('(sa{sv})', ('', options)),
                None,
                Gio.DBusCallFlags.NONE,
                250,
                None,
            )
    except Exception:
        log.debug('Background portal status skipped', exc_info=True)


class BackgroundStatus:
    """Throttle portal status updates and clear them when a rip ends."""

    def __init__(
        self,
        emit: EmitFn | None = None,
        clock: ClockFn | None = None,
        *,
        min_interval: float = _MIN_INTERVAL_S,
    ) -> None:
        self._emit = emit or emit_background_status
        self._clock = clock or time.monotonic
        self._min_interval = max(0.0, float(min_interval))
        self._last_message = ''
        self._last_track = 0
        self._last_emit_at = 0.0
        self._active = False

    def update(self, track: int, total: int, fraction: float) -> None:
        message = rip_status_message(track, total, fraction)
        now = self._clock()
        track_changed = int(track or 0) != self._last_track
        if self._active and not track_changed and message == self._last_message:
            return
        if self._active and not track_changed and (now - self._last_emit_at) < self._min_interval:
            return
        self._send(message)
        self._active = True
        self._last_message = message
        self._last_track = int(track or 0)
        self._last_emit_at = now

    def clear(self) -> None:
        self._send('')
        self._active = False
        self._last_message = ''
        self._last_track = 0

    def _send(self, message: str) -> None:
        try:
            self._emit(sanitize_status_message(message) if message else '')
        except Exception:
            log.debug('Background status emitter failed', exc_info=True)
