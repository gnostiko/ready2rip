# SPDX-License-Identifier: GPL-3.0-or-later
"""Release tooling: single-source version, tag rule, release-ctl.sh, workflows."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / '.github' / 'scripts'
WORKFLOWS = ROOT / '.github' / 'workflows'

needs_bash = pytest.mark.skipif(shutil.which('bash') is None, reason='needs bash')


def _load_check_versions():
    spec = importlib.util.spec_from_file_location('check_versions', SCRIPTS / 'check_versions.py')
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


cv = _load_check_versions()


# --------------------------------------------------------------------------
# Version single source of truth
# --------------------------------------------------------------------------


def test_no_version_drift_from_meson_build() -> None:
    """Fails when meson.build is bumped without running check_versions.py --write."""
    assert cv.find_drift() == []


def test_shell_version_derivation_matches_meson_parser() -> None:
    """build-appimage.sh / build-deb-rpm.sh grep meson.build; keep them in step."""
    shell = (
        'grep -E "version: \'" meson.build | head -1 | sed -E "s/.*version: \'([^\']+)\'.*/\\1/"'
    )
    for script in ('appimage/build-appimage.sh', 'packaging/build-deb-rpm.sh'):
        assert shell in (ROOT / script).read_text(encoding='utf-8')
    out = subprocess.run(
        ['bash', '-c', shell], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()
    assert out == cv.meson_version()


def test_runtime_config_matches_meson_build() -> None:
    from ready2rip import config

    assert cv.meson_version() == config.APPLICATION_VERSION


def test_checked_in_desktop_file_has_no_hardcoded_version() -> None:
    desktop = (ROOT / 'appimage' / 'io.github.gnostiko.ready2rip.desktop').read_text('utf-8')
    assert 'X-AppImage-Version' not in desktop


def _fake_tree(tmp_path: Path, meson: str, pyproject: str, config: str) -> Path:
    (tmp_path / 'src' / 'ready2rip').mkdir(parents=True)
    (tmp_path / 'appimage').mkdir()
    (tmp_path / 'meson.build').write_text(
        f"project(\n  'ready2rip',\n  'c',\n  version: '{meson}',\n  meson_version: '>= 1.0.0',\n)\n"
    )
    (tmp_path / 'pyproject.toml').write_text(
        f'[project]\nname = "ready2rip"\nversion = "{pyproject}"\n\n[tool.ruff]\nline-length = 100\n'
    )
    (tmp_path / 'src/ready2rip/config.py').write_text(
        f"APPLICATION_ID = 'x'\nAPPLICATION_VERSION = '{config}'\n"
    )
    (tmp_path / 'appimage' / cv.DESKTOP.name).write_text('[Desktop Entry]\nName=x\n')
    return tmp_path


def test_drift_detected_and_write_fixes_it(tmp_path: Path) -> None:
    root = _fake_tree(tmp_path, '0.6.0-rc1', '0.5.11', '0.5.11')
    problems = cv.find_drift(root)
    assert len(problems) == 2
    assert any('pyproject.toml' in p for p in problems)
    assert any('config.py' in p for p in problems)

    assert sorted(cv.write_versions(root)) == ['pyproject.toml', 'src/ready2rip/config.py']
    assert cv.find_drift(root) == []
    assert 'version = "0.6.0-rc1"' in (root / 'pyproject.toml').read_text()
    assert "APPLICATION_VERSION = '0.6.0-rc1'" in (root / 'src/ready2rip/config.py').read_text()
    # [tool.*] tables are untouched.
    assert 'line-length = 100' in (root / 'pyproject.toml').read_text()


def test_stale_hardcoded_desktop_version_is_drift(tmp_path: Path) -> None:
    root = _fake_tree(tmp_path, '0.6.0', '0.6.0', '0.6.0')
    desktop = root / 'appimage' / cv.DESKTOP.name
    desktop.write_text('[Desktop Entry]\nX-AppImage-Version=0.5.0\n')
    assert any('X-AppImage-Version' in p for p in cv.find_drift(root))


@pytest.mark.parametrize(
    ('meson', 'tag', 'ok'),
    [
        ('0.5.11', 'v0.5.11', True),
        ('0.6.0-rc1', 'v0.6.0-rc1', True),
        ('0.6.0-beta.2', 'v0.6.0-beta.2', True),
        ('0.5.11', 'v0.5.12', False),
        ('0.6.0', 'v0.6.0-rc1', False),  # rc tag needs the rc meson version
        ('0.6.0-rc1', 'v0.6.0', False),
        ('0.5.11', '0.5.11', False),  # missing v
        ('0.5', 'v0.5', False),  # not X.Y.Z
    ],
)
def test_tag_rule(tmp_path: Path, meson: str, tag: str, ok: bool) -> None:
    root = _fake_tree(tmp_path, meson, meson, meson)
    assert (cv.check_tag(tag, root) is None) is ok


def test_cli_exit_codes() -> None:
    run = [sys.executable, str(SCRIPTS / 'check_versions.py')]
    assert subprocess.run(run, capture_output=True).returncode == 0
    assert subprocess.run([*run, '--tag', f'v{cv.meson_version()}']).returncode == 0
    assert subprocess.run([*run, '--tag', 'v99.0.0'], capture_output=True).returncode == 1


@needs_bash
def test_appimage_desktop_stamped_from_meson_version(tmp_path: Path) -> None:
    script = (ROOT / 'appimage' / 'build-appimage.sh').read_text(encoding='utf-8')
    match = re.search(r'^install_desktop\(\) \{\n.*?^\}\n', script, re.DOTALL | re.MULTILINE)
    assert match, 'install_desktop() missing from build-appimage.sh'
    out = tmp_path / 'AppDir' / 'x.desktop'
    subprocess.run(
        [
            'bash',
            '-c',
            f'set -e\nROOT={ROOT}\nVERSION=9.8.7-rc1\n{match.group(0)}\ninstall_desktop {out}\n'
            f'install_desktop {out}',
        ],  # idempotent: second call must not duplicate
        check=True,
    )
    lines = out.read_text().splitlines()
    assert lines.count('X-AppImage-Version=9.8.7-rc1') == 1
    assert sum(line.startswith('X-AppImage-Version=') for line in lines) == 1
    assert 'Exec=ready2rip' in lines
    assert out.read_text().endswith('\n')


# --------------------------------------------------------------------------
# release-ctl.sh against a fake `gh`
# --------------------------------------------------------------------------

FAKE_GH = r"""#!/usr/bin/env python3
import json, os, sys
state_path = os.environ['FAKE_GH_STATE']
args = sys.argv[1:]
state = json.load(open(state_path)) if os.path.exists(state_path) else None
log = state.setdefault('log', []) if state else None
def save():
    json.dump(state, open(state_path, 'w'))
assert args[0] == 'release', args
sub, tag = args[1], args[2]
rest = args[3:]
if sub == 'create':
    assert state is None, 'release already exists'
    state = {'tag': tag, 'draft': '--draft' in rest, 'prerelease': '--prerelease' in rest,
             'latest_false': '--latest=false' in rest, 'assets': [], 'log': ['create ' + ' '.join(rest)]}
    save()
elif state is None:
    sys.exit(1)
elif sub == 'view':
    if '--json' in rest and rest[rest.index('--json') + 1] == 'assets' and '.assets[].name' in rest:
        print('\n'.join(state['assets']))
    elif '--json' in rest and rest[rest.index('--json') + 1] == 'isDraft':
        print('draft' if state['draft'] else 'published')
    elif '--json' in rest:
        print(json.dumps({'url': 'u', 'isDraft': state['draft'], 'assets': len(state['assets'])}))
elif sub == 'upload':
    files = [a for a in rest if not a.startswith('--')]
    for f in files:
        assert os.path.isfile(f), f
        name = os.path.basename(f)
        if name not in state['assets']:
            state['assets'].append(name)
    log.append('upload ' + ' '.join(rest))
    save()
elif sub == 'edit':
    if '--draft=false' in rest:
        state['draft'] = False
    state['prerelease'] = '--prerelease' in rest
    state['latest_false'] = '--latest=false' in rest
    log.append('edit ' + ' '.join(rest))
    save()
"""


def _ctl(tmp_path: Path, *args: str, check: bool = True):
    bindir = tmp_path / 'bin'
    bindir.mkdir(exist_ok=True)
    gh = bindir / 'gh'
    if not gh.exists():
        gh.write_text(FAKE_GH)
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    env = {
        **os.environ,
        'PATH': f'{bindir}{os.pathsep}{os.environ["PATH"]}',
        'FAKE_GH_STATE': str(tmp_path / 'state.json'),
        'GITHUB_SHA': 'deadbeef',
    }
    return subprocess.run(
        [str(SCRIPTS / 'release-ctl.sh'), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=check,
    )


def _state(tmp_path: Path) -> dict:
    return json.loads((tmp_path / 'state.json').read_text())


def _assets(tmp_path: Path, version: str) -> list[str]:
    d = tmp_path / 'dist'
    d.mkdir(exist_ok=True)
    names = [
        f'ready2rip-{version}-x86_64.AppImage',
        f'ready2rip-{version}-x86_64.AppImage.zsync',
        f'ready2rip-{version}-aarch64.AppImage',
        f'ready2rip-{version}-aarch64.AppImage.zsync',
        f'ready2rip_{version}_amd64.deb',
        f'ready2rip_{version}_arm64.deb',
        f'ready2rip-{version}-1.x86_64.rpm',
        f'ready2rip-{version}-1.aarch64.rpm',
    ]
    for n in names:
        (d / n).write_bytes(b'x')
    return [str(d / n) for n in names]


@needs_bash
def test_release_ctl_stable_flow(tmp_path: Path) -> None:
    _ctl(tmp_path, 'draft', 'v0.6.0')
    st = _state(tmp_path)
    assert st['draft'] and not st['prerelease']
    assert '--target deadbeef' in st['log'][0]

    # idempotent: second call must not try to create again
    _ctl(tmp_path, 'draft', 'v0.6.0')

    # Publishing a draft that is missing assets is refused.
    assets = _assets(tmp_path, '0.6.0')
    _ctl(tmp_path, 'upload', 'v0.6.0', *assets[:3])
    bad = _ctl(tmp_path, 'publish', 'v0.6.0', check=False)
    assert bad.returncode != 0
    assert _state(tmp_path)['draft'] is True

    _ctl(tmp_path, 'upload', 'v0.6.0', *assets)
    _ctl(tmp_path, 'upload', 'v0.6.0', *assets)  # re-run: no duplicates
    assert len(_state(tmp_path)['assets']) == 8
    _ctl(tmp_path, 'publish', 'v0.6.0')
    st = _state(tmp_path)
    assert st['draft'] is False
    assert st['prerelease'] is False
    assert st['latest_false'] is False


@needs_bash
def test_release_ctl_prerelease_flow(tmp_path: Path) -> None:
    _ctl(tmp_path, 'draft', 'v0.6.0-rc1')
    st = _state(tmp_path)
    assert st['draft'] and st['prerelease'] and st['latest_false']
    _ctl(tmp_path, 'upload', 'v0.6.0-rc1', *_assets(tmp_path, '0.6.0~rc1'))
    _ctl(tmp_path, 'publish', 'v0.6.0-rc1')
    st = _state(tmp_path)
    assert st['draft'] is False
    assert st['prerelease'] is True
    assert st['latest_false'] is True


@needs_bash
def test_release_ctl_rejects_missing_file(tmp_path: Path) -> None:
    _ctl(tmp_path, 'draft', 'v0.6.0')
    res = _ctl(tmp_path, 'upload', 'v0.6.0', str(tmp_path / 'nope'), check=False)
    assert res.returncode != 0


# --------------------------------------------------------------------------
# Workflow structure
# --------------------------------------------------------------------------


def test_old_per_artifact_release_workflows_are_gone() -> None:
    assert not (WORKFLOWS / 'release-appimage.yml').exists()
    assert not (WORKFLOWS / 'release-packages.yml').exists()


def test_build_workflow_never_publishes() -> None:
    text = (WORKFLOWS / 'build.yml').read_text(encoding='utf-8')
    assert 'contents: write' not in text
    assert 'gh release' not in text
    assert 'release-ctl' not in text
    assert 'workflow_call:' in text
    assert 'workflow_dispatch:' in text
    assert 'pull_request:' in text


def test_release_workflow_publishes_only_after_builds() -> None:
    text = (WORKFLOWS / 'release.yml').read_text(encoding='utf-8')
    assert "tags: ['v*']" in text
    assert 'uses: ./.github/workflows/build.yml' in text
    assert 'needs: [draft, build, upload]' in text
    assert 'release-ctl.sh draft' in text
    assert 'release-ctl.sh publish' in text
    assert 'cancel-in-progress: false' in text


def test_release_artifact_names_unchanged() -> None:
    text = (WORKFLOWS / 'build.yml').read_text(encoding='utf-8')
    assert 'name: ready2rip-appimage-${{ matrix.arch }}' in text
    assert 'name: ready2rip-deb-rpm-${{ matrix.arch }}' in text
