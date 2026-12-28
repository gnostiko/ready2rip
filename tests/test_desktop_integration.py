# SPDX-License-Identifier: GPL-3.0-or-later
"""Desktop MIME launch, finish notification actions, close guard, dock progress."""

from __future__ import annotations

from pathlib import Path

import pytest

from ready2rip.ui.launcher_progress import (
    LAUNCHER_APP_URI,
    LauncherProgress,
    emit_launcher_update,
)

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src' / 'ready2rip'


def test_desktop_file_lists_audio_cd_mime_and_uri_exec() -> None:
    text = (ROOT / 'data' / 'io.github.gnostiko.ready2rip.desktop.in').read_text(encoding='utf-8')
    assert 'MimeType=x-content/audio-cdda;' in text
    assert 'Exec=ready2rip %u' in text
    assert 'X-GNOME-UsesNotifications=true' in text


def test_application_handles_open_and_notification_actions() -> None:
    text = (SRC / 'application.py').read_text(encoding='utf-8')
    assert 'Gio.ApplicationFlags.HANDLES_OPEN' in text
    assert "self.connect('open', self._on_open)" in text
    assert "self.create_action('present', self._on_present)" in text
    assert "self.create_action('open-last-rip', self._on_open_last_rip)" in text
    assert 'Gtk.FileLauncher' in text
    assert 'cdda://' in text


def test_rip_finished_notification_actions_and_withdrawal() -> None:
    rip = (SRC / 'ui' / 'window_rip.py').read_text(encoding='utf-8')
    assert "notification.set_default_action('app.present')" in rip
    assert "notification.add_button(_('Open Folder'), 'app.open-last-rip')" in rip
    assert 'remember_rip_folder' in rip
    window = (SRC / 'window.py').read_text(encoding='utf-8')
    active = window.split('def _on_is_active_changed', 1)[1].split('def ', 1)[0]
    assert "withdraw_notification('rip-finished')" in active
    assert "connect('notify::is-active', self._on_is_active_changed)" in window


def test_close_while_ripping_asks_before_quit() -> None:
    window = (SRC / 'window.py').read_text(encoding='utf-8')
    close = window.split('def _on_close_request', 1)[1].split('def _setup_settings_dialog', 1)[0]
    dialogs = (SRC / 'ui' / 'dialogs.py').read_text(encoding='utf-8')
    assert 'Adw.AlertDialog' in dialogs
    assert 'present_confirm_dialog' in close
    assert "heading=_('Stop Ripping?')" in close
    assert "body=_('The current rip will be cancelled.')" in close
    assert "('keep', _('Keep Ripping'))" in close
    assert "('stop', _('Stop & Quit'))" in close
    assert "default_response='keep'" in close
    assert "destructive='stop'" in close
    assert 'ResponseAppearance.DESTRUCTIVE' in dialogs
    assert 'self._rip_engine.cancel()' in close
    assert 'self._closed = True' in close
    assert '_cancel_window_sources' in close
    assert 'set_tray_lock' in close
    assert '_join_rip_thread' in close
    assert '_release_suspend_inhibit' in close
    assert 'return True' in close
    # win.close is Ctrl+W; both it and the window × button emit close-request.
    assert "('close', lambda *_: self.close())" in window


def test_launcher_progress_throttles_and_clears() -> None:
    emits: list[tuple[float, bool]] = []
    now = {'t': 10.0}

    helper = LauncherProgress(
        emit=lambda progress, visible: emits.append((progress, visible)),
        clock=lambda: now['t'],
        min_interval=0.5,
    )
    helper.update(0.10)
    helper.update(0.12)
    helper.update(0.40)
    assert emits == [(0.10, True)]

    now['t'] = 10.6
    helper.update(0.40)
    assert emits[-1] == (0.40, True)

    helper.update(1.0)
    assert emits[-1] == (1.0, True)

    helper.clear()
    assert emits[-1] == (0.0, False)
    assert LAUNCHER_APP_URI == 'application://io.github.gnostiko.ready2rip.desktop'


def test_launcher_progress_noops_when_emit_fails() -> None:
    def boom(_progress: float, _visible: bool) -> None:
        raise RuntimeError('no session bus')

    helper = LauncherProgress(emit=boom, clock=lambda: 1.0, min_interval=0.0)
    helper.update(0.5)
    helper.clear()


def test_launcher_progress_emit_is_best_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    gi = pytest.importorskip('gi')
    gi.require_version('Gio', '2.0')
    from gi.repository import Gio

    def fail(*_args, **_kwargs):
        raise OSError('session bus unavailable')

    monkeypatch.setattr(Gio, 'bus_get_sync', fail)
    emit_launcher_update(0.25, True)
