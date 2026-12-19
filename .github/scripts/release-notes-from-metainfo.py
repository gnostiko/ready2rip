#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Print the current AppStream release blurb for ``gh release create --notes-file``."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
METAINFO = ROOT / 'data' / 'io.github.gnostiko.ready2rip.metainfo.xml.in'

_RELEASE = re.compile(
    r'<release\b[^>]*>\s*<description>\s*(.*?)\s*</description>',
    re.DOTALL,
)
_LI = re.compile(r'<li>\s*(.*?)\s*</li>', re.DOTALL)
_P = re.compile(r'<p>\s*(.*?)\s*</p>', re.DOTALL)


def _plain(fragment: str) -> str:
    text = re.sub(r'<[^>]+>', '', fragment)
    text = re.sub(r'\s+', ' ', text).strip()
    return re.sub(r'^\d+\.\d+\.\d+\s*:\s*', '', text)


def main() -> int:
    text = METAINFO.read_text(encoding='utf-8')
    match = _RELEASE.search(text)
    if not match:
        print('ready2rip release', end='')
        return 0
    body = match.group(1)
    items = [_plain(m.group(1)) for m in _LI.finditer(body)]
    items = [item for item in items if item]
    if items:
        print('\n'.join(f'- {item}' for item in items), end='')
        return 0
    para = _P.search(body)
    if not para:
        print('ready2rip release', end='')
        return 0
    print(_plain(para.group(1)), end='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
