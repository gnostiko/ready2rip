#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Keep every copy of the app version in step with meson.build.

``meson.build`` (``project(..., version: 'X')``) is the single source of truth.
Everything else is derived from it:

* ``data/*.metainfo.xml.in``, ``src/ready2rip/config.py.in`` and the nfpm
  config are filled in by Meson / ``VERSION=$(...)`` at build time.
* ``appimage/build-appimage.sh`` stamps ``X-AppImage-Version`` into the
  desktop entries it puts in the AppDir (the checked-in desktop file carries no
  version line).
* ``pyproject.toml`` and the development fallback ``src/ready2rip/config.py``
  are plain files that cannot be generated, so they are *checked* here and can
  be rewritten with ``--write``.

Bumping a release::

    1. edit the version in meson.build            (the only manual edit)
    2. python3 .github/scripts/check_versions.py --write
    3. add the <release> notes to the metainfo, commit, tag vX

Usage::

    check_versions.py                 # fail if any file drifted from meson.build
    check_versions.py --write         # rewrite pyproject.toml + config.py
    check_versions.py --tag v0.6.0-rc1  # also require tag == "v" + meson version
    check_versions.py --print         # print the meson version

Tag rule (used by the release workflow): the git tag must be exactly
``v`` + the meson.build version. A stable release is meson ``0.6.0`` with tag
``v0.6.0``; a release candidate is meson ``0.6.0-rc1`` with tag ``v0.6.0-rc1``.
Any tag containing ``-`` is published as a GitHub pre-release.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MESON = ROOT / 'meson.build'
PYPROJECT = ROOT / 'pyproject.toml'
CONFIG_PY = ROOT / 'src' / 'ready2rip' / 'config.py'
DESKTOP = ROOT / 'appimage' / 'io.github.gnostiko.ready2rip.desktop'

# vMAJOR.MINOR.PATCH with an optional -prerelease suffix (rc1, beta.2, ...).
TAG_RE = re.compile(r'^v\d+\.\d+\.\d+(-[0-9A-Za-z][0-9A-Za-z.]*)?$')

_MESON_RE = re.compile(r"""\bproject\s*\(.*?\bversion\s*:\s*'([^']+)'""", re.DOTALL)
_PYPROJECT_RE = re.compile(r"""^(version\s*=\s*)(["'])([^"']*)\2""", re.MULTILINE)
_CONFIG_RE = re.compile(r"""^(APPLICATION_VERSION\s*=\s*)(["'])([^"']*)\2""", re.MULTILINE)
_DESKTOP_RE = re.compile(r'^X-AppImage-Version=(.*)$', re.MULTILINE)


def meson_version(path: Path = MESON) -> str:
    match = _MESON_RE.search(path.read_text(encoding='utf-8'))
    if not match:
        raise SystemExit(f'error: no project version found in {path}')
    return match.group(1)


def _read(regex: re.Pattern[str], path: Path, group: int) -> str | None:
    match = regex.search(path.read_text(encoding='utf-8'))
    return match.group(group) if match else None


def derived_versions(root: Path = ROOT) -> dict[str, str | None]:
    """Version found in each derived file (``None`` when the file has none)."""
    return {
        'pyproject.toml': _read(_PYPROJECT_RE, root / 'pyproject.toml', 3),
        'src/ready2rip/config.py': _read(_CONFIG_RE, root / 'src/ready2rip/config.py', 3),
        'appimage/*.desktop (X-AppImage-Version)': _read(
            _DESKTOP_RE, root / 'appimage' / DESKTOP.name, 1
        ),
    }


def find_drift(root: Path = ROOT) -> list[str]:
    want = meson_version(root / 'meson.build')
    problems = []
    for name, have in derived_versions(root).items():
        if have is None:
            # The desktop file is stamped at build time and must not carry one
            # (a stale hard-coded value is what this check exists to prevent).
            if name.startswith('appimage/'):
                continue
            problems.append(f'{name}: no version found (meson.build says {want})')
        elif have != want:
            problems.append(f'{name}: {have!r} != meson.build {want!r}')
    return problems


def write_versions(root: Path = ROOT) -> list[str]:
    """Rewrite derived files to meson.build's version; return what changed."""
    want = meson_version(root / 'meson.build')
    changed = []
    for rel, regex in (
        ('pyproject.toml', _PYPROJECT_RE),
        ('src/ready2rip/config.py', _CONFIG_RE),
    ):
        path = root / rel
        text = path.read_text(encoding='utf-8')
        new, n = regex.subn(lambda m: f'{m.group(1)}{m.group(2)}{want}{m.group(2)}', text, count=1)
        if n != 1:
            raise SystemExit(f'error: cannot find a version assignment in {rel}')
        if new != text:
            path.write_text(new, encoding='utf-8')
            changed.append(rel)
    return changed


def check_tag(tag: str, root: Path = ROOT) -> str | None:
    """Return an error message when ``tag`` does not match meson.build."""
    if not TAG_RE.match(tag):
        return f'tag {tag!r} must look like vX.Y.Z or vX.Y.Z-rc1'
    want = meson_version(root / 'meson.build')
    if tag != f'v{want}':
        return (
            f'meson.build version ({want}) must match tag ({tag[1:]}); '
            f'for tag {tag} set the meson.build version to {tag[1:]}'
        )
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--write', action='store_true', help='rewrite derived files')
    parser.add_argument('--tag', metavar='vX.Y.Z', help='also require this git tag to match')
    parser.add_argument('--print', action='store_true', dest='print_version')
    args = parser.parse_args(argv)

    if args.print_version:
        print(meson_version())
        return 0

    if args.write:
        for rel in write_versions():
            print(f'updated {rel}')

    problems = find_drift()
    drifted = bool(problems)
    if args.tag:
        err = check_tag(args.tag)
        if err:
            problems.append(err)
    if problems:
        print(f'version check failed (source of truth: meson.build {meson_version()}):')
        for p in problems:
            print(f'  - {p}')
        if drifted and not args.write:
            print('run: python3 .github/scripts/check_versions.py --write')
        return 1
    print(f'versions OK: {meson_version()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
