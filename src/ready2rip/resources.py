# SPDX-License-Identifier: GPL-3.0-or-later
"""Register the app GResource bundle (metainfo for the About dialog).

Meson installs ``ready2rip.gresource`` next to the ``ready2rip`` package
(``pkgdatadir``) for Flatpak, AppImage, deb/rpm and plain installs. A source
checkout run (``./run``, tests) has no build dir, so the bundle is compiled into
the user cache from ``data/`` when ``glib-compile-resources`` is available.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

from gi.repository import Gio, GLib

from ready2rip import config

log = logging.getLogger(__name__)

RESOURCE_PREFIX = '/io/github/gnostiko/ready2rip'
METAINFO_NAME = f'{config.APPLICATION_ID}.metainfo.xml'
METAINFO_RESOURCE = f'{RESOURCE_PREFIX}/{METAINFO_NAME}'
BUNDLE_NAME = 'ready2rip.gresource'

_PKG_DIR = Path(__file__).resolve().parent
_registered = False


def installed_bundle_candidates() -> list[Path]:
    """Where Meson installs the bundle (pkgdatadir, beside the package)."""
    out = [_PKG_DIR.parent / BUNDLE_NAME]
    pkgdatadir = (getattr(config, 'PKGDATADIR', '') or '').strip()
    if pkgdatadir:
        cand = Path(pkgdatadir) / BUNDLE_NAME
        if cand not in out:
            out.append(cand)
    return out


def _checkout_data_dir() -> Path | None:
    data = _PKG_DIR.parents[1] / 'data'
    if (data / f'{METAINFO_NAME}.in').is_file():
        return data
    return None


def configure_metainfo(text: str) -> str:
    """Substitute the Meson ``@VAR@`` placeholders used by the metainfo."""
    values = {
        'APPLICATION_ID': config.APPLICATION_ID,
        'APPLICATION_NAME': config.APPLICATION_NAME,
        'APPLICATION_VERSION': config.APPLICATION_VERSION,
        'PACKAGE_URL': 'https://github.com/gnostiko/ready2rip',
        'BUGTRACKER_URL': 'https://github.com/gnostiko/ready2rip/issues',
    }
    for key, value in values.items():
        text = text.replace(f'@{key}@', value)
    return text


def _compile_checkout_bundle() -> Path | None:
    """Build the bundle from ``data/`` into the user cache (no Meson needed)."""
    data = _checkout_data_dir()
    compiler = shutil.which('glib-compile-resources')
    if data is None or compiler is None:
        return None
    src_xml = data / f'{config.APPLICATION_ID}.gresource.xml'
    src_meta = data / f'{METAINFO_NAME}.in'
    cache = Path(GLib.get_user_cache_dir()) / 'ready2rip' / 'gresource'
    bundle = cache / BUNDLE_NAME
    try:
        newest = max(src_xml.stat().st_mtime, src_meta.stat().st_mtime)
        if bundle.is_file() and bundle.stat().st_mtime >= newest:
            return bundle
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            meta = Path(tmp) / METAINFO_NAME
            meta.write_text(configure_metainfo(src_meta.read_text(encoding='utf-8')), 'utf-8')
            subprocess.run(
                [compiler, f'--sourcedir={tmp}', f'--target={bundle}', str(src_xml)],
                check=True,
                capture_output=True,
                text=True,
            )
        return bundle if bundle.is_file() else None
    except (OSError, subprocess.CalledProcessError) as exc:
        log.debug('Could not compile checkout GResource: %s', exc)
        return None


def register_resources() -> bool:
    """Load and register the bundle once; True when the metainfo is available."""
    global _registered
    if _registered:
        return True
    candidates = [p for p in installed_bundle_candidates() if p.is_file()]
    if not candidates:
        built = _compile_checkout_bundle()
        if built is not None:
            candidates = [built]
    for path in candidates:
        try:
            Gio.resources_register(Gio.Resource.load(str(path)))
        except GLib.Error as exc:
            log.debug('Could not load %s: %s', path, exc)
            continue
        if metainfo_available():
            _registered = True
            return True
    return False


def metainfo_available() -> bool:
    try:
        Gio.resources_get_info(METAINFO_RESOURCE, Gio.ResourceLookupFlags.NONE)
    except GLib.Error:
        return False
    return True
