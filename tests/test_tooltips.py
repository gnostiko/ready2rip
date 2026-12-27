# SPDX-License-Identifier: GPL-3.0-or-later
"""Main-window tooltip policy (gi-free, reads the sources).

Tooltips belong on icon-only buttons and icons, and on dim captions or badges
whose meaning is not obvious. Never on rows, boxes or pictures, and never just
repeating visible text. Fragments are short, start with a capital and have no
trailing period; icon buttons with a shortcut name it. The primary menu
tooltip is "Main Menu".
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from ready2rip.ui.header_state import rip_button_state

SRC = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip'
UI = SRC / 'window.ui'

# Main-window modules (Preferences builders are excluded on purpose).
MAIN_FILES = (
    SRC / 'ui' / 'album_edit.py',
    SRC / 'ui' / 'release_details.py',
    SRC / 'ui' / 'window_metadata.py',
    SRC / 'ui' / 'header_state.py',
)

TIP_CALL = re.compile(r'set_tooltip_text\(\s*(f?)(["\'])(.*?)\2', re.S)


def _accels() -> dict[str, str]:
    text = (SRC / 'application.py').read_text(encoding='utf-8')
    found = re.findall(r"set_accels_for_action\('(win\.[a-z-]+)', \['([^']+)'\]\)", text)
    return {action: accel for action, accel in found}


def _label(accel: str) -> str:
    """'<primary>e' -> 'Ctrl+E'."""
    key = accel.replace('<primary>', '')
    return 'Ctrl+' + key.upper()


def _template_tooltips() -> dict[str, str]:
    root = ET.parse(UI).getroot()
    out = {}
    for obj in root.iter('object'):
        for prop in obj.findall('property'):
            if prop.get('name') == 'tooltip-text':
                out[obj.get('id') or obj.get('class')] = prop.text or ''
    return out


def test_template_tooltips_only_on_buttons_and_name_their_shortcut() -> None:
    tips = _template_tooltips()
    assert set(tips) == {
        'rip_button',
        'eject_button',
        'find_release_button',
        'menu_button',
        'cover_menu_button',
    }
    accels = _accels()
    assert tips['eject_button'] == f'Eject Disc ({_label(accels["win.eject"])})'
    assert tips['find_release_button'] == f'Find Release ({_label(accels["win.find-release"])})'
    assert tips['menu_button'] == 'Main Menu'
    assert tips['cover_menu_button'] == 'Edit Cover'
    # No ellipsis in a tooltip; the album picture has none at all.
    assert all('…' not in tip and not tip.endswith('.') for tip in tips.values())
    assert 'cover_picture' not in tips


def test_rip_button_tooltips_follow_the_shortcut() -> None:
    accel = _label(_accels()['win.rip'])
    ready = rip_button_state(ripping=False, has_disc=True, selected_tracks=3)
    assert ready.tooltip == f'Rip 3 selected tracks ({accel})'
    image = rip_button_state(ripping=False, has_disc=True, selected_tracks=0, copy_image=True)
    assert image.tooltip.endswith(f'({accel})')
    # A disabled button says why; Stop repeats its own label, so it has no tip.
    assert rip_button_state(ripping=False, has_disc=False, selected_tracks=0).tooltip
    assert rip_button_state(ripping=True, has_disc=True, selected_tracks=3).tooltip == ''


def test_shortcut_labels_match_the_shortcuts_dialog() -> None:
    shortcuts = (SRC / 'shortcuts.py').read_text(encoding='utf-8')
    assert "(N_('Main Menu'), 'F10')" in shortcuts
    for name, action in (('Find Release', 'win.find-release'), ('Eject Disc', 'win.eject')):
        assert f"(N_('{name}'), '{_accels()[action]}')" in shortcuts


def test_no_tooltips_on_rows_containers_or_big_areas() -> None:
    forbidden = re.compile(
        r'(row|_row|group|box|panel|revealer|picture|grid|field)\.set_tooltip_text'
    )
    for path in MAIN_FILES:
        text = path.read_text(encoding='utf-8')
        assert not forbidden.search(text), path.name
    # Row hints that used to describe whole rows are gone.
    album = (SRC / 'ui' / 'album_edit.py').read_text(encoding='utf-8')
    for gone in (
        'Separate multiple',
        'YYYY, YYYY-MM',
        "'N/M'",
        'Track {number:02d} ·',
        'Edit track fields',
    ):
        assert gone not in album, gone
    details = (SRC / 'metadata' / 'release_details.py').read_text(encoding='utf-8')
    for gone in ('Record label', 'UPC or EAN', 'Two-letter code', 'Finer genres', 'e.g. Deluxe'):
        assert gone not in details, gone
    assert (
        'tooltip'
        not in (SRC / 'ui' / 'release_details.py')
        .read_text(encoding='utf-8')
        .split('def _add_id_row')[0]
    )


def test_tooltip_wording_is_short_sentence_case_without_a_period() -> None:
    for path in (*MAIN_FILES, SRC / 'ui' / 'window_rip.py'):
        text = path.read_text(encoding='utf-8')
        for _f, _q, tip in TIP_CALL.findall(text):
            if not tip or tip[0] == '{':
                continue
            assert tip[0].isupper(), (path.name, tip)
            assert not tip.endswith('.'), (path.name, tip)
            assert len(tip) <= 60, (path.name, tip)


def test_checkbox_and_extras_tooltips_are_short_and_consistent() -> None:
    album = (SRC / 'ui' / 'album_edit.py').read_text(encoding='utf-8')
    rip = (SRC / 'ui' / 'window_rip.py').read_text(encoding='utf-8')
    assert "select_all.set_tooltip_text(_('Select all tracks'))" in album
    assert "_('Include track {n}').format(n=f'{number:02d}')" in album
    assert "_('Include track {n}').format(n=f'{number:02d}')" in rip
    assert "'Select all tracks'" in rip
    assert (
        'Not used while Copy Image is on' in rip or "_('Unavailable while Copy Image is on')" in rip
    )
    assert "toggle.set_tooltip_text(_('Show extras'))" in album
    assert "_('Hide extras') if expanded else _('Show extras')" in album
    # The track number lives in the accessible label, not the tooltip.
    assert 'Show extras for track' in album


def test_cover_caption_tooltips_explain_the_numbers() -> None:
    window = (SRC / 'window.py').read_text(encoding='utf-8')
    assert "'Original cover size'" in window
    assert "'Cover size embedded in the Archive Format'" in window
    assert "'Cover size embedded in the Portable Copy'" in window
