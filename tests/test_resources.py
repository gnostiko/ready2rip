# SPDX-License-Identifier: GPL-3.0-or-later
"""The metainfo ships as a GResource so the About dialog can use it."""

from __future__ import annotations

import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'


def test_gresource_xml_lists_the_metainfo() -> None:
    root = ET.parse(DATA / 'io.github.gnostiko.ready2rip.gresource.xml').getroot()
    res = root.find('gresource')
    assert res is not None and res.get('prefix') == '/io/github/gnostiko/ready2rip'
    assert [f.text for f in res.findall('file')] == ['io.github.gnostiko.ready2rip.metainfo.xml']


def test_meson_installs_the_bundle_beside_the_package() -> None:
    text = (DATA / 'meson.build').read_text(encoding='utf-8')
    assert 'gnome.compile_resources(' in text
    assert 'gresource_bundle: true' in text
    assert 'install_dir: pkgdatadir' in text


def test_configure_metainfo_fills_placeholders() -> None:
    pytest.importorskip('gi')
    from ready2rip import config
    from ready2rip.resources import configure_metainfo

    src = (DATA / 'io.github.gnostiko.ready2rip.metainfo.xml.in').read_text(encoding='utf-8')
    out = configure_metainfo(src)
    import re

    assert not re.search(r'@[A-Z_]+@', out)
    assert config.APPLICATION_ID in out


@pytest.mark.skipif(
    shutil.which('glib-compile-resources') is None, reason='no glib-compile-resources'
)
def test_checkout_bundle_registers_metainfo(tmp_path, monkeypatch) -> None:
    pytest.importorskip('gi')
    from gi.repository import GLib

    from ready2rip import resources

    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    monkeypatch.setattr(resources, 'installed_bundle_candidates', lambda: [])
    monkeypatch.setattr(resources, '_registered', False)
    assert resources.register_resources() is True
    assert resources.metainfo_available()
