# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless smoke: window + auto-lookup + Find Release apply/undo on real libadwaita."""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
os.environ.setdefault('GTK_A11Y', 'none')

import pytest

gi = pytest.importorskip('gi')
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

import ready2rip.ui.window_metadata as meta
import ready2rip.window as window_mod
from ready2rip.disc.discid_util import identifiers_from_disc
from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.metadata.release_search import MatchLevel, ReleaseCandidate

UI = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip' / 'ui'


def _disc() -> DiscInfo:
    tracks, start = [], 150
    for n in range(1, 12):
        tracks.append(TrackInfo(n, 75 * 200, start))
        start += 75 * 200
    return DiscInfo('/dev/sr0', tracks, leadout_lba=start)


def _tracks() -> list[TrackMetadata]:
    return [TrackMetadata(n, f'Track {n}', 'Gojira') for n in range(1, 12)]


def _album(title: str = 'Fortitude') -> AlbumMetadata:
    return AlbumMetadata(
        title=title,
        artist='Gojira',
        date='2021-04-30',
        source='musicbrainz',
        musicbrainz_release_id='3f1d2b8e-6c0a-4b55-9a51-0d6c8e2f7a10',
        tracks=_tracks(),
    )


def _candidate(rid: str, match: MatchLevel, album: AlbumMetadata | None = None) -> ReleaseCandidate:
    return ReleaseCandidate(
        release_id=rid, title='Fortitude', artist='Gojira', match=match, album=album
    )


class _FakeClient:
    def __init__(self, candidates, album=None, albums=None, failing=(), **kw):
        self.candidates = list(candidates)
        self.album = album
        self.albums = dict(albums or {})
        self.failing = set(failing)
        self.loaded: list[str] = []
        self.cancelled = False
        self.lookups = 0
        self.loads = 0

    def cancel(self):
        self.cancelled = True

    def lookup_disc(self, ids, n):
        self.lookups += 1
        return list(self.candidates)

    def load_release(self, release_id, *a, **k):
        self.loads += 1
        self.loaded.append(release_id)
        if release_id in self.failing:
            raise meta.SearchError('HTTP 500')
        return self.albums.get(release_id, self.album)


def _iterate(ms: int = 500) -> None:
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def _wait_until(predicate, timeout_s: float = 3.0) -> None:
    """Pump the default GLib context until *predicate* is true."""
    deadline = time.monotonic() + timeout_s
    context = GLib.MainContext.default()
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f'condition not met within {timeout_s:.1f} s')


@pytest.fixture(scope='module')
def app():
    application = Adw.Application(application_id='io.github.gnostiko.ready2rip.Smoke')
    application.connect('activate', lambda *_: None)
    application.register(None)
    application.activate()
    window_mod.Ready2RipWindow._deferred_startup = lambda self: False
    yield application
    for win in list(application.get_windows()):
        win.destroy()


def _make_window(app):
    win = window_mod.Ready2RipWindow(application=app)
    win.set_default_size(800, 600)
    win.present()
    _iterate(150)
    return win


def _load(win) -> DiscInfo:
    info = _disc()
    win._disc = info
    win._ids = identifiers_from_disc(info)
    win._album = AlbumMetadata(title='', artist='', tracks=_tracks())
    win.stack.set_visible_child_name('disc')
    win._rebuild_track_list(info)
    win._fill_album_edit_fields(win._album)
    return info


A_ID = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
B_ID = 'bbbbbbbb-bbbb-4ccc-8ddd-eeeeeeeeeeee'


def test_single_exact_match_applies_without_popup(app, monkeypatch):
    win = _make_window(app)
    _load(win)
    album = _album()
    exact = _candidate(A_ID, MatchLevel.DISC_ID, album)
    toc = _candidate(B_ID, MatchLevel.TOC)  # weaker hits never turn it into a question
    client = _FakeClient([exact, toc], album=album)
    monkeypatch.setattr(meta, 'ReleaseSearchClient', lambda **k: client)
    win._start_metadata_lookup()
    _wait_until(lambda: win._album is not None and win._album.title == 'Fortitude')
    assert client.lookups == 1
    assert client.loaded == [A_ID]
    assert win._album is not None and win._album.title == 'Fortitude'
    assert win._release_picker is None and win._find_release_dialog is None
    win.destroy()


def test_several_matches_open_choose_release_popup(app, monkeypatch):
    win = _make_window(app)
    _load(win)
    a = _candidate(A_ID, MatchLevel.DISC_ID)
    b = _candidate(B_ID, MatchLevel.DISC_ID)
    a.status, b.status = 'Bootleg', 'Official'  # the official release is listed first
    client = _FakeClient([a, b], album=_album())
    monkeypatch.setattr(meta, 'ReleaseSearchClient', lambda **k: client)
    win._start_metadata_lookup()
    _wait_until(lambda: win._release_picker is not None)
    dialog = win._release_picker
    assert dialog is not None, 'several matches must open the pop-up (v0.5.7)'
    assert dialog.get_title() == 'Choose Release'
    assert [c.release_id for _chk, c in dialog._rows] == [B_ID, A_ID]
    assert dialog._rows[0][0].get_active()
    assert client.loads == 0, 'nothing is applied until the user chooses'
    assert win._album is None or win._album.title == ''
    win.destroy()


def test_popup_use_selected_loads_and_applies(app, monkeypatch):
    win = _make_window(app)
    _load(win)
    a = _candidate(A_ID, MatchLevel.DISC_ID)
    b = _candidate(B_ID, MatchLevel.DISC_ID)
    client = _FakeClient([a, b], albums={A_ID: _album('First'), B_ID: _album('Second')})
    monkeypatch.setattr(meta, 'ReleaseSearchClient', lambda **k: client)
    win._start_metadata_lookup()
    _wait_until(lambda: win._release_picker is not None)
    dialog = win._release_picker
    dialog._rows[1][0].set_active(True)  # choose the second row
    dialog._apply_btn.emit('clicked')
    _wait_until(lambda: win._album is not None and win._album.title == 'Second')
    assert client.loaded == [B_ID]
    assert win._album is not None and win._album.title == 'Second'
    assert win._release_picker is None
    win.destroy()


def test_popup_cancel_keeps_metadata_and_says_so(app, monkeypatch):
    win = _make_window(app)
    _load(win)
    seen: list[str] = []
    monkeypatch.setattr(win, '_toast', lambda title, timeout=3: seen.append(title))
    client = _FakeClient(
        [_candidate(A_ID, MatchLevel.DISC_ID), _candidate(B_ID, MatchLevel.DISC_ID)], album=_album()
    )
    monkeypatch.setattr(meta, 'ReleaseSearchClient', lambda **k: client)
    win._start_metadata_lookup()
    _wait_until(lambda: win._release_picker is not None)
    assert win._release_picker is not None
    win._release_picker.close()
    _wait_until(lambda: win._release_picker is None and '2 matches · none selected' in seen)
    assert client.loads == 0
    assert '2 matches · none selected' in seen
    assert win._release_picker is None
    win.destroy()


def test_popup_closes_when_disc_is_ejected(app, monkeypatch):
    win = _make_window(app)
    _load(win)
    client = _FakeClient(
        [_candidate(A_ID, MatchLevel.DISC_ID), _candidate(B_ID, MatchLevel.DISC_ID)], album=_album()
    )
    monkeypatch.setattr(meta, 'ReleaseSearchClient', lambda **k: client)
    win._start_metadata_lookup()
    _wait_until(lambda: win._release_picker is not None)
    assert win._release_picker is not None
    win._cancel_metadata_lookup()
    _wait_until(lambda: win._release_picker is None)
    assert win._release_picker is None
    assert client.loads == 0
    win.destroy()


def test_fuzzy_toc_single_applies_several_ask(app, monkeypatch):
    win = _make_window(app)
    _load(win)
    # One fuzzy match (the only strong tier) applies straight away.
    one = _FakeClient([_candidate(A_ID, MatchLevel.TOC), _candidate(B_ID, MatchLevel.TRACKS)])
    one.album = _album()
    monkeypatch.setattr(meta, 'ReleaseSearchClient', lambda **k: one)
    win._start_metadata_lookup()
    _wait_until(lambda: one.loaded == [A_ID])
    assert one.loaded == [A_ID] and win._release_picker is None
    win.destroy()

    win2 = _make_window(app)
    _load(win2)
    many = _FakeClient([_candidate(A_ID, MatchLevel.TOC), _candidate(B_ID, MatchLevel.TOC)])
    monkeypatch.setattr(meta, 'ReleaseSearchClient', lambda **k: many)
    win2._start_metadata_lookup()
    _wait_until(lambda: win2._release_picker is not None)
    assert win2._release_picker is not None and many.loads == 0
    win2._release_picker.close()
    _wait_until(lambda: win2._release_picker is None)
    win2.destroy()


def test_cd_stub_applies_and_a_miss_never_opens_a_dialog(app, monkeypatch):
    win = _make_window(app)
    _load(win)
    stub_album = AlbumMetadata(
        title='Stub Album', artist='Stub Artist', source='musicbrainz-cdstub', tracks=_tracks()
    )
    stub = ReleaseCandidate(
        title='Stub Album', artist='Stub Artist', match=MatchLevel.DISC_ID,
        is_stub=True, album=stub_album,
    )  # fmt: skip
    client = _FakeClient([stub])
    monkeypatch.setattr(meta, 'ReleaseSearchClient', lambda **k: client)
    win._start_metadata_lookup()
    _wait_until(lambda: win._album is not None and win._album.title == 'Stub Album')
    assert client.loads == 0
    assert win._album is not None and win._album.title == 'Stub Album'

    win2 = _make_window(app)
    _load(win2)
    miss = _FakeClient([])
    monkeypatch.setattr(meta, 'ReleaseSearchClient', lambda **k: miss)
    win2._start_metadata_lookup()
    _wait_until(lambda: miss.lookups == 1 and not win2._looking_up)
    assert miss.lookups == 1
    assert win2._release_picker is None and win2._find_release_dialog is None
    win.destroy()
    win2.destroy()


def test_find_release_opens_from_search_action(app, monkeypatch):
    win = _make_window(app)
    _load(win)
    assert win._find_release_dialog is None
    win._on_find_release()
    _iterate(300)
    assert win._find_release_dialog is not None
    assert win._find_release_dialog.get_title() == 'Find Release'
    win._find_release_dialog.close()
    _iterate(150)
    win.destroy()


def test_auto_lookup_skipped_while_ripping(app, monkeypatch):
    win = _make_window(app)
    _load(win)
    win._ripping = True
    client = _FakeClient([_candidate('aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee', MatchLevel.DISC_ID)])
    monkeypatch.setattr(meta, 'ReleaseSearchClient', lambda **k: client)
    win._start_metadata_lookup()
    _iterate(200)
    assert client.lookups == 0
    win.destroy()


def test_find_release_apply_and_undo_toast(app, monkeypatch):
    """Applying a release must not crash (Adw.Toast has no set_use_underline)."""
    win = _make_window(app)
    info = _load(win)
    older = AlbumMetadata(title='Old Title', artist='Old', tracks=_tracks(), source='manual')
    win._album = older
    win._fill_album_edit_fields(older)
    captured: list[Adw.Toast] = []
    real = meta.make_toast

    def wrap(*args, **kwargs):
        toast = real(*args, **kwargs)
        captured.append(toast)
        return toast

    monkeypatch.setattr(meta, 'make_toast', wrap)
    win._apply_release_with_undo(_album())
    _iterate(200)
    assert win._album is not None and win._album.title == 'Fortitude'
    assert captured, 'expected an Undo toast'
    assert captured[0].get_button_label() == 'Undo'
    captured[0].emit('button-clicked')
    _iterate(200)
    assert win._album is not None and win._album.title == 'Old Title'
    assert win._disc is info
    win.destroy()


def test_drive_insert_still_triggers_auto_lookup() -> None:
    body = (UI / 'window_drive.py').read_text(encoding='utf-8')
    assert 'if settings.auto_lookup_metadata and not restored:' in body
    assert 'self._start_metadata_lookup()' in body
    text = (UI / 'window_metadata.py').read_text(encoding='utf-8')
    assert 'if self._ripping or self._disc is None' in text
    assert 'disc_match_pool(' in text
    assert 'self._show_picker(pool)' in text
    assert (
        '_present_find_release('
        not in text.split('def _start_metadata_lookup')[1].split('def _cancel_metadata_lookup')[0]
    ), 'the auto lookup uses the Choose Release pop-up, never Find Release'


# —— Tracks: Edit / Done, Enter and Esc ——


def _find_key_controller(widget):
    ctrls = widget.observe_controllers()
    for i in range(ctrls.get_n_items()):
        ctl = ctrls.get_item(i)
        if isinstance(ctl, Gtk.EventControllerKey):
            return ctl
    return None


def test_tracks_edit_becomes_suggested_done_without_more_menu(app):
    win = _make_window(app)
    _load(win)
    edit = win._track_edit_button
    assert edit.get_label() == 'Edit' and edit.has_css_class('flat')
    assert not edit.has_css_class('suggested-action')
    assert getattr(win, '_track_more_button', None) is None
    win._on_tracks_edit_toggled()
    assert edit.get_label() == 'Done' and edit.has_css_class('suggested-action')
    assert not edit.has_css_class('flat')
    assert getattr(win, '_track_more_button', None) is None
    win._on_tracks_edit_toggled()
    assert edit.get_label() == 'Edit' and edit.has_css_class('flat')
    assert not hasattr(win, '_track_artist_button')
    win.destroy()


def _focused_in(win, entry) -> bool:
    focus = win.get_focus()
    return focus is not None and (focus is entry or focus.is_ancestor(entry))


def test_enter_moves_to_next_title_and_last_row_finishes(app):
    win = _make_window(app)
    _load(win)
    win._on_tracks_edit_toggled()
    titles = win._track_title_entries
    titles[1].emit('activate')
    _iterate(100)
    assert _focused_in(win, titles[2])
    # Artist fields follow the same rule within their column.
    win._track_artist_entries[2].emit('activate')
    _iterate(100)
    assert _focused_in(win, win._track_artist_entries[3])
    last = max(titles)
    titles[last].emit('activate')
    assert not win._tracks_editing
    win.destroy()


def test_edit_mode_shows_long_titles_from_the_start(app):
    win = _make_window(app)
    _load(win)
    titles = win._track_title_entries
    long_title = 'A Very Long Track Title That Should Ellipsize Somewhere In The Row'
    for n in (1, 2):
        titles[n].set_text(f'{long_title} {n}')
    win._on_tracks_edit_toggled()
    _iterate(200)
    assert titles[1].get_first_child().get_property('scroll-offset') == 0
    titles[1].emit('activate')
    _iterate(200)
    assert _focused_in(win, titles[2])
    # Enter selects the next title; the selection is kept so typing replaces it,
    # while the field still shows the title from its start.
    assert titles[2].get_selection_bounds() == (0, len(titles[2].get_text()))
    text = titles[2].get_first_child()
    assert text.get_property('scroll-offset') == 0
    win._on_tracks_edit_toggled()
    win.destroy()


def test_escape_leaves_edit_mode_only_while_editing(app):
    win = _make_window(app)
    _load(win)
    ctl = _find_key_controller(win.track_edit_group)
    assert ctl is not None
    assert ctl.emit('key-pressed', Gdk.KEY_Escape, 0, Gdk.ModifierType(0)) in (False, None)
    win._on_tracks_edit_toggled()
    assert win._tracks_editing
    ctl.emit('key-pressed', Gdk.KEY_Escape, 0, Gdk.ModifierType(0))
    assert not win._tracks_editing
    win.destroy()


def test_leaving_edit_applies_album_artist_to_empty_tracks_with_undo(app, monkeypatch):
    win = _make_window(app)
    _load(win)
    toasts: list[Adw.Toast] = []
    real = window_mod.make_toast
    monkeypatch.setattr(
        window_mod, 'make_toast', lambda *a, **k: toasts.append(real(*a, **k)) or toasts[-1]
    )
    win._album.artist = 'Gojira'
    win._suppress_meta_write = True
    try:
        for tr in win._album.tracks:
            tr.artist = ''
            win._track_artist_entries[tr.number].set_text('')
    finally:
        win._suppress_meta_write = False
    win._on_tracks_edit_toggled()
    assert win._tracks_editing
    # Done folds in the old ⋯ “Use Album Artist for Empty Tracks” action.
    win._on_tracks_edit_toggled()
    _iterate(200)
    assert not win._tracks_editing
    assert all(t.artist == 'Gojira' for t in win._album.tracks)
    assert toasts and toasts[-1].get_title() == 'Applied album artist to 11 tracks'
    assert toasts[-1].get_button_label() == 'Undo'
    toasts[-1].emit('button-clicked')
    _iterate(200)
    assert all(not t.artist for t in win._album.tracks)
    win.destroy()


def test_leaving_edit_does_not_fill_without_album_artist_or_gaps(app, monkeypatch):
    win = _make_window(app)
    _load(win)
    toasts: list[Adw.Toast] = []
    real = window_mod.make_toast
    monkeypatch.setattr(
        window_mod, 'make_toast', lambda *a, **k: toasts.append(real(*a, **k)) or toasts[-1]
    )
    win._album.artist = ''
    win._suppress_meta_write = True
    try:
        for tr in win._album.tracks:
            tr.artist = ''
            win._track_artist_entries[tr.number].set_text('')
    finally:
        win._suppress_meta_write = False
    win._on_tracks_edit_toggled()
    win._on_tracks_edit_toggled()
    assert not win._tracks_editing
    assert all(not t.artist for t in win._album.tracks)
    assert not toasts
    win._album.artist = 'Gojira'
    win._suppress_meta_write = True
    try:
        for tr in win._album.tracks:
            tr.artist = 'Gojira'
            win._track_artist_entries[tr.number].set_text('Gojira')
    finally:
        win._suppress_meta_write = False
    win._on_tracks_edit_toggled()
    win._on_tracks_edit_toggled()
    assert all(t.artist == 'Gojira' for t in win._album.tracks)
    assert not toasts
    win.destroy()


def test_escape_also_applies_album_artist_to_empty_tracks(app):
    win = _make_window(app)
    _load(win)
    win._album.artist = 'Gojira'
    win._suppress_meta_write = True
    try:
        for tr in win._album.tracks:
            tr.artist = ''
            win._track_artist_entries[tr.number].set_text('')
    finally:
        win._suppress_meta_write = False
    win._on_tracks_edit_toggled()
    ctl = _find_key_controller(win.track_edit_group)
    ctl.emit('key-pressed', Gdk.KEY_Escape, 0, Gdk.ModifierType(0))
    assert not win._tracks_editing
    assert all(t.artist == 'Gojira' for t in win._album.tracks)
    win.destroy()


# —— Release Details: read-only until Edit ——


def _details_album() -> AlbumMetadata:
    album = _album()
    album.label = 'Roadrunner Records'
    album.catalog_number = 'RR4904-2'
    album.country = 'xe'
    album.status = 'Official'
    album.release_group_primary_type = 'Album'
    album.musicbrainz_release_group_id = 'a7c4e0d2-1b9f-4f3e-8a2c-5e6d7f8091ab'
    return album


def test_release_details_read_only_until_edit(app):
    win = _make_window(app)
    _load(win)
    album = _details_album()
    win._album = album
    win._fill_album_edit_fields(album)
    rd = win._release_details
    assert rd.expander.get_title() == 'Additional Release Tags'
    assert not (rd.expander.get_subtitle() or '').strip()
    assert not hasattr(rd, '_count')
    credit_titles = {'Producer', 'Engineer', 'Mixer', 'Ensemble', 'Orchestra', 'Conductor'}
    shown = set(rd._entries) | set(rd._views)
    assert credit_titles.isdisjoint({title.title() for title in shown})
    for row in (*rd._entries.values(), *rd._views.values()):
        assert row.get_title() not in credit_titles

    assert not rd.editing and rd._edit_button.get_label() == 'Edit'
    assert all(not e.get_visible() for e in rd._entries.values())
    assert not rd._status_row.get_visible() and not rd._compilation.get_visible()
    assert rd._views['label'].get_visible()
    assert rd._views['label'].get_subtitle() == 'Roadrunner Records'
    assert rd._views['country'].get_subtitle() == 'XE'
    assert not rd._views['barcode'].get_visible(), 'empty values are hidden when reading'
    # Copy buttons / MusicBrainz link still work (rows are shown) without Edit.
    assert rd._release_id_row.get_visible() and rd._group_id_row.get_visible()
    assert rd._open_row.get_visible()
    rd._edit_button.emit('clicked')
    assert rd.editing and rd._edit_button.get_label() == 'Done'
    assert rd._edit_button.has_css_class('suggested-action')
    assert rd.expander.get_expanded()
    assert all(e.get_visible() for e in rd._entries.values())
    assert rd._status_row.get_visible() and rd._compilation.get_visible()
    assert not rd._views['label'].get_visible()
    assert rd._open_row.get_visible() and rd._release_id_row.get_visible()
    rd._entries['label'].set_text('Other Label')
    assert album.label == 'Other Label'
    rd._edit_button.emit('clicked')
    assert not rd.editing and rd._views['label'].get_subtitle() == 'Other Label'
    win.destroy()


def test_release_details_shows_and_edits_the_extended_tag_fields(app):
    win = _make_window(app)
    _load(win)
    album = _details_album()
    album.artist = 'Gojira'
    album.artist_sort = 'Gojira'
    album.original_date = '2021-04-30'
    album.media = 'CD'
    album.musicbrainz_album_artist_ids = A_ID
    album.discid = 'Wn8eRBtfLDfM0qjYPdxrz.Zjs_U-'
    win._album = album
    win._fill_album_edit_fields(album)
    rd = win._release_details
    titles = {a: e.get_title() for a, e in rd._entries.items()}
    assert titles['original_date'] == 'Original Date'
    assert titles['media'] == 'Media'
    assert titles['artist_sort'] == 'Album Artist Sort Name'
    assert rd._views['original_date'].get_subtitle() == '2021-04-30'
    assert rd._views['media'].get_subtitle() == 'CD'
    assert rd._artist_id_row.get_title() == 'MusicBrainz Album Artist ID'
    assert rd._artist_id_row.get_subtitle() == A_ID and rd._artist_id_row.get_visible()
    assert rd._disc_id_row.get_title() == 'MusicBrainz Disc ID'
    assert rd._disc_id_row.get_subtitle() == album.discid and rd._disc_id_row.get_visible()
    rd.set_editing(True)
    assert rd._entries['original_date'].get_text() == '2021-04-30'
    rd._entries['original_date'].set_text('2021')
    rd._entries['media'].set_text('Digital Media')
    rd._entries['artist_sort'].set_text('Gojira Sort')
    assert (album.original_date, album.media, album.artist_sort) == (
        '2021',
        'Digital Media',
        'Gojira Sort',
    )
    # The read-only IDs have no editor.
    assert not any(a in rd._entries for a in ('discid', 'musicbrainz_album_artist_ids'))
    win._album = AlbumMetadata(title='', artist='', tracks=_tracks())
    win._fill_album_edit_fields(win._album)
    assert not rd._artist_id_row.get_visible() and not rd._disc_id_row.get_visible()
    win.destroy()


def test_editing_the_album_artist_clears_its_sort_name_row(app):
    win = _make_window(app)
    _load(win)
    album = _details_album()
    album.artist = 'Gojira'
    album.artist_sort = 'Gojira'
    album.musicbrainz_album_artist_ids = A_ID
    win._album = album
    win._fill_album_edit_fields(album)
    rd = win._release_details
    win._album_artist_row.set_text('Mastodon')
    assert album.artist == 'Mastodon'
    assert album.artist_sort == '' and album.musicbrainz_album_artist_ids == ''
    assert rd._entries['artist_sort'].get_text() == ''
    assert not rd._artist_id_row.get_visible()
    win.destroy()


def test_release_details_edit_locked_while_ripping_and_empty_hint(app):
    win = _make_window(app)
    _load(win)
    rd = win._release_details
    win._album = AlbumMetadata(title='', artist='', tracks=_tracks())
    win._fill_album_edit_fields(win._album)
    assert rd._empty_row.get_visible(), 'a hint replaces the empty value list'
    assert rd._empty_row.get_title() == 'No Additional Release Tags Yet'
    rd.set_editing(True)
    assert rd.editing and not rd._empty_row.get_visible()
    win._ripping = True
    win._set_ripping_ui(True)
    assert not rd.editing and not rd._edit_button.get_sensitive()
    win.destroy()


def test_release_details_collapsed_state_still_persists(app):
    win = _make_window(app)
    _load(win)
    rd = win._release_details
    rd.expander.set_expanded(True)
    assert win.store.load_release_details_expanded() is True
    rd.set_editing(True)
    rd.expander.set_expanded(False)
    assert win.store.load_release_details_expanded() is False
    assert not rd.editing, 'collapsing ends editing'
    win.destroy()


# —— Compilation switches on by itself ——


def test_compilation_switch_follows_detection_until_user_toggles(app):
    win = _make_window(app)
    _load(win)
    rd = win._release_details
    album = _details_album()
    win._album = album
    win._fill_album_edit_fields(album)
    assert not rd._compilation.get_active()
    album.artist = 'Various Artists'
    win._release_details.sync()
    assert rd._compilation.get_active() and not rd._compilation.get_sensitive()
    assert rd._compilation.get_subtitle() == 'Always on for Various Artists'
    album.artist = 'Gojira'
    win._release_details.sync()
    assert not rd._compilation.get_active()
    # Tracks credited to different artists turn it on without any click.
    for t in album.tracks:
        t.artist = f'Artist {t.number}'
    win._after_track_artists_changed()
    assert rd._compilation.get_active()
    assert rd._compilation.get_subtitle() == 'Detected: tracks by different artists'
    # The user's own choice wins from then on.
    rd.set_editing(True)
    rd._compilation.set_active(False)
    assert album.compilation_manual and not album.compilation
    for t in album.tracks:
        t.artist = 'Z'
    win._after_track_artists_changed()
    assert not rd._compilation.get_active()
    win.destroy()


def _select(combo, scheme_id: str, schemes) -> None:
    combo.set_selected([s.id for s in schemes].index(scheme_id))


def test_naming_groups_presets_custom_insert_and_inline_error(app):
    from ready2rip.paths import FILENAME_SCHEMES, FOLDER_SCHEMES

    win = _make_window(app)
    win.store.update(
        album_folder_template='{album_artist}/{dated_album}/{disc_folder}',
        filename_template='{track:02d} - {title}',
    )
    win.sync_options_from_store()
    ns = win.naming_section
    folder, filename = ns.folder, ns.filename

    # Presets: no Template row, Preview shows a real path.
    assert not filename.entry.get_visible()
    assert filename.preview.get_subtitle().endswith('01 - Amazonia.flac')

    # Custom… reveals the entry, seeded from the template in use.
    _select(filename.combo, 'custom', FILENAME_SCHEMES)
    assert filename.entry.get_visible()
    assert filename.entry.get_text() == '{track:02d} - {title}'

    # Insert menu item goes in at the cursor and is saved.
    filename.entry.set_text('{track:02d} ')
    filename.entry.set_position(-1)
    filename.insert_button.activate_action(
        'naming-filename.insert', GLib.Variant.new_string('{title}')
    )
    assert filename.entry.get_text() == '{track:02d} {title}'
    assert win.store.get().filename_template == '{track:02d} {title}'

    # Bad template: error styling, message in the Preview row, last good one kept.
    filename.entry.set_text('{track:02d} {titel}')
    assert filename.entry.has_css_class('error')
    assert 'Unknown item' in filename.preview.get_subtitle()
    assert win.store.get().filename_template == '{track:02d} {title}'

    # Fixing it clears the error and saves.
    filename.entry.set_text('{title}')
    assert not filename.entry.has_css_class('error')
    assert win.store.get().filename_template == '{title}'

    # Back to a preset: entry hidden, stored value is the preset's template.
    _select(filename.combo, FILENAME_SCHEMES[0].id, FILENAME_SCHEMES)
    assert not filename.entry.get_visible()
    assert win.store.get().filename_template == FILENAME_SCHEMES[0].template

    # Folder group is independent and also refuses track-level items.
    _select(folder.combo, 'custom', FOLDER_SCHEMES)
    folder.entry.set_text('{album_artist}/{title}')
    assert folder.entry.has_css_class('error')
    assert win.store.get().album_folder_template != '{album_artist}/{title}'

    # A stored custom template reloads straight into Custom….
    win.store.update(album_folder_template='{year}/{album}')
    ns.load(win.store.get())
    assert folder.on_custom and folder.entry.get_text() == '{year}/{album}'
    assert folder.preview.get_subtitle() == '2021/Fortitude'
    win.destroy()


def test_multiple_artists_lives_under_tags(app):
    from ready2rip.tags.artists import ARTIST_STYLES

    win = _make_window(app)
    row = win._artist_style_row
    assert isinstance(row, Adw.ComboRow)
    assert row.get_title() == 'Multiple Artists'
    assert row.get_ancestor(Adw.PreferencesGroup) is win.tags_group
    assert not (row.get_subtitle() or '')
    assert not hasattr(win.naming_section, 'artist_row')

    # Changing the Tags row updates the setting and refreshes filename preview.
    win._album = AlbumMetadata(
        title='Fortitude',
        artist='Gojira; Mario Duplantier',
        tracks=[TrackMetadata(1, 'Amazonia', 'Gojira; Mario Duplantier')],
    )
    win.store.update(
        filename_template='{artist} - {title}',
        album_folder_template='{album_artist}/{album}',
        artist_style='semicolon',
    )
    win.sync_options_from_store()
    before = win.naming_section.filename.preview.get_subtitle() or ''
    assert ';' in before and 'feat.' not in before
    feat_idx = [sid for sid, _ in ARTIST_STYLES].index('feat')
    row.set_selected(feat_idx)
    assert win.store.get().artist_style == 'feat'
    preview = win.naming_section.filename.preview.get_subtitle() or ''
    assert 'feat.' in preview
    title_idx = [sid for sid, _ in ARTIST_STYLES].index('feat_title')
    row.set_selected(title_idx)
    assert win.store.get().artist_style == 'feat_title'
    title_preview = win.naming_section.filename.preview.get_subtitle() or ''
    assert '(feat.' in title_preview
    assert [sid for sid, _ in ARTIST_STYLES] == [
        'separate',
        'semicolon',
        'feat',
        'feat_title',
    ]
    win.destroy()


def test_cover_rerenders_crisp_once_after_resize(app, monkeypatch):
    import ready2rip.window as wm

    win = _make_window(app)
    _load(win)
    from gi.repository import GdkPixbuf

    from ready2rip.artwork.fetch import ArtworkImage

    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 300, 300)
    pixbuf.fill(0x3060C0FF)
    _ok, data = pixbuf.save_to_bufferv('png', [], [])
    win._artwork = ArtworkImage(bytes(data), 'image/png', 300, 300, 'test')
    win._show_artwork(win._artwork)
    _iterate(400)

    builds = []
    real = wm.apply_artwork_to_picture
    monkeypatch.setattr(
        wm,
        'apply_artwork_to_picture',
        lambda *a, **k: builds.append(k.get('edge')) or real(*a, **k),
    )
    # Two-pane and mid layouts size the cover differently, so this drag changes it.
    win.set_default_size(1100, 720)
    _iterate(400)
    builds.clear()
    start = win._cover_display_size
    # A drag: many size changes in quick succession build no new texture...
    for width in range(1100, 799, -24):
        win.set_default_size(width, 700)
        _iterate(20)
    assert builds == []
    # ...and one sharp render follows once the size has settled.
    _iterate(500)
    assert win._cover_display_size != start
    assert len(builds) == 1
    assert builds[0] == win._cover_display_size
    win.destroy()


def test_tall_cover_is_centered_in_the_artwork_column(app):
    from gi.repository import GdkPixbuf

    from ready2rip.artwork.fetch import ArtworkImage

    win = _make_window(app)
    _load(win)
    win._art_stacked = False

    def _art(w: int, h: int) -> ArtworkImage:
        pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, w, h)
        pixbuf.fill(0x3060C0FF)
        _ok, data = pixbuf.save_to_bufferv('png', [], [])
        return ArtworkImage(bytes(data), 'image/png', w, h, 'test')

    win._artwork = _art(900, 1400)
    win._show_artwork(win._artwork)
    _iterate(50)
    assert win.cover_frame.get_halign() == Gtk.Align.CENTER
    assert win.cover_frame.get_valign() == Gtk.Align.START
    fw, fh = win._cover_frame_size(win._cover_display_size)
    assert fw < win._cover_display_size
    assert fh == win._cover_display_size
    # Column stays slot-wide; the cover has no section heading.
    assert win.art_group.get_size_request()[0] == win._cover_display_size
    assert win.art_group.get_halign() == Gtk.Align.START
    assert not (win.art_group.get_title() or '').strip()

    win._artwork = _art(1676, 1480)
    win._show_artwork(win._artwork)
    _iterate(50)
    assert win.cover_frame.get_halign() == Gtk.Align.START
    assert win.cover_frame.get_valign() == Gtk.Align.START

    win._artwork = _art(300, 300)
    win._show_artwork(win._artwork)
    _iterate(50)
    assert win.cover_frame.get_halign() == Gtk.Align.START
    win.destroy()


def test_additional_format_subtitle_comes_back_when_copy_image_is_turned_off(app):
    win = _make_window(app)
    row = win._also_encode_row
    subtitle = row.get_subtitle()
    assert not subtitle
    win.store.update(copy_image=True)
    win._sync_copy_image_ui()
    assert 'Copy Image' in row.get_subtitle() and not row.get_sensitive()
    win.store.update(copy_image=False)
    win._sync_copy_image_ui()
    assert not row.get_subtitle() and row.get_sensitive()
    win.destroy()


def test_settings_groups_have_no_description(app):
    win = _make_window(app)
    groups = (
        win.verify_group,
        win.extras_group,
        win.automation_group,
        win.destination_group,
        win.format_group,
        win.folder_naming_group,
        win.filename_naming_group,
        win.device_group,
        win.lookup_group,
        win.artwork_group,
        win.lyrics_group,
        win.tags_group,
    )
    for group in groups:
        assert not (group.get_description() or '').strip(), group.get_title()
    win.destroy()


def _pref_page_groups(win, page_name: str) -> list[str]:
    dialog = win._settings_dialog
    dialog.set_visible_page_name(page_name)
    page = dialog.get_visible_page()
    titles: list[str] = []

    def walk(widget):
        if isinstance(widget, Adw.PreferencesGroup):
            titles.append(widget.get_title())
        child = widget.get_first_child()
        while child is not None:
            walk(child)
            child = child.get_next_sibling()

    walk(page)
    return titles


def test_preferences_has_three_pages_with_expected_groups(app):
    win = _make_window(app)
    dialog = win._settings_dialog
    assert _pref_page_groups(win, 'ripping') == [
        'Device',
        'Extraction',
        'Extras',
        'Automation',
    ]
    ripping = dialog.get_visible_page()
    assert ripping.get_name() == 'ripping'
    assert ripping.get_title() == 'Ripping'
    assert ripping.get_icon_name() == 'media-optical-symbolic'

    assert [title for title in _pref_page_groups(win, 'output') if title] == [
        'Destination',
        'Format',
    ]
    assert dialog.get_visible_page().get_name() == 'output'
    assert dialog.get_visible_page().get_icon_name() == 'folder-symbolic'
    assert win.naming_row.get_title() == 'File & Folder Naming'
    assert win.naming_row.get_subtitle()

    assert _pref_page_groups(win, 'metadata') == ['Lookup', 'Artwork', 'Lyrics', 'Tags']
    assert dialog.get_visible_page().get_name() == 'metadata'

    # No separate Drive page or Drive info group.
    dialog.set_visible_page_name('drive')
    assert dialog.get_visible_page_name() != 'drive'
    assert not hasattr(win, 'drive_group')
    win.destroy()


def _metadata_groups(win):
    dialog = win._settings_dialog
    dialog.set_visible_page_name('metadata')
    page = dialog.get_visible_page()
    groups: list[Adw.PreferencesGroup] = []

    def walk(widget):
        if isinstance(widget, Adw.PreferencesGroup):
            groups.append(widget)
        child = widget.get_first_child()
        while child is not None:
            walk(child)
            child = child.get_next_sibling()

    walk(page)
    return groups


def test_metadata_page_groups_and_row_types(app):
    win = _make_window(app)
    groups = _metadata_groups(win)
    assert [g.get_title() for g in groups] == ['Lookup', 'Artwork', 'Lyrics', 'Tags']
    assert not hasattr(win, '_sound_check_row')
    for group in groups:
        # Hints are an info popover in the header, never a description line.
        assert not (group.get_description() or '').strip(), group.get_title()
    # Booleans that reveal sub-options are expanders with a switch; plain ones are SwitchRows.
    for row in (win._mb_row, win._fetch_art_row, win._embed_lossy_row, win._embed_lossless_row):
        assert isinstance(row, Adw.ExpanderRow) and row.get_show_enable_switch()
    assert isinstance(win._fetch_lyrics_row, Adw.ExpanderRow)
    for row in (
        win._auto_lookup_row,
        win._art_caa_row,
        win._art_itunes_row,
        win._rg_row,
        win._ripper_tag_row,
        win._write_sort_names_row,
    ):
        assert isinstance(row, Adw.SwitchRow)
    assert isinstance(win._tag_detail_row, Adw.ComboRow)
    assert isinstance(win._lyrics_mode_row, Adw.ComboRow)
    # Dependent rows sit inside their feature expander (hidden with it, not dimmed).
    assert win._auto_lookup_row.get_ancestor(Adw.ExpanderRow) is win._mb_row
    assert win._art_caa_row.get_ancestor(Adw.ExpanderRow) is win._fetch_art_row
    assert win._lyrics_mode_row.get_ancestor(Adw.ExpanderRow) is win._fetch_lyrics_row
    # Tags: Tag Detail, Multiple Artists, Sort Names, ReplayGain, Ripper Tag.
    assert not hasattr(win, '_rich_credits_row')
    assert [
        win._tag_detail_row.get_title(),
        win._artist_style_row.get_title(),
        win._write_sort_names_row.get_title(),
        win._rg_row.get_title(),
        win._ripper_tag_row.get_title(),
    ] == ['Tag Detail', 'Multiple Artists', 'Sort Names', 'ReplayGain', 'Ripper Tag']
    assert win._artist_style_row.get_ancestor(Adw.PreferencesGroup) is win.tags_group
    assert isinstance(win._artist_style_row, Adw.ComboRow)
    # No subtitles on this page.
    for row in (
        win._mb_row,
        win._fetch_art_row,
        win._embed_lossy_row,
        win._fetch_lyrics_row,
        win._lyrics_mode_row,
        win._rg_row,
    ):
        assert not (row.get_subtitle() or '')
    # Info popovers only where a hint helps: Artwork, Lyrics, Tags.
    suffixes = {g.get_title(): g.get_header_suffix() for g in groups}
    assert suffixes['Lookup'] is None
    for name in ('Artwork', 'Lyrics', 'Tags'):
        assert isinstance(suffixes[name], Gtk.MenuButton), name
        assert suffixes[name].get_popover() is not None
    win.destroy()


def test_embed_rows_are_named_for_formats_main_first(app):
    win = _make_window(app)
    artwork = next(g for g in _metadata_groups(win) if g.get_title() == 'Artwork')
    assert win._embed_lossless_row.get_title() == 'Embed in Archive Format'
    assert win._embed_lossy_row.get_title() == 'Embed in Portable Copy'
    titles = []

    def walk(widget):
        if isinstance(widget, Adw.ExpanderRow):
            titles.append(widget.get_title())
        child = widget.get_first_child()
        while child is not None:
            walk(child)
            child = child.get_next_sibling()

    walk(artwork)
    assert titles.index('Embed in Archive Format') < titles.index('Embed in Portable Copy')
    # Keys are unchanged: Main ↔ embed-artwork-lossless, Additional ↔ embed-artwork.
    win._embed_lossless_row.set_enable_expansion(True)
    win._embed_lossy_row.set_enable_expansion(False)
    s = win.store.get()
    assert s.embed_artwork_lossless is True and s.embed_artwork is False
    win.destroy()


def test_ripping_groups_describe_options_in_info_popovers(app):
    from ready2rip.settings_defs import RIP_MODES
    from ready2rip.ui.prefs_metadata import TAGS_HELP
    from ready2rip.ui.prefs_ripping import EXTRAS_HELP, VERIFY_HELP

    win = _make_window(app)

    def labels(widget):
        if isinstance(widget, Gtk.Label):
            yield widget
        child = widget.get_first_child()
        while child is not None:
            yield from labels(child)
            child = child.get_next_sibling()

    for group, sections in ((win.verify_group, VERIFY_HELP), (win.tags_group, TAGS_HELP)):
        assert not (group.get_description() or '').strip()
        button = group.get_header_suffix()
        assert isinstance(button, Gtk.MenuButton)
        shown = list(labels(button.get_popover().get_child()))
        headings = [w.get_label() for w in shown if w.has_css_class('heading')]
        options = [w.get_text() for w in shown if w.has_css_class('help-option-title')]
        assert headings == [section.title for section in sections]
        assert options == [name for section in sections for name, _detail in section.options]
    assert [name for name, _detail in VERIFY_HELP[0].options] == [name for _id, name in RIP_MODES]

    assert not (win.extras_group.get_description() or '').strip()
    button = win.extras_group.get_header_suffix()
    assert isinstance(button, Gtk.MenuButton)
    label = button.get_popover().get_child()
    assert label.get_use_markup() and label.get_label() == EXTRAS_HELP
    verify_titles = {section.title for section in VERIFY_HELP}
    assert win.automation_group.get_header_suffix() is None
    rows = (
        win._rip_mode_row,
        win._ar_row,
        win._always_test_and_copy_row,
        win._stop_on_failed_track_row,
        win._recovery_timeout_row,
        win._copy_image_row,
        win._htoa_row,
        win._data_tracks_row,
        win._log_row,
        win._cue_row,
    )
    for row in rows:
        assert not (row.get_subtitle() or ''), row.get_title()
        assert not row.get_tooltip_text(), row.get_title()
        marked = row.get_title().replace('&', '&amp;')
        assert row.get_title() in verify_titles or f'<b>{marked}</b>' in EXTRAS_HELP, (
            row.get_title()
        )
    assert win.verify_group.get_title() == 'Extraction'
    assert win._htoa_row.get_title() == 'Hidden Track'
    assert 'HTOA' in EXTRAS_HELP
    extraction_titles = []

    def walk(widget):
        if isinstance(widget, Adw.ActionRow):
            extraction_titles.append(widget.get_title())
        child = widget.get_first_child()
        while child is not None:
            walk(child)
            child = child.get_next_sibling()

    walk(win.verify_group)
    assert extraction_titles[:5] == [
        'Ripping Mode',
        'AccurateRip',
        'Always Test & Copy',
        'Stop Disc on Failed Track',
        'Per-Track Time Limit',
    ]
    mode_model = win._rip_mode_row.get_model()
    assert mode_model.get_n_items() == 3
    assert mode_model.get_string(0) == 'Secure'
    assert mode_model.get_string(1) == 'Recovery'
    assert mode_model.get_string(2) == 'Burst'
    assert win._always_test_and_copy_row.get_visible()
    assert win._stop_on_failed_track_row.get_visible()
    assert not win._recovery_timeout_row.get_visible()
    assert win._ar_row.get_visible()
    win.store.update(rip_mode='recovery')
    win.sync_options_from_store()
    assert not win._always_test_and_copy_row.get_visible()
    assert not win._stop_on_failed_track_row.get_visible()
    assert win._recovery_timeout_row.get_visible()
    assert win._ar_row.get_visible()
    win.store.update(rip_mode='burst')
    win.sync_options_from_store()
    assert not win._rip_mode_row.get_subtitle()
    assert not win._always_test_and_copy_row.get_visible()
    assert not win._stop_on_failed_track_row.get_visible()
    assert not win._recovery_timeout_row.get_visible()
    assert win._ar_row.get_visible()
    win.store.update(rip_mode='archival')
    win.sync_options_from_store()
    assert win._always_test_and_copy_row.get_visible()
    win.destroy()


def test_recovery_timeout_row_binds_the_limit(app):
    win = _make_window(app)
    win.store.update(rip_mode='recovery', recovery_track_timeout_minutes=30)
    win.sync_options_from_store()
    row = win._recovery_timeout_row
    assert row.get_title() == 'Per-Track Time Limit'
    assert row.get_visible()
    model = row.get_model()
    assert model.get_string(0) == '10 Minutes'
    assert model.get_string(3) == 'No Limit'
    assert model.get_string(row.get_selected()) == '30 Minutes'
    row.set_selected(3)
    assert win.store.get().recovery_track_timeout_minutes == 0
    win.destroy()


def test_musicbrainz_and_lyrics_expanders_drive_the_same_settings(app):
    win = _make_window(app)
    win._mb_row.set_enable_expansion(False)
    assert win.store.get().use_musicbrainz is False
    assert not win._mb_row.get_expanded()
    win._mb_row.set_enable_expansion(True)
    assert win.store.get().use_musicbrainz is True
    win._auto_lookup_row.set_active(False)
    assert win.store.get().auto_lookup_metadata is False
    # Fetch Lyrics also covers saving them: turning it on re-enables saving.
    win.store.update(embed_lyrics=False, fetch_lyrics=False)
    win.sync_options_from_store()
    win._fetch_lyrics_row.set_enable_expansion(True)
    s = win.store.get()
    assert s.fetch_lyrics is True and s.embed_lyrics is True
    win._lyrics_mode_row.set_selected(win._lyrics_save_modes.index('sidecar'))
    assert win.store.get().lyrics_save_mode == 'sidecar'
    win.destroy()


def test_artwork_source_is_labelled_itunes(app):
    win = _make_window(app)
    assert win._art_itunes_row.get_title() == 'iTunes'
    assert win._format_art_origin('itunes') == 'Album art from iTunes'
    assert win._format_art_origin('apple') == 'Album art from iTunes'
    assert win._format_art_origin('itunes/embed-600') == 'Album art from iTunes'
    assert win._format_art_origin('coverartarchive') == 'Album art from Cover Art Archive'
    win.destroy()


def test_format_group_merges_primary_and_additional(app):
    win = _make_window(app)
    assert win.format_group.get_title() == 'Format'
    assert win._encoder_row.get_ancestor(Adw.PreferencesGroup) is win.format_group
    assert win._also_encode_row.get_ancestor(Adw.PreferencesGroup) is win.format_group
    assert win._also_encode_row.get_title() == 'Portable Copy'
    assert win._settings_dialog.get_search_enabled()
    assert not win._also_encode_row.get_tooltip_text()
    assert not win._also_format_row.get_tooltip_text()
    assert not win._also_folder_row.get_tooltip_text()
    assert not win._existing_files_row.get_tooltip_text()
    # One Format group on the Output page — not a separate Extra Output group.
    dialog = win._settings_dialog
    dialog.set_visible_page_name('output')
    page = dialog.get_visible_page()

    def walk(widget, acc):
        if isinstance(widget, Adw.PreferencesGroup):
            acc.append(widget.get_title())
        child = widget.get_first_child() if hasattr(widget, 'get_first_child') else None
        while child is not None:
            walk(child, acc)
            child = child.get_next_sibling()

    groups = []
    walk(page, groups)
    assert 'Format' in groups
    assert 'Primary Format' not in groups
    assert 'Extra Output' not in groups
    assert groups.count('Format') == 1
    win.destroy()


def test_quality_row_title_follows_codec_and_hides_for_pcm(app):
    from ready2rip.settings_defs import quality_row_title

    win = _make_window(app)
    assert quality_row_title('flac') == 'Compression'
    win.store.update(encode_format='flac')
    win.sync_options_from_store()
    assert win._quality_row.get_visible() and win._quality_row.get_title() == 'Compression'

    win.store.update(encode_format='wavpack')
    win.sync_options_from_store()
    assert win._quality_row.get_title() == 'Compression'

    win.store.update(encode_format='wav')
    win.sync_options_from_store()
    assert not win._quality_row.get_visible()

    win.store.update(encode_format='aiff')
    win.sync_options_from_store()
    assert not win._quality_row.get_visible()

    win.store.update(also_encode=True, also_encode_format='mp3')
    win.sync_options_from_store()
    win._also_encode_row.set_expanded(True)
    assert win._also_quality_row.get_title() == 'Quality'

    win.store.update(also_encode_format='opus')
    win.sync_options_from_store()
    assert win._also_quality_row.get_title() == 'Bitrate'
    win.destroy()


def test_additional_format_quality_lists_cover_common_levels(app):
    win = _make_window(app)
    win.store.update(also_encode=True, also_encode_format='mp3')
    win.sync_options_from_store()
    win._also_encode_row.set_expanded(True)

    def labels() -> list[str]:
        model = win._also_quality_row.get_model()
        return [model.get_string(i) for i in range(model.get_n_items())]

    mp3 = labels()
    assert mp3 == [
        'V6 (~115 kbps)',
        'V4 (~165 kbps)',
        'V2 (~190 kbps)',
        'V0 (~245 kbps, Default)',
        '128 kbps CBR',
        '192 kbps CBR',
        '256 kbps CBR',
        '320 kbps CBR',
    ]
    assert win._also_quality_row.get_selected() == 3  # V0, the default

    win.store.update(also_encode_format='aac')
    win.sync_options_from_store()
    assert labels() == [
        '128 kbps CBR',
        '192 kbps CBR',
        '256 kbps CBR (Default)',
        '320 kbps CBR',
        'VBR 3 (~200 kbps)',
        'VBR 5 (~270 kbps)',
    ]

    win.store.update(also_encode_format='opus')
    win.sync_options_from_store()
    assert labels() == [
        '64 kbps VBR',
        '96 kbps VBR',
        '128 kbps VBR',
        '160 kbps VBR (Default)',
        '192 kbps VBR',
        '256 kbps VBR',
    ]

    win.store.update(also_encode_format='vorbis', vorbis_quality='q8')
    win.sync_options_from_store()
    assert win._also_quality_row.get_title() == 'Quality'
    assert labels() == [
        'Q4 (~128 kbps)',
        'Q5 (~160 kbps, Default)',
        'Q6 (~192 kbps)',
        'Q8 (~256 kbps)',
        'Q10 (~500 kbps)',
    ]
    assert win._also_quality_row.get_selected() == 3  # Q8
    win._also_quality_row.set_selected(4)
    assert win.store.get().vorbis_quality == 'q10'
    win.destroy()


def test_additional_format_folder_only_visible_for_custom_location(app):
    win = _make_window(app)
    win.store.update(also_encode=True, also_encode_folder='format_subdir')
    win.sync_options_from_store()
    win._also_encode_row.set_expanded(True)
    _iterate(50)
    assert not win._also_directory_row.get_visible()

    win.store.update(also_encode_folder='custom_folder')
    win.sync_options_from_store()
    _iterate(50)
    assert win._also_directory_row.get_visible()
    assert win._also_directory_row.get_title() == 'Folder'
    win.destroy()


def _lyrics_album() -> AlbumMetadata:
    album = _album()
    album.tracks[0].lyrics_synced = '[00:01.00]one\n[00:02.50]two\n[00:04.00]'
    album.tracks[0].lyrics = 'one\ntwo'
    album.tracks[1].lyrics = 'plain two\n\nsecond stanza'
    return album


def _load_with(win, album: AlbumMetadata) -> DiscInfo:
    info = _disc()
    win._disc = info
    win._ids = identifiers_from_disc(info)
    win._album = album
    win.stack.set_visible_child_name('disc')
    win._rebuild_track_list(info)
    win._fill_album_edit_fields(album)
    return info


def _children(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        child = child.get_next_sibling()


def _descendants(widget):
    for child in _children(widget):
        yield child
        yield from _descendants(child)


def test_lyrics_buttons_follow_each_track_and_name_their_kind(app):
    win = _make_window(app)
    win.store.update(fetch_lyrics=True)
    _load_with(win, _lyrics_album())
    buttons = win._track_lyrics_buttons
    assert len(buttons) == 11
    assert isinstance(buttons[1], Gtk.MenuButton)
    assert buttons[1].get_visible() and buttons[1].get_tooltip_text() == 'Show synced lyrics'
    assert buttons[2].get_visible() and buttons[2].get_tooltip_text() == 'Show plain lyrics'
    # No lyrics: no button, no tooltip, nothing to warn about.
    assert not buttons[3].get_visible() and not buttons[3].get_tooltip_text()
    assert buttons[1].has_css_class('flat') and buttons[1].has_css_class('circular')
    # Sits in a fixed slot between the extras toggle and the duration.
    slot = buttons[1].get_parent()
    kids = list(_children(slot.get_parent()))
    assert kids.index(slot) == 1 and 'ready2rip-track-dur' in kids[2].get_css_classes()
    # No leftover summary caption on the cover.
    assert not hasattr(win, 'cover_lyrics_label')
    win.destroy()


def test_lyrics_column_is_reserved_only_when_useful(app):
    win = _make_window(app)
    win.store.update(fetch_lyrics=False)
    _load_with(win, _album())
    slot = win._track_lyrics_buttons[1].get_parent()
    assert not slot.get_visible() and not win._track_lyrics_header.get_visible()
    win.store.update(fetch_lyrics=True)
    win._refresh_lyrics_indicators()
    assert slot.get_visible() and win._track_lyrics_header.get_visible()
    win.store.update(fetch_lyrics=False)
    win._refresh_lyrics_indicators()
    assert not slot.get_visible()
    win.destroy()


def test_lyrics_popover_shows_title_caption_and_clean_selectable_text(app):
    win = _make_window(app)
    win.store.update(fetch_lyrics=True)
    _load_with(win, _lyrics_album())
    synced = win._track_lyrics_buttons[1]
    synced.popup()
    _iterate(200)
    popover = synced.get_popover()
    assert popover is not None and popover.get_visible()
    labels = [w for w in _descendants(popover) if isinstance(w, Gtk.Label)]
    texts = [w.get_label() for w in labels]
    assert texts[0] == 'Track 1' and texts[1] == 'Synced'
    assert 'dimmed' in labels[1].get_css_classes()
    body = labels[2]
    assert body.get_label() == 'one\ntwo'  # timestamps stripped, trailing gap trimmed
    assert body.get_selectable()
    scroller = next(w for w in _descendants(popover) if isinstance(w, Gtk.ScrolledWindow))
    assert scroller.get_max_content_height() > 0 and scroller.get_propagate_natural_height()
    # Escape closes it (default autohide).
    assert popover.get_autohide()
    synced.popdown()
    _iterate(200)
    assert not popover.get_visible()

    plain = win._track_lyrics_buttons[2]
    plain.popup()
    _iterate(200)
    texts = [w.get_label() for w in _descendants(plain.get_popover()) if isinstance(w, Gtk.Label)]
    assert texts[1] == 'Plain' and texts[2] == 'plain two\n\nsecond stanza'
    plain.popdown()
    win.destroy()


def test_long_lyrics_scroll_within_a_capped_popover(app):
    win = _make_window(app)
    win.store.update(fetch_lyrics=True)
    album = _album()
    album.tracks[4].lyrics = '\n'.join(f'Line number {n} of a very long song' for n in range(300))
    _load_with(win, album)
    button = win._track_lyrics_buttons[5]
    button.popup()
    _iterate(300)
    scroller = next(
        w for w in _descendants(button.get_popover()) if isinstance(w, Gtk.ScrolledWindow)
    )
    assert scroller.get_height() <= scroller.get_max_content_height()
    assert scroller.get_vadjustment().get_upper() > scroller.get_vadjustment().get_page_size()
    assert scroller.get_overlay_scrolling()
    box = button.get_popover().get_child()
    text = next(
        w
        for w in _descendants(button.get_popover())
        if isinstance(w, Gtk.Label) and 'ready2rip-lyrics-text' in w.get_css_classes()
    )
    header = box.get_first_child()
    assert box.get_margin_start() == box.get_margin_end() == 0
    assert text.get_margin_start() == text.get_margin_end() == 12
    assert header.get_margin_start() == header.get_margin_end() == 12
    button.popdown()
    win.destroy()


def test_lyrics_arrive_live_silently(app, monkeypatch):
    win = _make_window(app)
    win.store.update(fetch_lyrics=True)
    album = _album()
    _load_with(win, album)
    toasts: list[str] = []
    monkeypatch.setattr(win, '_toast', lambda title, timeout=3: toasts.append(title))

    class _Client:
        def fetch_album(self, alb, disc=None, *, only_missing=True, on_track=None):
            found = 0
            for track in alb.tracks[:4]:
                if track.number == 2:
                    track.lyrics_synced = '[00:01.00]x'
                    found += 1
                elif track.number == 3:
                    track.lyrics = 'plain'
                    found += 1
                on_track(track, track.number in (2, 3))
                time.sleep(0.06)
            return found

    import ready2rip.metadata.lyrics as lyrics_mod

    monkeypatch.setattr(lyrics_mod, 'LrclibClient', _Client)
    win._start_lyrics_fetch(album)
    _iterate(900)
    buttons = win._track_lyrics_buttons
    assert buttons[2].get_tooltip_text() == 'Show synced lyrics'
    assert buttons[3].get_tooltip_text() == 'Show plain lyrics'
    assert not buttons[1].get_visible() and not buttons[4].get_visible()
    # Only the pre-existing fetch toasts; the indicator adds none.
    assert toasts == ['Fetching lyrics…', 'Lyrics found for 2 tracks']
    win.destroy()


def _tooltip_widgets(win):
    seen = []
    for widget in _descendants(win):
        tip = widget.get_tooltip_text()
        if tip:
            seen.append((widget, tip))
    return seen


def test_main_window_tooltips_only_on_icons_buttons_captions_and_checks(app):
    win = _make_window(app)
    win.store.update(fetch_lyrics=True)
    _load_with(win, _lyrics_album())
    win._apply_verify_results_to_rows(ar_results=[])
    allowed = (Gtk.Button, Gtk.MenuButton, Gtk.CheckButton, Gtk.Image, Gtk.Label)
    for widget, tip in _tooltip_widgets(win):
        name = type(widget).__name__
        assert isinstance(widget, allowed), f'{name} has a tooltip: {tip!r}'
        assert not isinstance(widget, (Gtk.ListBoxRow, Gtk.Box, Gtk.Picture, Adw.PreferencesRow))
        assert not tip.endswith('.'), tip
        assert tip[0].isupper(), tip
        if isinstance(widget, Gtk.Button) and widget.get_label():
            # Never just repeat the visible text.
            assert tip.lower() != widget.get_label().lower(), tip
    # No tooltip on the cover picture, the rows or the album fields.
    assert not win.cover_picture.get_tooltip_text()
    for row in win._album_field_rows:
        assert not row.get_tooltip_text()
    for row in win._track_rows:
        assert not row.get_tooltip_text()
    win.destroy()


def test_header_tooltips_name_the_shortcut(app):
    win = _make_window(app)
    assert win.eject_button.get_tooltip_text() == 'Eject Disc (Ctrl+E)'
    assert win.find_release_button.get_tooltip_text() == 'Find Release (Ctrl+F)'
    assert win.menu_button.get_tooltip_text() == 'Main Menu'
    _load_with(win, _album())
    win._sync_rip_button()
    assert win.rip_button.get_tooltip_text() == 'Rip 11 selected tracks (Ctrl+R)'
    win.destroy()


# --- Narrow widths: nothing clips, extras and lyrics stay reachable ----------

# Measured on the tree before the lyrics column existed (1x text, results shown).
PRE_LYRICS_WINDOW_MIN = 360
PRE_LYRICS_CONTENT_MIN = 346


def _page_scroller(win):
    return next(
        w
        for w in _descendants(win)
        if isinstance(w, Gtk.ScrolledWindow)
        and w.get_mapped()
        and w.get_vadjustment().get_upper() > 0
    )


def _narrow_window(app, *, width=800):
    win = _make_window(app)
    win.store.update(fetch_lyrics=True)
    album = _lyrics_album()
    album.tracks[2].title = 'A very long track title that cannot possibly fit in a narrow window'
    album.tracks[2].artist = 'An equally long list of artists; another artist; and one more'
    _load_with(win, album)
    for image in win._track_status_labels.values():  # Verify results are showing
        image.set_from_icon_name('emblem-ok-symbolic')
        image.set_visible(True)
    win._apply_track_layout()
    _resize(win, width)
    return win


def _resize(win, width):
    win.set_default_size(width, 700)
    _iterate(350)


def _open(button: Gtk.MenuButton) -> Gtk.Popover:
    """Pop the button's popover up. Without a window manager (headless X) the
    toplevel's focus can bounce and drop the first popup, so retry a few times."""
    for _attempt in range(4):
        button.popup()
        _iterate(200)
        popover = button.get_popover()
        if popover is not None and popover.get_visible():
            return popover
    raise AssertionError('popover did not open')


def _content_min(win) -> tuple[int, int]:
    scroller = _page_scroller(win)
    return scroller.get_child().measure(Gtk.Orientation.HORIZONTAL, -1)[0], scroller.get_width()


def test_minimum_width_is_not_larger_than_before_the_lyrics_column(app):
    win = _narrow_window(app)
    _resize(win, 1)  # as narrow as the window allows
    assert win.measure(Gtk.Orientation.HORIZONTAL, -1)[0] <= PRE_LYRICS_WINDOW_MIN
    content, viewport = _content_min(win)
    assert viewport <= PRE_LYRICS_WINDOW_MIN
    assert content <= PRE_LYRICS_CONTENT_MIN and content <= viewport
    win.destroy()


def test_nothing_clips_at_any_width_from_minimum_to_wide(app):
    win = _narrow_window(app)
    for width in (1, 370, 380, 392, 420, 470, 480, 490, 500, 520, 620, 700):
        _resize(win, width)
        content, viewport = _content_min(win)
        assert content <= viewport, (width, content, viewport)
        for slot in win._track_dur_size.get_widgets() + win._track_status_size.get_widgets():
            if not slot.get_mapped():
                continue
            ok, rect = slot.compute_bounds(_page_scroller(win))
            assert ok and rect.get_x() >= 0 and rect.get_x() + rect.get_width() <= viewport + 1, (
                width
            )
    win.destroy()


def test_breakpoint_hides_chevron_and_lyrics_button_only_at_narrow_widths(app):
    win = _narrow_window(app, width=700)
    toggle = win._track_credit_expanders[1]
    slots = [toggle.get_parent(), win._track_lyrics_buttons[1].get_parent()]
    slots += [win._track_extras_header, win._track_lyrics_header]

    def shown():
        return [bool(w.get_visible()) for w in slots]

    assert shown() == [True] * 4 and not win._track_tight
    _resize(win, 450)  # compact: artist under title, but the columns all fit
    assert win._track_compact and not win._track_tight and shown() == [True] * 4
    _resize(win, 1)
    assert win._track_tight and win._track_compact and shown() == [False] * 4
    # Time and Verify stay.
    assert win._track_dur_size.get_widgets()[0].get_mapped()
    assert all(img.get_parent().get_visible() for img in win._track_status_labels.values())
    _resize(win, 450)
    assert not win._track_tight and shown() == [True] * 4
    _resize(win, 700)
    assert not win._track_compact and shown() == [True] * 4
    win.destroy()


def test_tapping_a_row_opens_extras_with_a_lyrics_button_at_narrow_widths(app):
    win = _narrow_window(app, width=700)
    row, toggle = win._track_data_rows[1], win._track_credit_expanders[1]
    extras = win._track_lyrics_extras_buttons
    # Wide: rows are plain, the extras hold no Lyrics button, activation is inert.
    assert not row.get_activatable() and not extras[1].get_visible()
    row.activate()
    assert not toggle.get_active()
    _resize(win, 1)
    assert row.get_activatable() and row.get_parent() is not None
    assert not win._track_lyrics_buttons[1].get_parent().get_visible()
    row.activate()  # a tap on the row
    _iterate(250)
    assert toggle.get_active() and win._track_credit_revealers[1].get_reveal_child()
    # Lyrics only where a track has them, same popover as the row button.
    assert extras[1].get_visible() and extras[2].get_visible() and not extras[3].get_visible()
    assert extras[1].get_child().get_label() == 'Lyrics'
    popover = _open(extras[1])
    texts = [w.get_label() for w in _descendants(popover) if isinstance(w, Gtk.Label)]
    assert texts[:2] == ['Track 1', 'Synced'] and 'one\ntwo' in texts
    extras[1].popdown()
    row.activate()  # tap again closes
    _iterate(250)
    assert not toggle.get_active()
    # Header rows never react; wide again puts the row button back.
    assert not win._track_rows[0].get_activatable()
    _resize(win, 700)
    assert not row.get_activatable() and not extras[1].get_visible()
    assert win._track_lyrics_buttons[1].get_parent().get_visible()
    win.destroy()


def test_title_and_artist_ellipsize_and_shrink_before_time_and_verify(app):
    win = _narrow_window(app, width=700)
    wide_time = win._track_dur_size.get_widgets()[0].get_width()
    wide_status = win._track_status_size.get_widgets()[0].get_width()
    title = win._track_title_labels[3]
    assert title.get_ellipsize() == Pango.EllipsizeMode.END
    assert win._track_artist_labels[3].get_ellipsize() == Pango.EllipsizeMode.END
    wide_title = title.get_width()
    for width in (1, 420):
        _resize(win, width)
        assert 0 < title.get_width() < wide_title
        assert title.get_width() < title.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        assert win._track_dur_size.get_widgets()[0].get_width() == wide_time
        assert win._track_status_size.get_widgets()[0].get_width() == wide_status
    win.destroy()


def test_header_columns_stay_aligned_with_the_rows_at_every_size_class(app):
    win = _narrow_window(app, width=700)
    scroller = _page_scroller(win)

    def x_of(widget):
        ok, rect = widget.compute_bounds(scroller)
        assert ok
        return round(rect.get_x()), round(rect.get_width())

    header = win._track_rows[0]
    for width in (1, 420, 490, 700):
        _resize(win, width)
        h_time = next(
            w for w in _descendants(header) if 'ready2rip-track-dur' in w.get_css_classes()
        )
        h_status = next(
            w for w in _descendants(header) if 'ready2rip-track-status' in w.get_css_classes()
        )
        row_time = next(
            w
            for w in _descendants(win._track_data_rows[1])
            if 'ready2rip-track-dur' in w.get_css_classes()
        )
        row_status = win._track_status_labels[1].get_parent()
        assert x_of(h_time) == x_of(row_time), width
        assert x_of(h_status) == x_of(row_status), width
        h_title, h_artist = win._track_header_fields[1], win._track_header_fields[2]
        assert x_of(h_title)[0] == x_of(win._track_title_fields[1])[0], width
        if h_artist.get_visible():
            assert x_of(h_artist)[0] == x_of(win._track_artist_fields[1])[0], width
    win.destroy()


def test_header_title_follows_the_album(app):
    win = _make_window(app)
    assert win.window_title.get_title() == 'Ready to Rip'
    assert not (win.window_title.get_subtitle() or '')
    _load_with(win, _album())
    win._update_album_header(win._disc, win._album)
    assert win.window_title.get_title() == 'Fortitude'
    assert win.window_title.get_subtitle() == 'Gojira'
    win._album_title_row.set_text('Edited Title')
    win._album_artist_row.set_text('Edited Artist')
    _iterate(40)
    assert win.window_title.get_title() == 'Edited Title'
    assert win.window_title.get_subtitle() == 'Edited Artist'
    win._album_title_row.set_text('')
    _iterate(40)
    assert win.window_title.get_title() == 'Ready to Rip'
    win.destroy()


def test_two_pane_sidebar_and_cover_stay_fixed(app):
    from ready2rip.ui.cover_layout import two_pane_cover_edge

    win = _make_window(app)
    album = _album()
    album.title = 'A very long album title that must stay inside the sidebar column ' * 3
    _load_with(win, album)
    win._update_album_header(win._disc, win._album)
    win.set_default_size(1100, 720)
    _iterate(400)
    assert win._two_pane
    assert win.sidebar_toolbar.get_width() == 360
    edge = two_pane_cover_edge()
    assert win._cover_display_size == edge
    assert edge == 312
    win._release_details.expander.set_expanded(True)
    win._release_details._views['label'].set_subtitle(
        'A very long record label name that must stay inside the sidebar column'
    )
    _iterate(200)
    assert win.sidebar_toolbar.get_width() == 360
    assert win._cover_display_size == edge
    win.destroy()


def test_keyboard_select_all_skips_text_fields(app):
    win = _make_window(app)
    _load_with(win, _album())
    win._set_all_tracks(False)
    win._album_title_row.grab_focus()
    _iterate(40)
    assert win._on_window_key_pressed(None, Gdk.KEY_a, 0, Gdk.ModifierType.CONTROL_MASK) is False
    assert not all(check.get_active() for check in win._track_checks.values())
    win.set_focus(None)
    _iterate(20)
    assert win._on_window_key_pressed(None, Gdk.KEY_a, 0, Gdk.ModifierType.CONTROL_MASK) is True
    assert all(check.get_active() for check in win._track_checks.values())
    shift_ctrl = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
    assert win._on_window_key_pressed(None, Gdk.KEY_a, 0, shift_ctrl) is True
    assert not any(check.get_active() for check in win._track_checks.values())
    win.destroy()


def test_cover_drop_path_and_undo_restore(app, tmp_path):
    from gi.repository import GdkPixbuf, Gio

    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 32, 32)
    pixbuf.fill(0xC04020FF)
    cover = tmp_path / 'cover.png'
    pixbuf.savev(str(cover), 'png', [], [])
    other = tmp_path / 'notes.txt'
    other.write_text('not artwork', encoding='utf-8')

    assert window_mod._dropped_artwork_path(Gio.File.new_for_path(str(cover))) == str(cover)
    assert window_mod._dropped_artwork_path(Gio.File.new_for_path(str(other))) is None

    win = _make_window(app)
    _load_with(win, _album())
    assert win._artwork is None
    snap = win._artwork_snapshot()
    assert win._apply_local_artwork_path(str(cover))
    assert win._artwork is not None
    win._restore_artwork_snapshot(snap)
    assert win._artwork is None
    win._on_clear_art_clicked()
    win.destroy()


def test_output_naming_subpage_and_natural_dialog_size(app):
    from ready2rip.paths import (
        DEFAULT_ALBUM_FOLDER_TEMPLATE,
        DEFAULT_FILENAME_TEMPLATE,
        naming_preset_summary,
    )

    win = _make_window(app)
    dialog = win._settings_dialog
    assert dialog.get_content_height() != 700
    dialog.set_visible_page_name('output')
    assert dialog.get_visible_page().get_icon_name() == 'folder-symbolic'
    win.sync_options_from_store()
    expected = naming_preset_summary(
        win.store.get().album_folder_template or DEFAULT_ALBUM_FOLDER_TEMPLATE,
        win.store.get().filename_template or DEFAULT_FILENAME_TEMPLATE,
    )
    assert win.naming_row.get_title() == 'File & Folder Naming'
    assert win.naming_row.get_use_markup() is False
    assert win.naming_row.get_subtitle() == expected
    assert win.naming_row.get_activatable()
    icons = [
        widget.get_icon_name()
        for widget in _descendants(win.naming_row)
        if isinstance(widget, Gtk.Image)
    ]
    assert 'go-next-symbolic' in icons
    win._on_naming_row_activated()
    _iterate(80)
    assert win._naming_page is not None
    assert win.folder_naming_group.get_title() == 'Album Folder'
    assert win.filename_naming_group.get_title() == 'Track Filename'
    win.destroy()


def test_opening_preferences_emits_no_pango_markup_warnings(app, capfd):
    capfd.readouterr()
    win = window_mod.Ready2RipWindow(application=app)
    win.set_default_size(800, 600)
    win.present()
    _iterate(150)
    win._on_preferences()
    _iterate(150)
    win._settings_dialog.set_visible_page_name('output')
    _iterate(80)
    captured = capfd.readouterr()
    blob = f'{captured.out}\n{captured.err}'
    assert 'Failed to set text' not in blob
    assert 'parsing markup' not in blob
    assert "Couldn't parse markup" not in blob
    assert win.naming_row.get_use_markup() is False
    assert win.naming_row.get_title() == 'File & Folder Naming'
    win.destroy()


def test_tracks_header_shows_runtime_when_wide_and_omits_it_when_narrow(app):
    win = _make_window(app)
    win.set_default_size(900, 700)
    _iterate(80)
    info = _load(win)
    _iterate(80)
    assert win.track_edit_group.get_title() == f'Tracks · {info.track_count} · {info.runtime_label}'

    _resize(win, 500)
    _iterate(200)
    win._sync_tracks_header()
    assert win.track_edit_group.get_title() == f'Tracks · {info.track_count}'
    win.destroy()


def test_unchecked_track_row_text_is_dimmed(app):
    win = _make_window(app)
    _load(win)
    _iterate(40)
    title = win._track_title_labels[1]
    check = win._track_checks[1]
    assert 'dimmed' not in title.get_css_classes()
    check.set_active(False)
    assert 'dimmed' in title.get_css_classes()
    assert 'dimmed' not in check.get_css_classes()
    assert check.get_sensitive()
    check.set_active(True)
    assert 'dimmed' not in title.get_css_classes()
    win.destroy()


def test_verify_column_is_icon_only_with_status_tooltip(app):
    from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult
    from ready2rip.icons import resolve_icon_name
    from ready2rip.rip.engine_types import RipResult
    from ready2rip.rip.outcome import TrackRipStatus

    win = _make_window(app)
    _load(win)
    result = AccurateRipResult(
        1,
        AccurateRipConfidence.MATCH,
        confidence_count=8,
        crc_v2='11223344',
    )
    win._verify_display = {1: result}
    win._apply_track_badges(
        RipResult(
            success=True,
            track_statuses=[
                TrackRipStatus(
                    number=1,
                    category='accuraterip',
                    label='AccurateRip Verified',
                )
            ],
        )
    )
    icon = win._track_status_labels[1]
    assert icon.get_visible()
    assert icon.get_icon_name() == resolve_icon_name('emblem-ok-symbolic', win.get_display())
    tip = icon.get_tooltip_text() or ''
    assert 'AccurateRip Verified' in tip
    assert 'confidence 8' in tip
    slot = icon.get_parent()
    labels = [
        child
        for child in _descendants(slot)
        if isinstance(child, Gtk.Label) and (child.get_label() or '').strip()
    ]
    assert labels == []
    header = win._track_status_header
    assert header.get_halign() == Gtk.Align.CENTER
    assert icon.get_halign() == Gtk.Align.CENTER
    win.destroy()


def test_two_pane_sidebar_packs_rip_left_and_search_eject_right(app):
    win = _make_window(app)
    win.set_default_size(1100, 720)
    _load(win)
    _iterate(200)
    if not win._split_chrome:
        win.destroy()
        pytest.skip('two-pane layout did not activate')
    assert win._header_holds(win.sidebar_header, win.rip_button)
    assert win._header_holds(win.sidebar_header, win.find_release_button)
    assert win._header_holds(win.sidebar_header, win.eject_button)
    rip = win.rip_button.compute_bounds(win.sidebar_header)[1]
    search = win.find_release_button.compute_bounds(win.sidebar_header)[1]
    eject = win.eject_button.compute_bounds(win.sidebar_header)[1]
    assert rip.get_x() < search.get_x() < eject.get_x()
    win.destroy()
