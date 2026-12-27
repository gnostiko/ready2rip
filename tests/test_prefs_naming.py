# SPDX-License-Identifier: GPL-3.0-or-later
"""Album folder and filename template editors."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
os.environ.setdefault('GTK_A11Y', 'none')

gi = pytest.importorskip('gi')
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gdk

from ready2rip.naming import FILENAME_TOKENS, KIND_FILENAME
from ready2rip.paths import DEFAULT_FILENAME_TEMPLATE, FILENAME_SCHEMES, scheme_index
from ready2rip.ui.prefs_naming import TemplateEditor


class _Store:
    def __init__(self) -> None:
        self.filename_template = DEFAULT_FILENAME_TEMPLATE
        self.album_folder_template = '{album}'
        self.encode_format = 'flac'
        self.artist_style = 'album'

    def get(self):
        return self

    def update(self, **kwargs) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)


def _editor():
    display = Gdk.Display.get_default()
    if display is None:
        pytest.skip('GTK display is unavailable')
    if not Adw.is_initialized():
        Adw.init()
    store = _Store()
    window = SimpleNamespace(
        store=store,
        get_display=lambda: display,
        naming_section=SimpleNamespace(refresh=lambda: None),
        _album=None,
    )
    group = Adw.PreferencesGroup()
    editor = TemplateEditor(
        window,  # type: ignore[arg-type]
        kind=KIND_FILENAME,
        group=group,
        schemes=FILENAME_SCHEMES,
        tokens=FILENAME_TOKENS,
        store_key='filename_template',
        default_template=DEFAULT_FILENAME_TEMPLATE,
        help_text='help',
        help_label='help',
    )
    return editor, store


def test_template_editor_loads_preset_and_saves_custom() -> None:
    editor, store = _editor()
    editor.load(DEFAULT_FILENAME_TEMPLATE)
    assert editor.on_custom is False
    assert editor.entry.get_visible() is False

    custom_index = scheme_index(FILENAME_SCHEMES, 'not-a-preset')
    editor.combo.set_selected(custom_index)
    assert editor.on_custom is True
    editor.entry.set_text('{track:02d} {title}')
    assert store.filename_template == '{track:02d} {title}'
    assert editor.error is None


def test_invalid_custom_template_is_not_saved() -> None:
    editor, store = _editor()
    editor.load('{title}')
    before = store.filename_template
    editor.entry.set_text('{title}/bad')
    assert editor.error
    assert store.filename_template == before
