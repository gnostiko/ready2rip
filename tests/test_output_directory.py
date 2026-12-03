# SPDX-License-Identifier: GPL-3.0-or-later
"""Output-folder repair and display helpers (requires PyGObject)."""

from __future__ import annotations

import pytest

gi = pytest.importorskip('gi')
gi.require_version('Gio', '2.0')
gi.require_version('GLib', '2.0')

from ready2rip.settings import display_output_directory, repair_doubled_output_directory

HOME = '/home/u'


def _missing(_path: str) -> bool:
    return False


def test_repair_doubled_default_suffix() -> None:
    raw = '/home/u/Music/Lossless/Ready2Rip/home/u/Music'
    assert repair_doubled_output_directory(raw, home=HOME, exists=_missing) == (
        '/home/u/Music/Lossless/Ready2Rip'
    )


def test_repair_keeps_existing_paths() -> None:
    raw = '/mnt/backup/home/u/Music'
    assert repair_doubled_output_directory(raw, home=HOME, exists=lambda _p: True) == raw


def test_repair_leaves_normal_paths() -> None:
    for raw in ('', '/home/u/Music', '/home/u/Music/Rips', '/media/disk/Rips'):
        assert repair_doubled_output_directory(raw, home=HOME, exists=_missing) == raw


def test_display_uses_tilde_for_home() -> None:
    assert display_output_directory('/home/u/Music/Rips', home=HOME) == '~/Music/Rips'
    assert display_output_directory('/home/u', home=HOME) == '~'
    assert display_output_directory('/home/user2/x', home=HOME) == '/home/user2/x'


def test_display_resolves_document_portal_paths() -> None:
    doc = '/run/user/1000/doc/ab12cd34/Rips'
    assert (
        display_output_directory(doc, home=HOME, host_path=lambda _p: '/home/u/NAS/Rips')
        == '~/NAS/Rips'
    )
    assert display_output_directory(doc, home=HOME, host_path=lambda _p: None) == 'Rips'
