# SPDX-License-Identifier: GPL-3.0-or-later
"""Best-effort dock progress via ``com.canonical.Unity.LauncherEntry``.

GNOME docks that understand the Unity launcher protocol read ``Update``
signals for ``application://<desktop-id>.desktop``. Emission is optional:
missing session D-Bus, headless runs, and tests all no-op.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

log = logging.getLogger(__name__)

LAUNCHER_APP_URI = 'application://io.github.gnostiko.ready2rip.desktop'
LAUNCHER_OBJECT_PATH = '/com/canonical/unity/launcherentry/ready2rip'
LAUNCHER_INTERFACE = 'com.canonical.Unity.LauncherEntry'

# Dock badges do not need every banner tick.
_MIN_INTERVAL_S = 0.35
_MIN_DELTA = 0.01

EmitFn = Callable[[float, bool], None]
ClockFn = Callable[[], float]


def emit_launcher_update(progress: float, visible: bool) -> None:
    """Send one LauncherEntry Update. Never raises."""
    try:
        import gi

        gi.require_version('Gio', '2.0')
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        if bus is None:
            return
        props = {
            'progress': GLib.Variant('d', max(0.0, min(1.0, float(progress)))),
            'progress-visible': GLib.Variant('b', bool(visible)),
        }
        bus.emit_signal(
            None,
            LAUNCHER_OBJECT_PATH,
            LAUNCHER_INTERFACE,
            'Update',
            GLib.Variant('(sa{sv})', (LAUNCHER_APP_URI, props)),
        )
    except Exception:
        log.debug('Launcher progress update skipped', exc_info=True)


class LauncherProgress:
    """Throttle dock progress updates and hide the bar when a rip ends."""

    def __init__(
        self,
        emit: EmitFn | None = None,
        clock: ClockFn | None = None,
        *,
        min_interval: float = _MIN_INTERVAL_S,
    ) -> None:
        self._emit = emit or emit_launcher_update
        self._clock = clock or time.monotonic
        self._min_interval = max(0.0, float(min_interval))
        self._visible = False
        self._last_progress: float | None = None
        self._last_emit_at = 0.0

    def update(self, fraction: float) -> None:
        """Show *fraction* on the dock, skipping updates that arrive too fast."""
        try:
            progress = max(0.0, min(1.0, float(fraction)))
        except (TypeError, ValueError):
            return
        now = self._clock()
        if self._visible and self._last_progress is not None:
            elapsed = now - self._last_emit_at
            delta = abs(progress - self._last_progress)
            if elapsed < self._min_interval and delta < _MIN_DELTA:
                return
            if elapsed < self._min_interval and progress < 1.0:
                return
        self._send(progress, True)
        self._visible = True
        self._last_progress = progress
        self._last_emit_at = now

    def clear(self) -> None:
        """Hide the dock progress bar."""
        self._send(0.0, False)
        self._visible = False
        self._last_progress = None

    def _send(self, progress: float, visible: bool) -> None:
        try:
            self._emit(progress, visible)
        except Exception:
            log.debug('Launcher progress emitter failed', exc_info=True)
