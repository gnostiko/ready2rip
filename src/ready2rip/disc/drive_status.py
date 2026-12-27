# SPDX-License-Identifier: GPL-3.0-or-later
"""Optical drive tray / media status (Linux CDROM ioctls) and eject."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum

from ready2rip.i18n import _
from ready2rip.util import run_tool

log = logging.getLogger(__name__)

# From linux/cdrom.h
_CDROM_DRIVE_STATUS = 0x5326
_CDS_NO_INFO = 0
_CDS_NO_DISC = 1
_CDS_TRAY_OPEN = 2
_CDS_DRIVE_NOT_READY = 3
_CDS_DISC_OK = 4
_CDROMEJECT = 0x5309
_CDROM_LOCKDOOR = 0x5329

# After a rip the kernel / drive may still hold the device briefly.
_EJECT_ATTEMPTS = 6
_EJECT_RETRY_DELAY_S = 0.75


class DriveTrayState(Enum):
    """High-level optical drive / tray state."""

    UNKNOWN = 'unknown'
    TRAY_OPEN = 'tray_open'
    NO_DISC = 'no_disc'
    NOT_READY = 'not_ready'
    DISC_OK = 'disc_ok'
    MISSING = 'missing'  # device node missing / cannot open


@dataclass(frozen=True)
class DriveStatus:
    device: str
    state: DriveTrayState
    message: str = ''

    @property
    def label(self) -> str:
        return {
            DriveTrayState.UNKNOWN: _('Unknown'),
            DriveTrayState.TRAY_OPEN: _('Tray open'),
            DriveTrayState.NO_DISC: _('No disc'),
            DriveTrayState.NOT_READY: _('Drive not ready'),
            DriveTrayState.DISC_OK: _('Disc ready'),
            DriveTrayState.MISSING: _('Drive not found'),
        }.get(self.state, _('Unknown'))


def query_drive_status(device: str = '/dev/sr0') -> DriveStatus:
    """Return tray/media status for *device* via ``CDROM_DRIVE_STATUS``."""
    from ready2rip.util import validate_device_path

    if not device:
        return DriveStatus(
            device=device or '',
            state=DriveTrayState.MISSING,
            message=_('No disc drive connected'),
        )
    try:
        device = validate_device_path(device)
    except ValueError:
        return DriveStatus(
            device=device,
            state=DriveTrayState.MISSING,
            message=_('No disc drive connected'),
        )

    try:
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return DriveStatus(
            device=device,
            state=DriveTrayState.MISSING,
            message=_('Cannot open the disc drive'),
        )

    try:
        import fcntl

        # Third arg must be int for CDROM_DRIVE_STATUS on Linux.
        code = fcntl.ioctl(fd, _CDROM_DRIVE_STATUS, 0)
    except OSError as exc:
        log.debug('CDROM_DRIVE_STATUS failed on %s: %s', device, exc)
        return DriveStatus(
            device=device,
            state=DriveTrayState.UNKNOWN,
            message=_('Could not read the disc drive'),
        )
    finally:
        try:
            os.close(fd)
        except OSError:
            pass

    state = {
        _CDS_NO_INFO: DriveTrayState.UNKNOWN,
        _CDS_NO_DISC: DriveTrayState.NO_DISC,
        _CDS_TRAY_OPEN: DriveTrayState.TRAY_OPEN,
        _CDS_DRIVE_NOT_READY: DriveTrayState.NOT_READY,
        _CDS_DISC_OK: DriveTrayState.DISC_OK,
    }.get(code, DriveTrayState.UNKNOWN)

    return DriveStatus(device=device, state=state, message=state.value)


def _is_retryable_eject_error(message: str) -> bool:
    """True when a short wait is likely to make eject succeed."""
    text = (message or '').casefold()
    needles = (
        'busy',
        'resource temporarily unavailable',
        'device or resource busy',
        'not ready',
        'medium not present',  # transient while settling
        'no medium found',
    )
    return any(n in text for n in needles)


def _eject_via_cli(device: str) -> tuple[bool, str]:
    """Run util-linux ``eject`` when available."""
    eject_bin = shutil.which('eject')
    if not eject_bin:
        return False, ''
    try:
        eject_cmd = [eject_bin, '--', device]
        completed = run_tool(eject_cmd, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if completed.returncode == 0:
        return True, f'Ejected {device}'
    detail = (completed.stderr or completed.stdout or '').strip()
    return False, detail or f'eject exited {completed.returncode}'


def _eject_via_ioctl(device: str) -> tuple[bool, str]:
    """Open the tray with ``CDROMEJECT``."""
    try:
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        return False, str(exc)
    try:
        import fcntl

        fcntl.ioctl(fd, _CDROMEJECT, 0)
        return True, f'Ejected {device} (ioctl)'
    except OSError as exc:
        return False, str(exc)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def set_tray_lock(device: str, locked: bool) -> bool:
    """Lock or unlock the optical tray with ``CDROM_LOCKDOOR``.

    Returns True when the ioctl succeeds. Missing devices, non-Linux hosts,
    and permission or sandbox failures are logged at debug level and return
    False so a rip can continue.
    """
    if not sys.platform.startswith('linux'):
        log.debug('Tray lock skipped on %s: not Linux', device)
        return False
    if not device:
        log.debug('Tray lock skipped: no device')
        return False
    try:
        from ready2rip.util import validate_device_path

        device = validate_device_path(device)
    except ValueError as exc:
        log.debug('Tray lock skipped for %s: %s', device, exc)
        return False

    try:
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        log.debug('Tray lock open failed on %s: %s', device, exc)
        return False

    try:
        import fcntl

        fcntl.ioctl(fd, _CDROM_LOCKDOOR, 1 if locked else 0)
        return True
    except OSError as exc:
        log.debug('CDROM_LOCKDOOR %s failed on %s: %s', 'lock' if locked else 'unlock', device, exc)
        return False
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


@contextmanager
def locked_tray(device: str) -> Iterator[None]:
    """Keep *device* tray locked for the duration of the block.

    Unlock always runs, including when the body raises. Lock failures do not
    abort the caller.
    """
    set_tray_lock(device, True)
    try:
        yield
    finally:
        set_tray_lock(device, False)


def eject_drive(
    device: str = '/dev/sr0',
    *,
    attempts: int = _EJECT_ATTEMPTS,
    delay_s: float = _EJECT_RETRY_DELAY_S,
) -> tuple[bool, str]:
    """Eject the tray. Prefer ``eject``, fall back to CDROMEJECT ioctl.

    Retries on transient “device busy / not ready” errors — common right after
    a rip while the kernel still has the optical device open.
    """
    from ready2rip.util import validate_device_path

    try:
        device = validate_device_path(device)
    except ValueError as exc:
        return False, str(exc)

    tries = max(1, int(attempts))
    last_err = _('Eject failed')
    for attempt in range(tries):
        if attempt > 0:
            time.sleep(max(0.0, float(delay_s)))

        retryable = False
        ok, msg = _eject_via_cli(device)
        if ok:
            return True, msg
        if msg:
            last_err = msg
            retryable = retryable or _is_retryable_eject_error(msg)
            log.debug('eject CLI failed on %s (try %s/%s): %s', device, attempt + 1, tries, msg)

        # Always try ioctl when CLI is missing or failed.
        ok, msg = _eject_via_ioctl(device)
        if ok:
            return True, msg
        if msg:
            last_err = msg
            retryable = retryable or _is_retryable_eject_error(msg)
            log.debug('eject ioctl failed on %s (try %s/%s): %s', device, attempt + 1, tries, msg)

        if attempt + 1 < tries and not retryable:
            # Permanent failure (permissions, missing node, …) — stop early.
            break

    return False, last_err


def empty_tray_copy(state: DriveTrayState) -> tuple[str, str] | None:
    """Status-page title and description for an empty or missing drive."""
    if state is DriveTrayState.TRAY_OPEN:
        return (
            _('Tray Open'),
            _('The drive tray is open. Insert a disc and close the tray.'),
        )
    if state is DriveTrayState.NO_DISC:
        return (
            _('No Disc'),
            _('The tray is closed, but there is no disc in the drive. Insert an audio CD.'),
        )
    if state is DriveTrayState.MISSING:
        return (
            _('Drive Not Found'),
            _('No disc drive connected. Connect a disc drive and try again.'),
        )
    return None
