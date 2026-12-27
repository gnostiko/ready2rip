# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for optical eject retry / ioctl fallback."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from ready2rip.disc.drive_status import (
    _CDROM_LOCKDOOR,
    _is_retryable_eject_error,
    eject_drive,
    locked_tray,
    set_tray_lock,
)


def test_retryable_eject_error_detects_busy() -> None:
    assert _is_retryable_eject_error('Device or resource busy')
    assert _is_retryable_eject_error('drive not ready')
    assert not _is_retryable_eject_error('Permission denied')


def test_eject_falls_back_to_ioctl_when_cli_fails_with_stderr() -> None:
    """CLI eject used to return early on any stderr and skip ioctl."""
    failed = MagicMock(returncode=1, stderr='Device or resource busy\n', stdout='')
    with (
        patch('ready2rip.disc.drive_status.shutil.which', return_value='/usr/bin/eject'),
        patch('ready2rip.disc.drive_status.run_tool', return_value=failed),
        patch('ready2rip.disc.drive_status.os.open', return_value=7),
        patch('ready2rip.disc.drive_status.os.close'),
        patch('fcntl.ioctl') as ioctl,
        patch('ready2rip.disc.drive_status.time.sleep'),
    ):
        ok, message = eject_drive('/dev/sr0', attempts=1, delay_s=0)
    assert ok
    assert 'ioctl' in message
    ioctl.assert_called_once()


def test_eject_retries_then_succeeds_via_cli() -> None:
    busy = MagicMock(returncode=1, stderr='Device or resource busy', stdout='')
    good = MagicMock(returncode=0, stderr='', stdout='')
    ioctl_err = OSError('Device or resource busy')

    with (
        patch('ready2rip.disc.drive_status.shutil.which', return_value='/usr/bin/eject'),
        patch(
            'ready2rip.disc.drive_status.run_tool',
            side_effect=[busy, good],
        ) as run,
        patch('ready2rip.disc.drive_status.os.open', return_value=7),
        patch('ready2rip.disc.drive_status.os.close'),
        patch('fcntl.ioctl', side_effect=ioctl_err),
        patch('ready2rip.disc.drive_status.time.sleep') as sleep,
    ):
        ok, message = eject_drive('/dev/sr0', attempts=3, delay_s=0.5)

    assert ok
    assert 'ioctl' not in message
    assert run.call_count == 2
    sleep.assert_called()


def test_set_tray_lock_passes_lockdoor_flag() -> None:
    with (
        patch('ready2rip.disc.drive_status.os.open', return_value=11),
        patch('ready2rip.disc.drive_status.os.close'),
        patch('fcntl.ioctl') as ioctl,
    ):
        assert set_tray_lock('/dev/sr0', True) is True
        assert set_tray_lock('/dev/sr0', False) is True
    assert ioctl.call_args_list[0].args == (11, _CDROM_LOCKDOOR, 1)
    assert ioctl.call_args_list[1].args == (11, _CDROM_LOCKDOOR, 0)


def test_set_tray_lock_tolerates_oserror() -> None:
    with (
        patch('ready2rip.disc.drive_status.os.open', return_value=11),
        patch('ready2rip.disc.drive_status.os.close'),
        patch('fcntl.ioctl', side_effect=OSError('Operation not permitted')),
    ):
        assert set_tray_lock('/dev/sr0', True) is False


def test_set_tray_lock_missing_device() -> None:
    with patch('ready2rip.disc.drive_status.os.open', side_effect=OSError('No such device')):
        assert set_tray_lock('/dev/sr0', True) is False


def test_locked_tray_locks_then_unlocks() -> None:
    calls: list[bool] = []

    def fake_lock(device: str, locked: bool) -> bool:
        assert device == '/dev/sr0'
        calls.append(locked)
        return True

    with (
        patch('ready2rip.disc.drive_status.set_tray_lock', side_effect=fake_lock),
        locked_tray('/dev/sr0'),
    ):
        assert calls == [True]
    assert calls == [True, False]


def test_locked_tray_unlocks_on_exception() -> None:
    calls: list[bool] = []

    def fake_lock(device: str, locked: bool) -> bool:
        calls.append(locked)
        return True

    with patch('ready2rip.disc.drive_status.set_tray_lock', side_effect=fake_lock):
        try:
            with locked_tray('/dev/sr0'):
                raise RuntimeError('rip failed')
        except RuntimeError:
            pass
    assert calls == [True, False]


def test_locked_tray_continues_when_ioctl_fails() -> None:
    entered = {'ok': False}
    with (
        patch('ready2rip.disc.drive_status.os.open', return_value=11),
        patch('ready2rip.disc.drive_status.os.close'),
        patch('fcntl.ioctl', side_effect=OSError('Operation not permitted')) as ioctl,
        locked_tray('/dev/sr0'),
    ):
        entered['ok'] = True
    assert entered['ok'] is True
    assert ioctl.call_count == 2
    assert ioctl.call_args_list[0].args[2] == 1
    assert ioctl.call_args_list[1].args[2] == 0
