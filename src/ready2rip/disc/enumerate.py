# SPDX-License-Identifier: GPL-3.0-or-later
"""Enumerate optical drives from sysfs (no udev / VolumeMonitor)."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

from ready2rip.i18n import _

log = logging.getLogger(__name__)

_SR_NAME = re.compile(r'^sr\d+$')
_SPACE = re.compile(r'\s+')


def normalize_identity_part(value: str | None) -> str:
    """Collapse whitespace and uppercase a vendor or model token."""
    return _SPACE.sub(' ', (value or '').strip()).upper()


def model_key(vendor: str | None, model: str | None) -> str:
    """Stable ``vendor:model`` key used for per-drive offset profiles."""
    v = normalize_identity_part(vendor)
    m = normalize_identity_part(model)
    if v and m:
        return f'{v}:{m}'
    return m or v or ''


def serial_key(vendor: str | None, model: str | None, serial: str | None) -> str:
    """``vendor:model:serial`` when two identical models need disambiguation."""
    base = model_key(vendor, model)
    ser = normalize_identity_part(serial)
    if base and ser:
        return f'{base}:{ser}'
    return base


def profile_lookup_keys(
    *,
    key: str = '',
    vendor: str | None = None,
    model: str | None = None,
    serial: str | None = None,
) -> list[str]:
    """Profile keys to try, most specific first.

    Order is the drive's current key, then ``vendor:model:serial`` when a
    serial is known, then the shared ``vendor:model`` key.
    """
    keys: list[str] = []
    for candidate in (
        (key or '').strip(),
        serial_key(vendor, model, serial) if normalize_identity_part(serial) else '',
        model_key(vendor, model),
    ):
        if candidate and candidate not in keys:
            keys.append(candidate)
    return keys


def friendly_drive_name(vendor: str | None, model: str | None) -> str:
    """User-facing drive name; never a ``/dev/srN`` path."""
    v = _SPACE.sub(' ', (vendor or '').strip())
    m = _SPACE.sub(' ', (model or '').strip())
    if m and v and m.upper().startswith(v.upper()):
        return m
    if v and m:
        return f'{v} {m}'
    return m or v or _('Disc Drive')


@dataclass
class OpticalDrive:
    """One connected optical drive."""

    device: str
    name: str
    vendor: str = ''
    model: str = ''
    rev: str = ''
    serial: str = ''
    key: str = ''
    label: str = ''

    @property
    def friendly_name(self) -> str:
        return self.label or friendly_drive_name(self.vendor, self.model)


def _read_sysfs(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        return ''


def _sysfs_identity(sys_block: Path, name: str) -> tuple[str, str, str, str]:
    block = sys_block / name
    vendor = _read_sysfs(block / 'device' / 'vendor')
    model = _read_sysfs(block / 'device' / 'model')
    rev = _read_sysfs(block / 'device' / 'rev')
    serial = _read_sysfs(block / 'device' / 'serial')
    return vendor, model, rev, serial


def _fallback_probe(device: str) -> tuple[str, str, str, str]:
    """Use existing probe helpers without requiring udevadm or optical tools."""
    try:
        from ready2rip.disc.drive_info import probe_drive
    except Exception:
        return '', '', '', ''
    try:
        info = probe_drive(device, allow_optical=False)
    except Exception as exc:
        log.debug('Drive probe fallback failed on %s: %s', device, exc)
        return '', '', '', ''
    return info.vendor, info.model, info.revision, info.serial


def _serial_from_by_id(device: str, by_id: Path) -> str:
    if not by_id.is_dir():
        return ''
    try:
        target = Path(device).resolve()
    except OSError:
        target = Path(device)
    found: list[str] = []
    try:
        entries = list(by_id.iterdir())
    except OSError:
        return ''
    for entry in entries:
        name = entry.name
        if name.startswith('wwn-'):
            continue
        try:
            if entry.resolve() != target:
                continue
        except OSError:
            continue
        serial = _serial_from_by_id_name(name)
        if serial:
            found.append(serial)
    if not found:
        return ''
    # Prefer the longest token — model fragments are usually shorter.
    found.sort(key=len, reverse=True)
    return found[0]


def _serial_from_by_id_name(name: str) -> str:
    raw = name
    for prefix in ('ata-', 'scsi-', 'usb-', 'nvme-'):
        if raw.startswith(prefix):
            raw = raw[len(prefix) :]
            break
    raw = re.sub(r'-0:\d+$', '', raw)
    parts = [p for p in raw.replace('-', '_').split('_') if p]
    if not parts:
        return ''
    candidate = parts[-1]
    if len(candidate) < 4:
        return ''
    if candidate.isdigit() and len(candidate) < 6:
        return ''
    return candidate


def _serial_from_sgio(device: str) -> str:
    try:
        from ready2rip.disc.mmc import MmcDevice
    except Exception:
        return ''
    try:
        with MmcDevice(device) as mmc:
            return mmc.inquiry_vpd_serial()
    except OSError as exc:
        log.debug('INQUIRY VPD serial failed on %s: %s', device, exc)
        return ''


def resolve_drive_serial(
    device: str,
    *,
    sysfs_serial: str = '',
    by_id: Path | None = None,
    allow_sgio: bool = True,
) -> str:
    """Best-effort serial: by-id symlink, sysfs, then SG_IO INQUIRY page 0x80."""
    serial = _serial_from_by_id(device, by_id or Path('/dev/disk/by-id'))
    if serial:
        return serial
    serial = ' '.join((sysfs_serial or '').split()).strip()
    if serial:
        return serial
    if allow_sgio:
        return _serial_from_sgio(device)
    return ''


def enumerate_optical_drives(
    *,
    sys_block: Path | str = '/sys/block',
    dev_root: Path | str = '/dev',
    by_id: Path | str | None = '/dev/disk/by-id',
    allow_sgio: bool = True,
    probe_fallback: bool = True,
) -> list[OpticalDrive]:
    """Scan ``/sys/block/sr[0-9]+`` for nodes that also exist under ``/dev``."""
    sys_block_path = Path(sys_block)
    dev_root_path = Path(dev_root)
    by_id_path = Path(by_id) if by_id is not None else None
    drives: list[OpticalDrive] = []
    try:
        names = sorted(
            (p.name for p in sys_block_path.iterdir() if _SR_NAME.match(p.name)),
            key=lambda n: int(n[2:]),
        )
    except OSError:
        names = []

    for name in names:
        device_path = dev_root_path / name
        if not device_path.exists():
            continue
        device = str(device_path)
        vendor, model, rev, sys_serial = _sysfs_identity(sys_block_path, name)
        if probe_fallback and not (vendor or model):
            pv, pm, pr, ps = _fallback_probe(device)
            vendor = vendor or pv
            model = model or pm
            rev = rev or pr
            sys_serial = sys_serial or ps
        serial = resolve_drive_serial(
            device,
            sysfs_serial=sys_serial,
            by_id=by_id_path or Path('/dev/disk/by-id'),
            allow_sgio=allow_sgio,
        )
        drives.append(
            OpticalDrive(
                device=device,
                name=name,
                vendor=vendor,
                model=model,
                rev=rev,
                serial=serial,
                label=friendly_drive_name(vendor, model),
            )
        )
    assign_drive_keys(drives)
    assign_drive_labels(drives)
    return drives


def assign_drive_keys(drives: list[OpticalDrive]) -> None:
    """Primary key is vendor:model; add serial only for duplicate connected models."""
    groups: dict[str, list[OpticalDrive]] = {}
    for drive in drives:
        key = model_key(drive.vendor, drive.model) or f'device:{drive.name}'
        groups.setdefault(key, []).append(drive)
    for key, group in groups.items():
        serials = [normalize_identity_part(d.serial) for d in group]
        distinct = {s for s in serials if s}
        use_serial = len(group) > 1 and len(distinct) == len(group) and all(serials)
        for drive in group:
            if use_serial:
                drive.key = serial_key(drive.vendor, drive.model, drive.serial)
            else:
                drive.key = key


def assign_drive_labels(drives: list[OpticalDrive]) -> None:
    """Append (1), (2) only when two connected drives share a friendly name."""
    counts: dict[str, int] = {}
    for drive in drives:
        name = drive.friendly_name
        counts[name] = counts.get(name, 0) + 1
    seen: dict[str, int] = {}
    for drive in drives:
        name = friendly_drive_name(drive.vendor, drive.model)
        if counts.get(name, 0) > 1:
            seen[name] = seen.get(name, 0) + 1
            drive.label = f'{name} ({seen[name]})'
        else:
            drive.label = name


def pick_active_drive(
    drives: list[OpticalDrive],
    *,
    selected_device: str = '',
    tray_states: dict[str, str] | None = None,
) -> OpticalDrive | None:
    """Choose the active drive from the connected set.

    *tray_states* maps device path → tray state value (``disc_ok``, ``no_disc``, …).
    """
    if not drives:
        return None
    if len(drives) == 1:
        return drives[0]

    states = tray_states or {}
    selected = None
    if selected_device:
        for drive in drives:
            if drive.device == selected_device:
                selected = drive
                break
            try:
                if os.path.realpath(drive.device) == os.path.realpath(selected_device):
                    selected = drive
                    break
            except OSError:
                continue

    def _has_disc(drive: OpticalDrive) -> bool:
        return states.get(drive.device) == 'disc_ok'

    if selected is None:
        with_disc = [d for d in drives if _has_disc(d)]
        return with_disc[0] if with_disc else drives[0]

    selected_state = states.get(selected.device, '')
    selected_empty = selected_state in ('no_disc', 'tray_open', 'missing', '')
    if selected_empty:
        others = [d for d in drives if d.device != selected.device and _has_disc(d)]
        if others:
            return others[0]
    return selected


def tray_state_subtitle(state: str | None) -> str:
    """Live Preferences subtitle for a drive."""
    return {
        'disc_ok': _('Disc inserted'),
        'no_disc': _('No disc'),
        'tray_open': _('Tray open'),
        'not_ready': _('Not ready yet'),
        'missing': _('Drive not found'),
        'unknown': _('Checking…'),
    }.get(state or '', _('Checking…'))
