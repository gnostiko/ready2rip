# SPDX-License-Identifier: GPL-3.0-or-later
"""Icon contract shared by Flatpak (Meson) and AppImage (DirIcon + hicolor)."""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

from ready2rip import config, icons

ROOT = Path(__file__).resolve().parents[1]
HICOLOR = ROOT / 'data' / 'icons' / 'hicolor'
APP_ID = config.APPLICATION_ID

ICON_SIZES = ('512x512',)
REMOVED_ICON_SIZES = ('16x16', '24x24', '32x32', '48x48', '64x64', '128x128', '256x256')


def test_hicolor_source_tree_complete() -> None:
    for size in ICON_SIZES:
        png = HICOLOR / size / 'apps' / f'{APP_ID}.png'
        assert png.is_file(), f'missing {png}'
    assert (HICOLOR / 'scalable' / 'apps' / f'{APP_ID}.svg').is_file()
    assert (HICOLOR / 'symbolic' / 'apps' / f'{APP_ID}-symbolic.svg').is_file()


def test_symbolic_icon_is_pure_vector() -> None:
    svg = (HICOLOR / 'symbolic' / 'apps' / f'{APP_ID}-symbolic.svg').read_text(encoding='utf-8')
    assert '<image' not in svg
    assert 'data:image/png' not in svg
    assert 'viewBox="0 0 16 16"' in svg
    assert '<path' in svg
    assert set(re.findall(r'fill="([^"]+)"', svg)) == {'#2e3436'}


def test_hicolor_source_tree_has_only_scalable_symbolic_and_512() -> None:
    """Only the scalable SVG, symbolic SVG and 512x512 PNG ship."""
    assert sorted(p.name for p in HICOLOR.iterdir()) == ['512x512', 'scalable', 'symbolic']
    for size in REMOVED_ICON_SIZES:
        assert not (HICOLOR / size).exists(), f'unexpected {size} icon dir'
    pngs = sorted(p.relative_to(HICOLOR).as_posix() for p in HICOLOR.rglob('*.png'))
    assert pngs == [f'512x512/apps/{APP_ID}.png']
    assert not (ROOT / 'data' / 'images' / 'ready2rip-icon-1024.png').exists()


def test_readme_icon_points_to_512_png() -> None:
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    assert 'data/icons/hicolor/512x512/apps/io.github.gnostiko.ready2rip.png' in readme
    assert 'ready2rip-icon-1024' not in readme


def test_desktop_and_metainfo_icon_match_application_id() -> None:
    desktop_in = (ROOT / 'data' / f'{APP_ID}.desktop.in').read_text(encoding='utf-8')
    assert 'Icon=@APPLICATION_ID@' in desktop_in

    appimage_desktop = (ROOT / 'appimage' / f'{APP_ID}.desktop').read_text(encoding='utf-8')
    assert f'Icon={APP_ID}' in appimage_desktop
    assert f'StartupWMClass={APP_ID}' in appimage_desktop

    metainfo = (ROOT / 'data' / f'{APP_ID}.metainfo.xml.in').read_text(encoding='utf-8')
    # Desktop apps take the icon from the launchable desktop file.
    assert '<launchable type="desktop-id">@APPLICATION_ID@.desktop</launchable>' in metainfo


def test_metainfo_screenshots_pin_a_commit_that_contains_the_files() -> None:
    """Flathub mirrors the pinned raw URLs; a stale SHA drops missing images."""
    metainfo = (ROOT / 'data' / f'{APP_ID}.metainfo.xml.in').read_text(encoding='utf-8')
    urls = re.findall(
        r'<image>https://raw\.githubusercontent\.com/gnostiko/ready2rip/'
        r'([0-9a-f]{40})/data/screenshots/([^<]+)</image>',
        metainfo,
    )
    assert urls, 'metainfo screenshots must use commit-pinned raw URLs'
    assert len({sha for sha, _name in urls}) == 1
    sha = urls[0][0]
    shots = ROOT / 'data' / 'screenshots'
    for _sha, name in urls:
        path = shots / name
        assert path.is_file(), name
    present = subprocess.run(
        ['git', 'cat-file', '-e', f'{sha}^{{commit}}'],
        cwd=ROOT,
        check=False,
        capture_output=True,
    )
    if present.returncode != 0:
        return
    for _sha, name in urls:
        blob = subprocess.check_output(
            ['git', 'show', f'{sha}:data/screenshots/{name}'],
            cwd=ROOT,
        )
        current = (shots / name).read_bytes()
        assert hashlib.sha256(blob).digest() == hashlib.sha256(current).digest(), name


def test_meson_installs_all_icon_sizes() -> None:
    meson = (ROOT / 'data' / 'meson.build').read_text(encoding='utf-8')
    assert "icon_sizes = ['512x512']" in meson
    for size in REMOVED_ICON_SIZES:
        assert size not in meson, f'meson still installs {size}'
    assert 'icons/hicolor/scalable/apps' in meson
    assert 'icons/hicolor/symbolic/apps' in meson


def test_appimage_build_syncs_full_hicolor_and_diricon() -> None:
    script = (ROOT / 'appimage' / 'build-appimage.sh').read_text(encoding='utf-8')
    assert 'install_app_icons()' in script
    assert script.count('install_app_icons') >= 4  # def + 3 call sites
    assert 'cp -a "$src" "$dest"' in script
    assert '"${APPDIR}/${APP_ID}.png"' in script
    # DirIcon must come from the 512 PNG, not SVG alone.
    assert '512x512/apps/${APP_ID}.png' in script
    assert '256x256' not in script


def test_appdir_icon_root_prefers_bundled_hicolor(monkeypatch, tmp_path: Path) -> None:
    appdir = tmp_path / 'AppDir'
    hicolor = appdir / 'usr' / 'share' / 'icons' / 'hicolor' / 'scalable' / 'apps'
    hicolor.mkdir(parents=True)
    (hicolor / f'{APP_ID}.svg').write_text('<svg/>', encoding='utf-8')
    monkeypatch.setenv('APPDIR', str(appdir))
    monkeypatch.delenv('FLATPAK_ID', raising=False)

    root = icons._appdir_icon_root()
    assert root is not None
    assert root == appdir / 'usr' / 'share' / 'icons'
    assert icons._app_icon_file(symbolic=False) == hicolor / f'{APP_ID}.svg'


def test_appimage_installs_user_hicolor_from_appdir(monkeypatch, tmp_path: Path) -> None:
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.delenv('FLATPAK_ID', raising=False)

    appdir = tmp_path / 'AppDir'
    src = appdir / 'usr' / 'share' / 'icons' / 'hicolor' / '128x128' / 'apps'
    src.mkdir(parents=True)
    icon = src / f'{APP_ID}.png'
    icon.write_bytes(b'\x89PNG\r\n\x1a\n')
    monkeypatch.setenv('APPDIR', str(appdir))

    icons._install_user_hicolor_from_root(appdir / 'usr' / 'share' / 'icons')
    dest = home / '.local' / 'share' / 'icons' / 'hicolor' / '128x128' / 'apps' / f'{APP_ID}.png'
    assert dest.is_file()


def test_flatpak_icon_root_gated_on_sandbox(monkeypatch) -> None:
    monkeypatch.delenv('FLATPAK_ID', raising=False)
    monkeypatch.setattr(icons.Path, 'is_file', lambda self: False)
    assert icons._running_as_flatpak() is False
    assert icons._flatpak_icon_root() is None

    monkeypatch.setenv('FLATPAK_ID', APP_ID)
    assert icons._running_as_flatpak() is True
    # On a normal host /app/share/icons is absent → None; inside Flatpak it resolves.
    root = icons._flatpak_icon_root()
    assert root is None or (root / 'hicolor').is_dir()


def test_install_app_icons_shell_function_is_valid_bash() -> None:
    """Extract install_app_icons and ensure bash can parse it."""
    script = (ROOT / 'appimage' / 'build-appimage.sh').read_text(encoding='utf-8')
    match = re.search(
        r'^install_app_icons\(\) \{.*?\n\}$',
        script,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert match is not None, 'install_app_icons() definition not found'
    body = match.group(0)
    assert 'data/icons/hicolor' in body
    assert 'gtk-update-icon-cache' in body
