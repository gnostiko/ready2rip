# SPDX-License-Identifier: GPL-3.0-or-later
"""Header bar: Rip/Stop button state and layout (no display needed)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from ready2rip.ui.header_state import rip_button_state

UI = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip' / 'window.ui'


def test_ripping_turns_into_destructive_stop() -> None:
    state = rip_button_state(ripping=True, has_disc=True, selected_tracks=3)
    assert (state.page, state.sensitive, state.destructive) == ('stop', True, True)
    assert state.tooltip == ''  # the button already says Stop


@pytest.mark.parametrize(
    ('kwargs', 'sensitive', 'tooltip'),
    [
        ({'has_disc': False, 'selected_tracks': 0}, False, 'Insert an audio CD to rip it'),
        ({'has_disc': True, 'selected_tracks': 0}, False, 'Select at least one track to rip'),
        ({'has_disc': True, 'selected_tracks': 1}, True, 'Rip 1 selected track (Ctrl+R)'),
        ({'has_disc': True, 'selected_tracks': 11}, True, 'Rip 11 selected tracks (Ctrl+R)'),
        (
            {'has_disc': True, 'selected_tracks': 0, 'copy_image': True},
            True,
            'Rip the whole disc as an image (Ctrl+R)',
        ),
    ],
)
def test_idle_states_explain_why(kwargs, sensitive, tooltip) -> None:
    state = rip_button_state(ripping=False, **kwargs)
    assert state.page == 'rip'
    assert state.destructive is False
    assert state.sensitive is sensitive
    assert state.tooltip == tooltip


def _header_children(pack_type: str) -> list[str]:
    root = ET.parse(UI).getroot()
    header = next(o for o in root.iter('object') if o.get('class') == 'AdwHeaderBar')
    ids = []
    for child in header.findall('child'):
        if child.get('type') == pack_type:
            obj = child.find('object')
            ids.append(obj.get('id'))
    return ids


def test_rip_and_eject_at_header_start_and_no_search_button() -> None:
    assert _header_children('start') == ['rip_button', 'eject_button', 'find_release_button']
    assert _header_children('end') == ['menu_button']
    text = UI.read_text(encoding='utf-8')
    assert 'lookup_button' not in text
    root = ET.parse(UI).getroot()
    stack = next(o for o in root.iter('object') if o.get('id') == 'rip_button_stack')
    homogeneous = {p.get('name'): p.text for p in stack.findall('property')}
    assert (homogeneous.get('hhomogeneous') or '').lower() == 'true'


def test_primary_menu_has_find_release_and_eject() -> None:
    pytest.importorskip('gi')
    from ready2rip.application import Application

    menu = Application.build_primary_menu(None)
    section = menu.get_item_link(0, 'section')
    items = [
        section.get_item_attribute_value(i, 'action', None).get_string()
        for i in range(section.get_n_items())
    ]
    assert items == ['win.find-release', 'win.eject']
    labels = []
    for index in range(menu.get_n_items()):
        section = menu.get_item_link(index, 'section')
        if section is None:
            continue
        for item in range(section.get_n_items()):
            label = section.get_item_attribute_value(item, 'label', None)
            if label is not None:
                labels.append(label.get_string())
    assert not any('Quit' in label for label in labels)


def test_shortcuts_list_find_release_and_eject() -> None:
    text = (UI.parent / 'shortcuts.py').read_text(encoding='utf-8')
    assert "N_('Find Release'), '<primary>f'" in text
    assert "N_('Eject Disc'), '<primary>e'" in text
    assert "N_('Select All Tracks'), '<primary>a'" in text
    assert "N_('Deselect All Tracks'), '<shift><primary>a'" in text


def test_find_release_is_header_icon_not_album_suffix() -> None:
    text = UI.read_text(encoding='utf-8')
    assert 'id="find_release_button"' in text
    assert 'system-search-symbolic' in text
    assert 'media-optical-cd-audio-symbolic' not in text
    album_ui = (UI.parent / 'ui' / 'album_edit.py').read_text(encoding='utf-8')
    window = (UI.parent / 'window.py').read_text(encoding='utf-8')
    assert 'Find Release' not in album_ui
    assert "label='Find Release…" not in window
    assert '_setup_find_release_button' not in window
    assert 'album_edit_group.set_header_suffix' not in window
