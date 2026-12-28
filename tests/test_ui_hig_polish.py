# SPDX-License-Identifier: GPL-3.0-or-later
"""HIG polish: modern CSS, shortcuts, labels, and dialog copy."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from ready2rip.window_styles import window_css

SRC = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip'


def test_modern_window_css_keeps_sidebar_variables() -> None:
    css = window_css()
    assert 'var(--sidebar-bg-color)' in css
    assert 'var(--sidebar-backdrop-color)' in css
    assert 'color-mix(' in css
    assert '@sidebar_bg_color' not in css
    assert 'alpha(' not in css


def test_alert_and_small_copy_use_title_case() -> None:
    rip = (SRC / 'ui' / 'window_rip.py').read_text(encoding='utf-8')
    metadata = (SRC / 'ui' / 'window_metadata.py').read_text(encoding='utf-8')
    prefs = (SRC / 'ui' / 'prefs_controller.py').read_text(encoding='utf-8')
    assert "heading=_('Stop Ripping?')" in rip
    assert "heading=_('Replace Existing Files?')" in rip
    assert 'Stop ripping?' not in rip
    assert 'Replace existing files?' not in rip
    assert 'Lyrics found for {count} track' in metadata
    assert 'Lyrics found for {count} tracks' in metadata
    assert 'track(s)' not in metadata
    assert "_('All Files')" in metadata
    assert "_('Choose Folder')" in prefs


def _css_errors(css: str) -> list[str]:
    gi = pytest.importorskip('gi')
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk

    if not Gtk.init_check():
        pytest.skip('GTK display is unavailable')
    errors: list[str] = []
    provider = Gtk.CssProvider()

    def on_error(_provider, _section, error) -> None:
        errors.append(str(error))

    provider.connect('parsing-error', on_error)
    provider.load_from_string(css)
    return errors


def test_runtime_stylesheet_parses_without_theme_errors() -> None:
    assert _css_errors(window_css()) == []


@pytest.fixture
def gtk_ready():
    os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
    os.environ.setdefault('GTK_A11Y', 'none')
    gi = pytest.importorskip('gi')
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, Gtk

    if not Gtk.init_check():
        pytest.skip('GTK display is unavailable')
    Adw.init()
    return Gtk, Adw


def _walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


def test_shortcuts_dialog_lists_the_same_accelerators(gtk_ready) -> None:
    _Gtk, Adw = gtk_ready
    import ready2rip.shortcuts as shortcuts

    dialog = shortcuts._adw_shortcuts_dialog()
    assert isinstance(dialog, Adw.ShortcutsDialog)
    sections = shortcuts._shortcuts_sections()
    assert all(isinstance(section, Adw.ShortcutsSection) for section in sections)
    labels = []
    titles = []
    for section in sections:
        titles.append(section.get_title())
        for index in range(section.get_n_items()):
            item = section.get_item(index)
            assert isinstance(item, Adw.ShortcutsItem)
            labels.append(item.get_accelerator())
    expected = [accel for _title, rows in shortcuts._GROUPS for _name, accel in rows]
    assert labels == expected
    assert titles == ['General', 'Disc']


def test_loading_spinner_is_adw_spinner(gtk_ready) -> None:
    _Gtk, Adw = gtk_ready
    from ready2rip.ui.widgets import loading_spinner

    spinner = loading_spinner()
    assert isinstance(spinner, Adw.Spinner)


def test_main_window_uses_multi_layout_view(gtk_ready) -> None:
    _Gtk, Adw = gtk_ready
    from ready2rip.window import Ready2RipWindow

    application = Adw.Application(application_id='io.github.gnostiko.ready2rip.HigPolish')
    application.register(None)
    Ready2RipWindow._deferred_startup = lambda self: False
    win = Ready2RipWindow(application=application)
    try:
        assert isinstance(win._art_layout_view, Adw.MultiLayoutView)
        assert win._art_layout_view.get_layout_name() in {'wide', 'narrow'}
    finally:
        win.destroy()


def test_track_controls_expose_accessible_labels(gtk_ready) -> None:
    from ready2rip.ui.album_edit import (
        make_track_column_header,
        make_track_edit_row,
        track_field_label,
        track_include_label,
    )

    class _Window:
        def __init__(self) -> None:
            self._track_select_all = None
            self._track_lead_size = SimpleNamespace(add_widget=lambda *_: None)
            self._track_header_fields = None
            self._track_field_grids = []
            self._track_extras_size = SimpleNamespace(add_widget=lambda *_: None)
            self._track_lyrics_size = SimpleNamespace(add_widget=lambda *_: None)
            self._track_dur_size = SimpleNamespace(add_widget=lambda *_: None)
            self._track_status_size = SimpleNamespace(add_widget=lambda *_: None)
            self._track_credit_expanders = {}
            self._track_lyrics_buttons = {}
            self._track_lyrics_extras_buttons = {}
            self._track_checks = {}
            self._track_title_entries = {}
            self._track_artist_entries = {}
            self._track_title_labels = {}
            self._track_artist_labels = {}
            self._track_status_labels = {}
            self._track_title_fields = {}
            self._track_artist_fields = {}
            self._track_composer_entries = {}
            self._track_composer_labels = {}
            self._track_composer_fields = {}
            self._track_credit_entries = {}
            self._track_credit_labels = {}
            self._track_data_rows = {}
            self._track_credit_revealers = {}

        def _on_select_all_toggled(self, *_args) -> None:
            return None

        def _on_track_check_toggled(self, *_args) -> None:
            return None

        def _on_track_field_changed(self, *_args) -> None:
            return None

        def _on_track_entry_enter(self, *_args) -> None:
            return None

        def _make_lyrics_popover(self, *_args):
            return None

        def get_display(self):
            return None

    window = _Window()
    make_track_column_header(window)
    assert window._track_select_all.ready2rip_accessible_label == 'Select all tracks'
    make_track_edit_row(
        window,
        1,
        title='O Fortuna',
        artist='Carl Orff',
        composer='Carl Orff',
        duration_label='2:40',
        show_credits=True,
    )
    check = window._track_checks[1]
    assert check.ready2rip_accessible_label == track_include_label(1, 'O Fortuna')
    assert 'Include track 01' in check.ready2rip_accessible_label
    assert 'O Fortuna' in check.ready2rip_accessible_label
    assert window._track_title_entries[1].ready2rip_accessible_label == track_field_label(
        1, 'title'
    )
    assert window._track_artist_entries[1].ready2rip_accessible_label == 'Track 01 artist'
    assert window._track_composer_entries[1].ready2rip_accessible_label == 'Track 01 composer'
    assert window._track_status_labels[1].ready2rip_accessible_label == 'Verify track 01'
    assert window._track_lyrics_buttons[1].ready2rip_accessible_label == 'Lyrics for track 01'
    assert (
        window._track_credit_expanders[1].ready2rip_accessible_label == 'Show extras for track 01'
    )


def test_setup_dialog_manual_page_uses_navigation(gtk_ready, monkeypatch) -> None:
    Gtk, Adw = gtk_ready
    from ready2rip.disc.drive_status import DriveTrayState
    from ready2rip.disc.enumerate import OpticalDrive
    from ready2rip.drive_profiles import dump_drive_profiles
    from ready2rip.setup_dialog import DriveSetupDialog

    drive = OpticalDrive(
        device='/dev/sr0',
        name='sr0',
        vendor='ASUS',
        model='BW-16D1HT',
        rev='A1',
        serial='',
        key='ASUS:BW-16D1HT',
        label='ASUS BW-16D1HT',
    )
    store = SimpleNamespace(
        get=lambda: SimpleNamespace(
            device=drive.device,
            drive_profiles=dump_drive_profiles(
                {'version': 1, 'selected': drive.key, 'profiles': {}}
            ),
            drive_sample_offset=0,
            drive_offset_configured=False,
            drive_offset_device='',
        ),
        update=lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        'ready2rip.setup_dialog.enumerate_optical_drives',
        lambda **_kwargs: [drive],
    )
    monkeypatch.setattr(
        'ready2rip.setup_dialog.query_drive_status',
        lambda _device: SimpleNamespace(state=DriveTrayState.NO_DISC),
    )
    dialog = DriveSetupDialog(store)
    try:
        assert isinstance(dialog.get_child(), Adw.NavigationView)
        intro_scroll = dialog._stack.get_child_by_name('intro')
        assert isinstance(intro_scroll, Gtk.ScrolledWindow)
        assert intro_scroll.get_propagate_natural_height() is False
        assert intro_scroll.get_policy()[0] == Gtk.PolicyType.NEVER
        viewport = intro_scroll.get_child()
        clamp = viewport.get_child() if isinstance(viewport, Gtk.Viewport) else viewport
        assert isinstance(clamp, Adw.Clamp)
        assert clamp.get_maximum_size() == 360
        dialog.apply_tray_status(DriveTrayState.DISC_OK)
        assert dialog.get_default_widget() is dialog._detect_btn

        dialog._on_manual()
        assert dialog.visible_page() == 'manual'
        assert dialog.get_default_widget() is dialog._save_manual_btn
        manual_labels = []
        for widget in _walk(dialog._manual_page):
            if isinstance(widget, Gtk.Label) and widget.has_css_class('title-2'):
                manual_labels.append(widget.get_label())
            if isinstance(widget, Adw.WindowTitle):
                assert widget.get_title() == 'Sample Offset'
        assert 'Sample Offset' not in manual_labels
        body = [
            widget.get_label()
            for widget in _walk(dialog._manual_page)
            if isinstance(widget, Gtk.Label)
        ]
        assert any('already know it' in (text or '') for text in body)

        dialog._on_back()
        assert dialog.visible_page() == 'intro'
        dialog.show_confirmed(6)
        assert dialog.get_default_widget() is dialog._done_btn
    finally:
        dialog.close()
