# SPDX-License-Identifier: GPL-3.0-or-later
"""Post-rip summary dialog layout and responses."""

from __future__ import annotations

from pathlib import Path

import pytest

from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.rip.finish import format_elapsed, summary_result_text

SRC = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip' / 'ui' / 'rip_summary.py'


def test_rip_summary_source_uses_alert_dialog() -> None:
    text = SRC.read_text(encoding='utf-8')
    assert 'Adw.AlertDialog' in text
    assert 'Adw.Dialog()' not in text
    assert 'follows_content_size' not in text
    assert 'use_markup=False' in text
    assert "dialog.add_response('done', _('Done'))" in text
    assert "dialog.add_response('open', _('Open Folder'))" in text
    assert "dialog.set_close_response('done')" in text


def _gtk():
    gi = pytest.importorskip('gi')
    try:
        gi.require_version('Gtk', '4.0')
        gi.require_version('Adw', '1')
        from gi.repository import Adw, Gtk
    except (ImportError, ValueError):
        pytest.skip('GTK 4 / libadwaita not available')
    if not Gtk.init_check():
        pytest.skip('No display')
    Adw.init()
    return Adw, Gtk


def _present(**kwargs):
    Adw, Gtk = _gtk()
    from ready2rip.ui.rip_summary import present_rip_summary

    parent = Gtk.Window()
    opened: list[str] = []
    defaults = dict(
        outcome='verified',
        album_title='Kind of Blue',
        track_count=5,
        issue_tracks=[],
        elapsed_s=72,
        album=None,
        folder='/music/Kind of Blue',
        open_folder=opened.append,
    )
    defaults.update(kwargs)
    dialog = present_rip_summary(parent, **defaults)
    return Adw, Gtk, dialog, opened


def test_rip_summary_clean_rip_is_alert_dialog() -> None:
    Adw, _Gtk, dialog, _opened = _present()
    assert isinstance(dialog, Adw.AlertDialog)
    assert dialog.get_heading() == 'Rip Complete'
    expected = (
        f'Kind of Blue\n{summary_result_text("verified", track_count=5)} · {format_elapsed(72)}'
    )
    assert dialog.get_body() == expected
    assert dialog.get_extra_child() is None
    assert dialog.has_response('done')
    assert dialog.has_response('open')
    assert dialog.get_close_response() == 'done'
    assert dialog.get_default_response() == 'open'
    assert dialog.get_response_appearance('open') == Adw.ResponseAppearance.SUGGESTED
    dialog.close()


def test_rip_summary_without_folder_defaults_to_done() -> None:
    _Adw, _Gtk, dialog, _opened = _present(folder=None, album_title='')
    assert dialog.get_heading() == 'Rip Complete'
    assert dialog.get_body().startswith('Audio CD\n')
    assert dialog.has_response('done')
    assert not dialog.has_response('open')
    assert dialog.get_default_response() == 'done'
    assert dialog.get_close_response() == 'done'
    dialog.close()


def test_rip_summary_warnings_lists_issue_tracks_without_markup() -> None:
    Adw, Gtk, dialog, opened = _present(
        outcome='warnings',
        issue_tracks=[2, 4],
        album=AlbumMetadata(
            title='Kind of Blue',
            artist='Miles Davis',
            tracks=[
                TrackMetadata(number=2, title='Freddie Freeloader & Co'),
                TrackMetadata(number=4, title='All Blues'),
            ],
        ),
    )
    assert dialog.get_heading() == 'Rip Finished with Warnings'
    extra = dialog.get_extra_child()
    assert isinstance(extra, Gtk.ScrolledWindow)
    hpolicy, _vpolicy = extra.get_policy()
    assert hpolicy == Gtk.PolicyType.NEVER
    assert extra.get_propagate_natural_height() is True
    assert extra.get_max_content_height() == 220
    group = extra.get_child()
    if isinstance(group, Gtk.Viewport):
        group = group.get_child()
    assert isinstance(group, Adw.PreferencesGroup)
    assert group.get_title() == 'Tracks with Issues'
    rows = []
    child = group.get_first_child()
    # Walk the group for action rows; titles must stay literal, including '&'.
    stack = [group]
    while stack:
        widget = stack.pop()
        if isinstance(widget, Adw.ActionRow):
            rows.append(widget)
            continue
        child = widget.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()
    titles = [row.get_title() for row in rows]
    assert any('Freddie Freeloader & Co' in title for title in titles)
    assert all(row.get_use_markup() is False for row in rows)
    dialog.emit('response', 'done')
    assert opened == []
    dialog.emit('response', 'open')
    assert opened == ['/music/Kind of Blue']
    dialog.close()
