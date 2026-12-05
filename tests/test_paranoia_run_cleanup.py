# SPDX-License-Identifier: GPL-3.0-or-later
"""cd-paranoia child processes are always reaped and their pipes closed."""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

from ready2rip.rip.paranoia_run import run_paranoia_streaming

_SLEEPER = [sys.executable, '-c', 'import time; time.sleep(30)']


def _run(is_cancelled):
    seen: list[subprocess.Popen] = []
    gone: list[subprocess.Popen] = []
    started = time.monotonic()
    try:
        run_paranoia_streaming(
            _SLEEPER,
            what='sleeper',
            is_cancelled=is_cancelled,
            register_proc=seen.append,
            unregister_proc=gone.append,
        )
    finally:
        elapsed = time.monotonic() - started
    return seen, gone, elapsed


def test_cancel_reaps_child_and_closes_pipe() -> None:
    calls = {'n': 0}

    def is_cancelled() -> bool:
        calls['n'] += 1
        return calls['n'] > 2

    seen, gone, elapsed = _run(is_cancelled)
    assert len(seen) == 1 and gone == seen
    proc = seen[0]
    assert proc.returncode is not None
    assert proc.stderr is not None and proc.stderr.closed
    assert elapsed < 10


def test_unexpected_error_kills_child() -> None:
    calls = {'n': 0}

    def is_cancelled() -> bool:
        calls['n'] += 1
        if calls['n'] > 2:
            raise RuntimeError('boom')
        return False

    seen: list[subprocess.Popen] = []
    with pytest.raises(RuntimeError, match='boom'):
        run_paranoia_streaming(
            _SLEEPER,
            what='sleeper',
            is_cancelled=is_cancelled,
            register_proc=seen.append,
        )
    proc = seen[0]
    assert proc.returncode is not None
    assert proc.stderr is not None and proc.stderr.closed
