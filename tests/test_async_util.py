# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for UI background-thread helper."""

from __future__ import annotations

import threading
from unittest.mock import patch

import pytest

gi = pytest.importorskip('gi')
gi.require_version('GLib', '2.0')
from gi.repository import GLib

from ready2rip.ui.async_util import BackgroundDoneSkipped, run_in_background


def _sync_idle_add(cb, *args):
    """Invoke idle callbacks immediately (tests are not on a GLib loop)."""
    result = cb(*args)
    assert result in (GLib.SOURCE_REMOVE, False, None)
    return 0


def test_run_in_background_delivers_result() -> None:
    done = threading.Event()
    results: list[int] = []

    def work() -> int:
        return 42

    def on_done(value: int) -> None:
        results.append(value)
        done.set()

    with patch('ready2rip.ui.async_util.GLib.idle_add', side_effect=_sync_idle_add):
        run_in_background(work, on_done, name='test-bg')
        assert done.wait(timeout=2.0)

    assert results == [42]


def test_run_in_background_skips_when_not_current() -> None:
    called = threading.Event()
    idle_ran = threading.Event()

    def work() -> str:
        return 'x'

    def on_done(_value: str) -> None:
        called.set()

    def fake_idle_add(cb, *args):
        cb(*args)
        idle_ran.set()
        return 0

    with patch('ready2rip.ui.async_util.GLib.idle_add', side_effect=fake_idle_add):
        run_in_background(work, on_done, name='test-stale', is_current=lambda: False)
        assert idle_ran.wait(timeout=2.0)

    assert not called.is_set()


def test_run_in_background_skip_exception() -> None:
    called = threading.Event()
    finished = threading.Event()

    def work() -> str:
        finished.set()
        raise BackgroundDoneSkipped

    def on_done(_value: str) -> None:
        called.set()

    with patch('ready2rip.ui.async_util.GLib.idle_add') as idle:
        run_in_background(work, on_done, name='test-skip')
        assert finished.wait(timeout=2.0)
        threading.Event().wait(0.05)

    idle.assert_not_called()
    assert not called.is_set()


def test_run_in_background_skips_closed_owner() -> None:
    class Owner:
        _closed = True

        def on_done(self, _value: str) -> None:
            raise AssertionError('should not run')

    owner = Owner()
    idle_ran = threading.Event()

    def fake_idle_add(cb, *args):
        cb(*args)
        idle_ran.set()
        return 0

    with patch('ready2rip.ui.async_util.GLib.idle_add', side_effect=fake_idle_add):
        run_in_background(lambda: 'x', owner.on_done, name='test-closed')
        assert idle_ran.wait(timeout=2.0)


def test_run_in_background_skips_closed_owner_for_nested_callback() -> None:
    class Owner:
        _closed = True

    owner = Owner()
    called = threading.Event()
    idle_ran = threading.Event()

    def on_done(_value: str) -> None:
        called.set()

    def fake_idle_add(cb, *args):
        cb(*args)
        idle_ran.set()
        return 0

    with patch('ready2rip.ui.async_util.GLib.idle_add', side_effect=fake_idle_add):
        thread = run_in_background(lambda: 'x', on_done, name='test-nested-closed', owner=owner)
        assert idle_ran.wait(timeout=2.0)
        thread.join(timeout=2.0)

    assert not called.is_set()
