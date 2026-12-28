# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared RipEngine state and collaborator forwarding."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ready2rip.tags.writer import TagWriter

if TYPE_CHECKING:
    from ready2rip.rip.engine_types import _PendingEncode

# Engine attribute → EngineState field. Collaborators read and write these
# through the shared state object rather than keeping a private copy.
_STATE_FIELDS = {
    '_cancelled': 'cancelled',
    '_proc_lock': 'proc_lock',
    '_procs': 'procs',
    '_encode_pending': 'encode_pending',
    '_tags': 'tags',
    '_claimed_outputs': 'claimed_outputs',
    '_dest_memo': 'dest_memo',
}


class EngineState:
    """Cancel flag, child processes, tag writer, and destination memo."""

    def __init__(self) -> None:
        self.cancelled = False
        self.proc_lock = threading.Lock()
        self.procs: set[subprocess.Popen] = set()
        self.encode_pending: _PendingEncode | None = None
        self.tags = TagWriter()
        self.claimed_outputs: set[Path] = set()
        self.dest_memo: dict[tuple[int, str, str, bool], list] = {}


def collaborator_owns(obj: object, name: str) -> bool:
    """True when *name* is defined on *obj*'s class, ignoring forwarders."""
    typ = obj if isinstance(obj, type) else type(obj)
    return any(name in cls.__dict__ for cls in typ.__mro__)


class EngineCollaborator:
    """Base for rip collaborators that share one engine and one state object."""

    def __init__(self, engine: Any, state: EngineState) -> None:
        object.__setattr__(self, 'engine', engine)
        object.__setattr__(self, 'state', state)

    def __getattribute__(self, name: str) -> Any:
        if name not in {'engine', 'state'} and not name.startswith('__'):
            try:
                engine = object.__getattribute__(self, 'engine')
            except AttributeError:
                engine = None
            # Honor monkeypatches installed on the engine instance.
            if engine is not None and (name in engine.__dict__ or name in type(engine).__dict__):
                return getattr(engine, name)
        return object.__getattribute__(self, name)

    def __getattr__(self, name: str) -> Any:
        field = _STATE_FIELDS.get(name)
        if field is not None:
            return getattr(self.state, field)
        engine = object.__getattribute__(self, 'engine')
        if name in engine.__dict__:
            return engine.__dict__[name]
        return getattr(engine, name)

    def __setattr__(self, name: str, value: Any) -> None:
        field = _STATE_FIELDS.get(name)
        if field is not None:
            setattr(self.state, field, value)
            return
        object.__setattr__(self, name, value)
