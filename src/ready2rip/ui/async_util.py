# SPDX-License-Identifier: GPL-3.0-or-later
"""Background-thread helpers that deliver results on the GTK main loop."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any, TypeVar

from gi.repository import GLib

log = logging.getLogger(__name__)

T = TypeVar('T')


class BackgroundDoneSkipped(Exception):
    """Raised by *work* to skip *on_done* without logging an error."""


def run_in_background(
    work: Callable[[], T],
    on_done: Callable[[T], None],
    *,
    name: str,
    is_current: Callable[[], bool] | None = None,
    owner: Any = None,
) -> threading.Thread:
    """Run *work* on a daemon thread; deliver *on_done(result)* via GLib.idle_add.

    Catches/logs unexpected exceptions from *work*. Skips *on_done* when
    *is_current()* is false or the widget/window is closed (if detectable).
    *owner* defaults to ``on_done.__self__``; pass the window when *on_done*
    is a nested closure. Raise :class:`BackgroundDoneSkipped` from *work* to
    skip *on_done* silently.
    """

    def runner() -> None:
        try:
            result = work()
        except BackgroundDoneSkipped:
            return
        except Exception:
            log.exception('Background task %s failed', name)
            return

        def deliver() -> bool:
            if not _should_deliver(on_done, is_current, owner):
                return GLib.SOURCE_REMOVE
            try:
                on_done(result)
            except Exception:
                log.exception('Background task %s on_done failed', name)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(deliver)

    thread = threading.Thread(target=runner, daemon=True, name=name)
    thread.start()
    return thread


def _should_deliver(
    on_done: Callable[..., object],
    is_current: Callable[[], bool] | None,
    owner: Any = None,
) -> bool:
    if is_current is not None and not is_current():
        return False
    if owner is None:
        owner = getattr(on_done, '__self__', None)
    return owner is None or not getattr(owner, '_closed', False)
