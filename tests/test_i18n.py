# SPDX-License-Identifier: GPL-3.0-or-later
"""Gettext wiring, catalog lookup, POTFILES, and f-string extraction safety."""

from __future__ import annotations

import ast
import gettext
import struct
from pathlib import Path

import pytest

from ready2rip.i18n import C_, _, init_i18n, ngettext

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src' / 'ready2rip'
POTFILES = ROOT / 'po' / 'POTFILES.in'


def _write_mo(path: Path, messages: dict[bytes, bytes]) -> None:
    """Write a little-endian GNU .mo catalog (no hash table)."""
    items = sorted(messages.items())
    ids = b''
    strs = b''
    id_offsets: list[tuple[int, int]] = []
    str_offsets: list[tuple[int, int]] = []
    for msgid, msgstr in items:
        id_offsets.append((len(msgid), len(ids)))
        ids += msgid + b'\0'
        str_offsets.append((len(msgstr), len(strs)))
        strs += msgstr + b'\0'
    keystart = 7 * 4
    valuestart = keystart + len(items) * 8
    id_data = valuestart + len(items) * 8
    str_data = id_data + len(ids)
    output = struct.pack(
        '<Iiiiiii',
        0x950412DE,
        0,
        len(items),
        keystart,
        valuestart,
        0,
        0,
    )
    for length, offset in id_offsets:
        output += struct.pack('<ii', length, id_data + offset)
    for length, offset in str_offsets:
        output += struct.pack('<ii', length, str_data + offset)
    path.write_bytes(output + ids + strs)


def _reset_gettext() -> None:
    translations = getattr(gettext, '_translations', None)
    if isinstance(translations, dict):
        translations.clear()


@pytest.fixture(autouse=True)
def _english_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('READY2RIP_LOCALEDIR', raising=False)
    monkeypatch.delenv('LANGUAGE', raising=False)
    _reset_gettext()
    init_i18n()


def test_uninstalled_lookups_return_english() -> None:
    init_i18n()
    assert _('No Disc') == 'No Disc'
    assert ngettext('{n} track', '{n} tracks', 1) == '{n} track'
    assert ngettext('{n} track', '{n} tracks', 2) == '{n} tracks'
    assert C_('button', 'Rip') == 'Rip'
    assert C_('button', 'Cancel') == 'Cancel'


def test_temporary_catalog_translates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    localedir = tmp_path / 'locale'
    catalog = localedir / 'xx' / 'LC_MESSAGES'
    catalog.mkdir(parents=True)
    header = (
        b'Content-Type: text/plain; charset=UTF-8\nPlural-Forms: nplurals=2; plural=(n != 1);\n'
    )
    _write_mo(
        catalog / 'ready2rip.mo',
        {
            b'': header,
            b'No Disc': b'Sen disko',
            b'{n} track\x00{n} tracks': b'{n} pista\x00{n} pistak',
            b'button\x04Rip': b'Extraer',
            b'button\x04Cancel': b'Utzi',
        },
    )
    monkeypatch.setenv('READY2RIP_LOCALEDIR', str(localedir))
    monkeypatch.setenv('LANGUAGE', 'xx')
    _reset_gettext()
    init_i18n()
    assert _('No Disc') == 'Sen disko'
    assert ngettext('{n} track', '{n} tracks', 1) == '{n} pista'
    assert ngettext('{n} track', '{n} tracks', 3) == '{n} pistak'
    assert C_('button', 'Rip') == 'Extraer'
    assert C_('button', 'Cancel') == 'Utzi'


def test_potfiles_paths_exist() -> None:
    missing: list[str] = []
    listed = 0
    for raw in POTFILES.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        listed += 1
        if not (ROOT / line).is_file():
            missing.append(line)
    assert listed > 0
    assert missing == []


def test_no_translated_fstrings() -> None:
    offenders: list[str] = []
    wrappers = {'_', 'ngettext', 'C_', 'N_', 'gettext', 'pgettext'}
    for path in SRC.rglob('*.py'):
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else None
            if name not in wrappers:
                continue
            first = node.args[0]
            if isinstance(first, ast.JoinedStr):
                offenders.append(f'{path.relative_to(ROOT)}:{node.lineno}')
            if (
                name == 'ngettext'
                and len(node.args) > 1
                and isinstance(node.args[1], ast.JoinedStr)
            ):
                offenders.append(f'{path.relative_to(ROOT)}:{node.lineno}')
            if name == 'C_' and len(node.args) > 1 and isinstance(node.args[1], ast.JoinedStr):
                offenders.append(f'{path.relative_to(ROOT)}:{node.lineno}')
    assert offenders == []
