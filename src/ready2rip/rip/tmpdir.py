# SPDX-License-Identifier: GPL-3.0-or-later
"""Scratch directories for dual-pass WAVs (prefer output/cache over /tmp)."""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger(__name__)


def _try_mkdir(path: Path) -> Path | None:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / '.ready2rip-write-test'
        probe.write_bytes(b'')
        probe.unlink(missing_ok=True)
        return path
    except OSError as exc:
        log.debug('Scratch dir unusable %s: %s', path, exc)
        return None


def preferred_scratch_parent(output_directory: Path | None) -> Path:
    """Best parent for rip scratch (output album root, then XDG cache)."""
    if output_directory is not None:
        out = Path(output_directory).expanduser()
        candidate = _try_mkdir(out / '.ready2rip-tmp')
        if candidate is not None:
            return candidate
        parent = _try_mkdir(out)
        if parent is not None:
            nested = _try_mkdir(parent / '.ready2rip-tmp')
            if nested is not None:
                return nested
    xdg = os.environ.get('XDG_CACHE_HOME', '').strip()
    cache_root = Path(xdg) if xdg else Path.home() / '.cache'
    cached = _try_mkdir(cache_root / 'ready2rip' / 'tmp')
    if cached is not None:
        return cached
    return Path(tempfile.gettempdir())


def _scratch_search_parents(output_directory: Path | None) -> list[Path]:
    """Existing scratch parents that may hold orphaned ``ready2rip-*`` dirs."""
    parents: list[Path] = []
    if output_directory is not None:
        out = Path(output_directory).expanduser()
        parents.append(out / '.ready2rip-tmp')
    xdg = os.environ.get('XDG_CACHE_HOME', '').strip()
    cache_root = Path(xdg) if xdg else Path.home() / '.cache'
    parents.append(cache_root / 'ready2rip' / 'tmp')
    parents.append(Path(tempfile.gettempdir()))
    seen: set[Path] = set()
    found: list[Path] = []
    for parent in parents:
        try:
            key = parent.resolve()
        except OSError:
            key = parent
        if key in seen or not parent.is_dir():
            continue
        seen.add(key)
        found.append(parent)
    return found


def sweep_orphaned_scratch(
    output_directory: Path | None = None,
    *,
    max_age_s: float = 0.0,
) -> int:
    """Remove leftover ``ready2rip-*`` scratch dirs from a previous crash.

    *max_age_s* of 0 removes every matching directory (safe at startup, when
    no rip is running). A positive age skips directories still being written.
    """
    removed = 0
    now = time.time()
    for parent in _scratch_search_parents(output_directory):
        try:
            children = list(parent.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.name.startswith('ready2rip-') or not child.is_dir():
                continue
            if max_age_s > 0:
                try:
                    age = now - child.stat().st_mtime
                except OSError:
                    continue
                if age < max_age_s:
                    continue
            shutil.rmtree(child, ignore_errors=True)
            if not child.exists():
                removed += 1
        if parent.name == '.ready2rip-tmp':
            try:
                if parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
            except OSError:
                pass
    return removed


@contextmanager
def rip_scratch_dir(output_directory: Path | None = None) -> Iterator[Path]:
    """Temporary directory for extract/encode intermediates; cleaned on exit."""
    parent = preferred_scratch_parent(output_directory)
    tmp = Path(tempfile.mkdtemp(prefix='ready2rip-', dir=str(parent)))
    try:
        yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        # Drop empty .ready2rip-tmp under the output tree.
        try:
            if parent.name == '.ready2rip-tmp' and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass
