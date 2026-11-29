# SPDX-License-Identifier: GPL-3.0-or-later
"""find_cdparanoia requires libcdio's cd-paranoia."""

from __future__ import annotations

from ready2rip import util


def test_find_cdparanoia_prefers_libcdio(monkeypatch) -> None:
    def fake_which(name: str) -> str | None:
        if name == 'cd-paranoia':
            return '/usr/bin/cd-paranoia'
        if name == 'cdparanoia':
            return '/usr/bin/cdparanoia'
        return None

    monkeypatch.setattr(util.shutil, 'which', fake_which)
    assert util.find_cdparanoia() == '/usr/bin/cd-paranoia'


def test_find_cdparanoia_rejects_classic_xiph(monkeypatch) -> None:
    def fake_which(name: str) -> str | None:
        if name == 'cdparanoia':
            return '/usr/bin/cdparanoia'
        return None

    monkeypatch.setattr(util.shutil, 'which', fake_which)
    assert util.find_cdparanoia() is None


def test_find_cdparanoia_accepts_libcdio_symlink(monkeypatch, tmp_path) -> None:
    real = tmp_path / 'cd-paranoia'
    real.write_text('#!/bin/sh\n')
    real.chmod(0o755)
    link = tmp_path / 'cdparanoia'
    link.symlink_to(real)

    def fake_which(name: str) -> str | None:
        if name == 'cdparanoia':
            return str(link)
        return None

    monkeypatch.setattr(util.shutil, 'which', fake_which)
    assert util.find_cdparanoia() == str(link)
    assert util.paranoia_backend(str(link)) == 'libcdio'
