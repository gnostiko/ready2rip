# SPDX-License-Identifier: GPL-3.0-or-later
"""Troubleshooting text for the About dialog.

The report names versions and the configured drive. It does not include user
file paths, tool locations, or drive serial numbers.
"""

from __future__ import annotations

import platform
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from ready2rip import config
from ready2rip.disc.enumerate import friendly_drive_name
from ready2rip.util import find_cdparanoia

_TOOL_TIMEOUT_S = 0.6
_MISSING = 'not found'


def format_debug_info(
    *,
    app_version: str,
    python_version: str,
    gtk_version: str,
    adw_version: str,
    runtime: str,
    tools: Mapping[str, str],
    device: str,
    model: str,
    sample_offset: int,
) -> str:
    """Return the About dialog debug report."""
    lines = [
        f'Ready to Rip {app_version}',
        f'Python {python_version}',
        f'GTK {gtk_version}',
        f'Libadwaita {adw_version}',
        f'Runtime: {runtime}',
        f'cdparanoia: {tools.get("cdparanoia", _MISSING)}',
        f'ffmpeg: {tools.get("ffmpeg", _MISSING)}',
        f'flac: {tools.get("flac", _MISSING)}',
        f'Drive: {device or "unknown"}',
        f'Drive model: {model or "unknown"}',
        f'Sample offset: {int(sample_offset)}',
    ]
    return '\n'.join(lines)


def collect_debug_info() -> str:
    """Collect a debug report. Never raises."""
    try:
        return format_debug_info(
            app_version=config.APPLICATION_VERSION,
            python_version=platform.python_version() or sys.version.split()[0],
            gtk_version=_gtk_version(),
            adw_version=_adw_version(),
            runtime=_runtime_label(),
            tools={
                'cdparanoia': _tool_version(find_cdparanoia(), ('--version', '-V')),
                'ffmpeg': _tool_version(_which('ffmpeg'), ('-version',)),
                'flac': _tool_version(_which('flac'), ('--version',)),
            },
            device=_configured_device(),
            model=_drive_model(_configured_device()),
            sample_offset=_sample_offset(),
        )
    except Exception:
        return format_debug_info(
            app_version=getattr(config, 'APPLICATION_VERSION', 'unknown'),
            python_version=platform.python_version(),
            gtk_version='unknown',
            adw_version='unknown',
            runtime=_runtime_label(),
            tools={},
            device='unknown',
            model='unknown',
            sample_offset=0,
        )


def _runtime_label() -> str:
    return 'Flatpak' if Path('/.flatpak-info').is_file() else 'Host'


def _gtk_version() -> str:
    try:
        import gi

        gi.require_version('Gtk', '4.0')
        from gi.repository import Gtk

        return f'{Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}'
    except Exception:
        return 'unknown'


def _adw_version() -> str:
    try:
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw

        return f'{Adw.get_major_version()}.{Adw.get_minor_version()}.{Adw.get_micro_version()}'
    except Exception:
        return 'unknown'


def _which(name: str) -> str | None:
    import shutil

    return shutil.which(name)


def _tool_version(binary: str | None, flags: tuple[str, ...]) -> str:
    if not binary:
        return _MISSING
    for flag in flags:
        try:
            completed = subprocess.run(
                [binary, flag],
                check=False,
                capture_output=True,
                text=True,
                timeout=_TOOL_TIMEOUT_S,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        text = (completed.stdout or completed.stderr or '').strip()
        if not text:
            continue
        return text.splitlines()[0].strip() or _MISSING
    return 'unknown'


def _configured_device() -> str:
    try:
        from ready2rip.settings import SettingsStore

        device = (SettingsStore().get().device or '').strip()
        return device or '/dev/sr0'
    except Exception:
        return '/dev/sr0'


def _sample_offset() -> int:
    try:
        from ready2rip.settings import SettingsStore

        return int(SettingsStore().get().drive_sample_offset)
    except Exception:
        return 0


def _drive_model(device: str) -> str:
    """Read vendor and model from sysfs. No udev, optical tools, or serial."""
    name = Path(device).name
    if not name:
        return 'unknown'
    block = Path('/sys/block') / name / 'device'
    vendor = _read_text(block / 'vendor')
    model = _read_text(block / 'model')
    if not vendor and not model:
        return 'unknown'
    return friendly_drive_name(vendor, model)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        return ''
