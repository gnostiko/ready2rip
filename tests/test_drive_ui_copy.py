# SPDX-License-Identifier: GPL-3.0-or-later
"""User-facing drive copy must not expose raw /dev/sr0 paths."""

from __future__ import annotations

from pathlib import Path

from ready2rip.disc.drive_status import DriveTrayState, empty_tray_copy, query_drive_status

ROOT = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip'


def test_empty_tray_copy_has_no_device_path() -> None:
    for state in (
        DriveTrayState.TRAY_OPEN,
        DriveTrayState.NO_DISC,
        DriveTrayState.MISSING,
    ):
        title, description = empty_tray_copy(state)
        blob = f'{title}\n{description}'
        assert '/dev/sr0' not in blob
        assert '/dev/sr' not in blob


def test_missing_drive_status_message_has_no_path() -> None:
    status = query_drive_status('')
    assert '/dev/sr0' not in (status.message or '')
    assert 'No disc drive connected' in status.message


def test_prefs_setup_and_status_sources_hide_sr0() -> None:
    files = [
        ROOT / 'ui' / 'prefs_drive.py',
        ROOT / 'setup_dialog.py',
        ROOT / 'disc' / 'drive_status.py',
        ROOT / 'ui' / 'window_drive.py',
        ROOT / 'ui' / 'prefs_sync.py',
    ]
    for path in files:
        text = path.read_text(encoding='utf-8')
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith('#') or stripped.startswith('def ') or 'default:' in stripped:
                continue
            if "= '/dev/sr0'" in stripped:
                continue
            assert '/dev/sr0' not in stripped, f'{path}: {stripped}'
    setup = (ROOT / 'setup_dialog.py').read_text(encoding='utf-8')
    assert 'Insert a popular store-bought audio CD to calibrate your drive.' in setup
    controller = (ROOT / 'ui' / 'prefs_controller.py').read_text(encoding='utf-8')
    assert 'Disc Drive' in controller
    assert 'No disc drive connected' in controller
    assert 'Not detected yet' in (ROOT / 'drive_profiles.py').read_text(encoding='utf-8')
    assert 'Check with another CD' in (ROOT / 'drive_profiles.py').read_text(encoding='utf-8')
