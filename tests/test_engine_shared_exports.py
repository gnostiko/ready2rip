# SPDX-License-Identifier: GPL-3.0-or-later
"""Rip collaborator modules must resolve every LOAD_GLOBAL via explicit imports."""

from __future__ import annotations

import builtins
import dis
import types

from ready2rip.rip.engine_copy_image import ImageExtractor
from ready2rip.rip.engine_encode import Encoder
from ready2rip.rip.engine_paranoia import ParanoiaRunner
from ready2rip.rip.engine_verify import Verifier
from ready2rip.rip.extract_htoa import HtoaExtractor
from ready2rip.rip.extract_runner import ExtractRunner
from ready2rip.rip.extract_tracks import TrackPass

_COLLABORATORS = (
    HtoaExtractor,
    TrackPass,
    ExtractRunner,
    ParanoiaRunner,
    ImageExtractor,
    Encoder,
    Verifier,
)


def _all_codes(code: types.CodeType) -> list[types.CodeType]:
    out = [code]
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            out.extend(_all_codes(const))
    return out


def _missing_load_globals(cls: type) -> list[tuple[str, str]]:
    """Return ``(method, global_name)`` for LOAD_GLOBAL names not in scope."""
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


def test_engine_collaborators_have_no_missing_globals() -> None:
    problems = []
    for cls in _COLLABORATORS:
        for method, gname in _missing_load_globals(cls):
            problems.append(f'{cls.__name__}.{method} → {gname}')
    assert problems == []


def test_encoder_imports_tempfile_for_atomic_temps() -> None:
    assert 'tempfile' in Encoder._encode.__globals__


def test_extract_runner_has_secure_min_wav_ratio_default() -> None:
    assert 'SECURE_MIN_WAV_RATIO' in ExtractRunner._rip_track.__globals__
