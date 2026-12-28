# SPDX-License-Identifier: GPL-3.0-or-later
"""Post-rip summary dialog layout and responses."""

from __future__ import annotations

import pytest

from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.rip.finish import format_elapsed, summary_result_text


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


def _walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


def _rows(dialog):
    Adw, Gtk = _gtk()
    extra = dialog.get_extra_child()
    assert isinstance(extra, Gtk.ScrolledWindow)
    listbox = extra.get_child()
    if isinstance(listbox, Gtk.Viewport):
        listbox = listbox.get_child()
    assert isinstance(listbox, Gtk.ListBox)
    assert listbox.has_css_class('boxed-list')
    assert not any(isinstance(w, Adw.PreferencesGroup) for w in _walk(extra))
    assert not any(w.has_css_class('pill') for w in _walk(extra))
    return [w for w in _walk(listbox) if isinstance(w, Adw.ActionRow)]


def _label_with(row, css_class):
    _Adw, Gtk = _gtk()
    labels = [w for w in _walk(row) if isinstance(w, Gtk.Label) and w.has_css_class(css_class)]
    assert len(labels) == 1
    return labels[0]


def test_rip_summary_clean_rip_omits_track_list() -> None:
    from ready2rip.rip.outcome import STATUS_ACCURATERIP, STATUS_SECURE, TrackRipStatus

    _Adw, _Gtk, dialog, _opened = _present(
        outcome='saved',
        track_statuses=[
            TrackRipStatus(number=1, category=STATUS_ACCURATERIP, label='AccurateRip Verified'),
            TrackRipStatus(number=2, category=STATUS_SECURE, label='Secure'),
        ],
    )
    assert dialog.get_heading() == 'Rip Complete'
    assert dialog.get_extra_child() is None
    dialog.close()


def test_rip_summary_warnings_lists_issue_tracks_without_markup() -> None:
    _Adw, Gtk, dialog, opened = _present(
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
    rows = _rows(dialog)
    assert [row.get_title() for row in rows] == ['Freddie Freeloader & Co', 'All Blues']
    assert all(row.get_use_markup() is False for row in rows)
    prefix = _label_with(rows[0], 'numeric')
    assert prefix.get_label() == '02'
    assert prefix.has_css_class('dim-label')
    assert prefix.get_valign() == Gtk.Align.CENTER
    assert _label_with(rows[0], 'caption').has_css_class('warning')
    dialog.emit('response', 'done')
    assert opened == []
    dialog.emit('response', 'open')
    assert opened == ['/music/Kind of Blue']
    dialog.close()


def test_rip_summary_marks_issue_tracks_among_statuses() -> None:
    from ready2rip.rip.outcome import STATUS_RECOVERED, STATUS_SECURE, TrackRipStatus

    _Adw, _Gtk, dialog, _opened = _present(
        outcome='warnings',
        issue_tracks=[2, 3],
        track_statuses=[
            TrackRipStatus(number=1, category=STATUS_SECURE, label='Secure'),
            TrackRipStatus(number=2, category=STATUS_SECURE, label='Secure'),
            TrackRipStatus(number=3, category=STATUS_RECOVERED, label='Recovered', truncated=True),
        ],
    )
    rows = _rows(dialog)
    assert {row.get_title(): row.get_subtitle() for row in rows} == {
        'Track 2': 'Read issues',
        'Track 3': 'Recovery truncated',
    }
    assert all(_label_with(row, 'caption').has_css_class('warning') for row in rows)
    dialog.close()


def test_rip_summary_failed_rip_lists_only_attention_tracks() -> None:
    from ready2rip.rip.outcome import (
        STATUS_BURST,
        STATUS_FAILED,
        STATUS_SECURE,
        STATUS_UNVERIFIED,
        TrackRipStatus,
    )

    _Adw, _Gtk, dialog, _opened = _present(
        outcome='failed',
        track_count=4,
        album=AlbumMetadata(
            title='Kind of Blue',
            artist='Miles Davis',
            tracks=[TrackMetadata(number=2, title='Freddie Freeloader')],
        ),
        track_statuses=[
            TrackRipStatus(number=1, category=STATUS_SECURE, label='Secure'),
            TrackRipStatus(number=2, category=STATUS_FAILED, label='Failed'),
            TrackRipStatus(number=3, category=STATUS_BURST, label='Burst'),
            TrackRipStatus(number=4, category=STATUS_UNVERIFIED, label='Not verified'),
        ],
        retry_label='Retry in Recovery',
        on_retry=lambda: None,
    )
    assert dialog.get_heading() == 'Rip Failed'
    assert dialog.get_body() == f'Kind of Blue\n1 of 4 tracks failed · {format_elapsed(72)}'
    assert 'Rip Failed' not in dialog.get_body()
    rows = _rows(dialog)
    assert [row.get_title() for row in rows] == ['Freddie Freeloader', 'Track 3', 'Track 4']
    suffixes = [_label_with(row, 'caption') for row in rows]
    assert suffixes[0].get_label() == 'Failed'
    assert suffixes[0].has_css_class('error')
    assert suffixes[1].has_css_class('warning')
    assert suffixes[2].has_css_class('warning')
    assert dialog.get_response_label('retry') == 'Retry in Recovery'
    dialog.close()


def test_rip_summary_failed_without_failed_tracks_does_not_repeat_heading() -> None:
    _Adw, _Gtk, dialog, _opened = _present(outcome='failed', track_count=0)
    assert dialog.get_heading() == 'Rip Failed'
    assert dialog.get_body() == f'Kind of Blue\nRip did not finish · {format_elapsed(72)}'
    assert dialog.get_extra_child() is None
    dialog.close()


def test_rip_summary_status_css_classes() -> None:
    _gtk()
    from ready2rip.rip.outcome import STATUS_ACCURATERIP, STATUS_RECOVERED, STATUS_SECURE
    from ready2rip.ui.rip_summary import _status_css_class

    assert _status_css_class(STATUS_ACCURATERIP) == 'success'
    assert _status_css_class(STATUS_SECURE) == 'success'
    assert _status_css_class(STATUS_RECOVERED) == 'warning'
    assert _status_css_class('other') == 'dim-label'


def test_retry_button_labels_are_short() -> None:
    _gtk()
    from ready2rip.rip.finish import RetryEscalation
    from ready2rip.ui.window_rip import _retry_button_label

    for mode, expected in (('recovery', 'Retry in Recovery'), ('burst', 'Retry in Burst')):
        escalation = RetryEscalation(label='Long label', rip_mode=mode, track_numbers=[1])
        assert _retry_button_label(escalation) == expected


def test_rip_notification_uses_album_art_when_present(monkeypatch) -> None:
    _gtk()
    from types import SimpleNamespace

    from gi.repository import Gio

    from ready2rip.rip.engine_types import RipResult
    from ready2rip.ui import window_rip

    icons: list = []

    class FakeNotification:
        def set_body(self, _body):
            pass

        def set_icon(self, icon):
            icons.append(icon)

        def set_default_action(self, _action):
            pass

        def add_button(self, *_args):
            pass

    sent: list = []
    app = SimpleNamespace(send_notification=lambda _id, note: sent.append(note))
    host = SimpleNamespace(
        is_active=lambda: False,
        get_application=lambda: app,
        _album=None,
        _artwork=SimpleNamespace(data=b'cover-bytes'),
        _artwork_embed=None,
        _rip_outcome_bits=lambda _result: ('saved', 1, []),
        _rip_output_folder=lambda _result: None,
    )
    host._notify_rip_finished = lambda **kw: window_rip.RipActions._notify_rip_finished(host, **kw)
    monkeypatch.setattr(
        window_rip,
        'Gio',
        SimpleNamespace(
            Notification=SimpleNamespace(new=lambda _title: FakeNotification()),
            BytesIcon=Gio.BytesIcon,
        ),
    )
    window_rip.RipActions._notify_rip_outcome(host, RipResult(success=True))
    assert len(icons) == 1
    assert isinstance(icons[0], Gio.BytesIcon)
    assert icons[0].get_bytes().get_data() == b'cover-bytes'

    host._artwork = None
    window_rip.RipActions._notify_rip_outcome(host, RipResult(success=True))
    assert len(sent) == 2
    assert len(icons) == 1
