# SPDX-License-Identifier: GPL-3.0-or-later
"""About debug report and Background portal rip status."""

from __future__ import annotations

import pytest

from ready2rip.debug_info import collect_debug_info, format_debug_info
from ready2rip.ui.background_status import (
    STATUS_LIMIT,
    BackgroundStatus,
    emit_background_status,
    rip_status_message,
    sanitize_status_message,
)


def test_format_debug_info_lists_runtime_tools_and_drive() -> None:
    text = format_debug_info(
        app_version='0.6.6',
        python_version='3.14.0',
        gtk_version='4.24.2',
        adw_version='1.10.0',
        runtime='Host',
        tools={
            'cdparanoia': 'cdparanoia III release 10.2',
            'ffmpeg': 'ffmpeg version 9',
            'flac': 'flac 1.5.0',
        },
        device='/dev/sr0',
        model='PIONEER BD-RW BDR-209D',
        sample_offset=667,
    )
    assert 'Ready to Rip 0.6.6' in text
    assert 'Python 3.14.0' in text
    assert 'GTK 4.24.2' in text
    assert 'Libadwaita 1.10.0' in text
    assert 'Runtime: Host' in text
    assert 'cdparanoia: cdparanoia III release 10.2' in text
    assert 'ffmpeg: ffmpeg version 9' in text
    assert 'flac: flac 1.5.0' in text
    assert 'Drive: /dev/sr0' in text
    assert 'Drive model: PIONEER BD-RW BDR-209D' in text
    assert 'Sample offset: 667' in text
    assert '/home/' not in text
    assert 'serial' not in text.lower()


def test_collect_debug_info_is_safe_without_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('ready2rip.debug_info.find_cdparanoia', lambda: None)
    monkeypatch.setattr('ready2rip.debug_info._which', lambda _name: None)
    monkeypatch.setattr('ready2rip.debug_info._drive_model', lambda _device: 'unknown')
    text = collect_debug_info()
    assert text.startswith('Ready to Rip ')
    assert 'cdparanoia: not found' in text
    assert 'ffmpeg: not found' in text
    assert 'flac: not found' in text
    assert 'Runtime: ' in text


def test_about_dialog_sets_debug_info() -> None:
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[1] / 'src' / 'ready2rip' / 'application.py'
    ).read_text(encoding='utf-8')
    assert 'about.set_debug_info(' in source
    assert "about.set_debug_info_filename('ready2rip-debug.txt')" in source


def test_status_message_matches_rip_progress_and_truncates() -> None:
    assert rip_status_message(4, 18, 0.32) == 'Ripping track 4 of 18 (32%)'
    long = 'Ripping ' + ('track ' * 40)
    clipped = sanitize_status_message(long)
    assert len(clipped) == STATUS_LIMIT
    assert '\n' not in sanitize_status_message('Ripping\ntrack 1')
    assert sanitize_status_message('Ripping\ntrack 1') == 'Ripping track 1'


def test_background_status_throttles_and_clears() -> None:
    sent: list[str] = []
    now = {'t': 1.0}
    helper = BackgroundStatus(
        emit=sent.append,
        clock=lambda: now['t'],
        min_interval=0.5,
    )
    helper.update(1, 18, 0.01)
    helper.update(1, 18, 0.04)
    assert sent == ['Ripping track 1 of 18 (1%)']

    helper.update(2, 18, 0.10)
    assert sent[-1] == 'Ripping track 2 of 18 (10%)'

    now['t'] = 1.6
    helper.update(2, 18, 0.20)
    assert sent[-1] == 'Ripping track 2 of 18 (20%)'

    helper.clear()
    assert sent[-1] == ''


def test_background_status_noops_when_emit_fails() -> None:
    def boom(_message: str) -> None:
        raise RuntimeError('no session bus')

    helper = BackgroundStatus(emit=boom, clock=lambda: 1.0, min_interval=0.0)
    helper.update(4, 18, 0.32)
    helper.clear()


def test_background_portal_emit_noops_without_dbus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('ready2rip.ui.background_status.Path.is_file', lambda self: True)
    gi = pytest.importorskip('gi')
    gi.require_version('Gio', '2.0')
    from gi.repository import Gio

    def fail(*_args, **_kwargs):
        raise OSError('session bus unavailable')

    monkeypatch.setattr(Gio, 'bus_get_sync', fail)
    emit_background_status('Ripping track 4 of 18 (32%)')


def test_background_portal_emit_skips_host_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    called = {'bus': False}

    def mark(*_args, **_kwargs):
        called['bus'] = True
        raise AssertionError('host runtime must not call the portal')

    monkeypatch.setattr('ready2rip.ui.background_status.Path.is_file', lambda self: False)
    gi = pytest.importorskip('gi')
    gi.require_version('Gio', '2.0')
    from gi.repository import Gio

    monkeypatch.setattr(Gio, 'bus_get_sync', mark)
    emit_background_status('Ripping track 4 of 18 (32%)')
    assert called['bus'] is False
