# SPDX-License-Identifier: GPL-3.0-or-later
"""Flatpak sandbox: do not write icons/desktop into ~/.local."""

from __future__ import annotations

from pathlib import Path

from ready2rip import icons


def test_running_as_flatpak_detects_env(monkeypatch) -> None:
    monkeypatch.delenv('FLATPAK_ID', raising=False)
    monkeypatch.setattr(icons.Path, 'is_file', lambda self: False)
    assert icons._running_as_flatpak() is False

    monkeypatch.setenv('FLATPAK_ID', 'io.github.gnostiko.ready2rip')
    assert icons._running_as_flatpak() is True


def test_flatpak_skips_user_icon_and_desktop_writes(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv('FLATPAK_ID', 'io.github.gnostiko.ready2rip')
    monkeypatch.setenv('HOME', str(tmp_path))

    src = tmp_path / 'icon.svg'
    src.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding='utf-8')
    icons._install_user_app_icon(src, symbolic=False)
    icons._install_user_hicolor_from_root(tmp_path)
    icons._ensure_user_desktop_file()

    local = tmp_path / '.local' / 'share'
    assert not local.exists() or not any(local.rglob('*'))


def test_flatpak_search_roots_skip_project_when_appimage_unset(
    monkeypatch, tmp_path: Path
) -> None:
    """Under Flatpak, never seed ~/.local; still may resolve packaged icons."""
    monkeypatch.setenv('FLATPAK_ID', 'io.github.gnostiko.ready2rip')
    monkeypatch.delenv('APPDIR', raising=False)
    monkeypatch.delenv('APPIMAGE', raising=False)
    monkeypatch.delenv('READY2RIP_ICON_DIR', raising=False)
    monkeypatch.setenv('HOME', str(tmp_path))

    # READY2RIP_ICON_DIR override still works for tests / debugging.
    fake = tmp_path / 'icons'
    (fake / 'hicolor').mkdir(parents=True)
    monkeypatch.setenv('READY2RIP_ICON_DIR', str(fake))
    roots = icons._icon_search_roots()
    assert fake in roots
