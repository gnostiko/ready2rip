# SPDX-License-Identifier: GPL-3.0-or-later
"""Window collaborator modules must resolve every LOAD_GLOBAL via explicit imports."""

from __future__ import annotations

import builtins
import dis
import types

import pytest

gi = pytest.importorskip('gi')
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from ready2rip.ui.window_drive import DriveMonitor
from ready2rip.ui.window_metadata import MetadataActions
from ready2rip.ui.window_rip import RipActions

_COLLABORATORS = (RipActions, DriveMonitor, MetadataActions)


def _all_codes(code: types.CodeType) -> list[types.CodeType]:
    out = [code]
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            out.extend(_all_codes(const))
    return out


def _missing_load_globals(cls: type) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for name, obj in vars(cls).items():
        if isinstance(obj, (staticmethod, classmethod)):
            func = obj.__func__
        elif isinstance(obj, types.FunctionType):
            func = obj
        else:
            continue
        for code in _all_codes(func.__code__):
            for instr in dis.get_instructions(code):
                if instr.opname != 'LOAD_GLOBAL':
                    continue
                gname = instr.argval
                if gname in ('None', 'True', 'False'):
                    continue
                if gname in func.__globals__ or hasattr(builtins, gname):
                    continue
                if gname in vars(cls) or gname == cls.__name__:
                    continue
                found.append((name, gname))
    return found


def test_window_collaborators_have_no_missing_globals() -> None:
    problems = []
    for cls in _COLLABORATORS:
        for method, gname in _missing_load_globals(cls):
            problems.append(f'{cls.__name__}.{method} → {gname}')
    assert problems == []
