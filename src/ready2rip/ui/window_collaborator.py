# SPDX-License-Identifier: GPL-3.0-or-later
"""Window collaborator forwarding for Ready2RipWindow composition."""

from __future__ import annotations

from typing import Any


def host_widget(obj: Any) -> Any:
    """Return the window when *obj* is a collaborator, otherwise *obj* itself."""
    return getattr(obj, 'window', obj)


class WindowCollaborator:
    """Hold a window and forward attribute access that the window owns."""

    def __init__(self, window: Any) -> None:
        object.__setattr__(self, 'window', window)

    def __getattribute__(self, name: str) -> Any:
        if name != 'window' and not name.startswith('__'):
            try:
                window = object.__getattribute__(self, 'window')
            except AttributeError:
                window = None
            if window is not None and (name in window.__dict__ or name in type(window).__dict__):
                return getattr(window, name)
        return object.__getattribute__(self, name)

    def __getattr__(self, name: str) -> Any:
        window = object.__getattribute__(self, 'window')
        if name in window.__dict__:
            return window.__dict__[name]
        return getattr(window, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name == 'window':
            object.__setattr__(self, name, value)
            return
        setattr(self.window, name, value)
