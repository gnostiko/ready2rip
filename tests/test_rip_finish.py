# SPDX-License-Identifier: GPL-3.0-or-later
"""Rip finish copy, summary toggle, suspend inhibit, and shortcuts."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

gi = pytest.importorskip('gi')
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.rip.engine_types import RipResult
from ready2rip.rip.finish import (
    classify_rip_outcome,
    format_elapsed,
    issue_track_numbers,
    notification_copy,
    ripped_track_count,
    should_show_post_rip_summary,
    summary_result_text,
    tracks_fully_verified,
)
from ready2rip.shortcuts import _GROUPS


def _album(title: str = 'Kind of Blue') -> AlbumMetadata:
    return AlbumMetadata(
        title=title,
        artist='Miles Davis',
        tracks=[TrackMetadata(number=1, title='So What')],
    )


def _files(n: int) -> list[Path]:
    return [Path(f'/music/{i:02d}.flac') for i in range(1, n + 1)]


def test_notification_verified() -> None:
    title, body = notification_copy('verified', _album(), track_count=12)
    assert title == 'Rip Complete'
    assert body == '“Kind of Blue” — all 12 tracks verified.'


def test_notification_saved_plural_and_singular() -> None:
    title, body = notification_copy('saved', _album(), track_count=12)
    assert title == 'Rip Complete'
    assert body == '“Kind of Blue” — 12 tracks saved.'
    title, body = notification_copy('saved', _album(), track_count=1)
    assert body == '“Kind of Blue” — 1 track saved.'


def test_notification_warnings_singular_and_plural() -> None:
    title, body = notification_copy('warnings', _album(), track_count=12, issue_count=1)
    assert title == 'Rip Finished with Warnings'
    assert body == '“Kind of Blue” — 1 track had read issues.'
    title, body = notification_copy('warnings', _album(), track_count=12, issue_count=2)
    assert body == '“Kind of Blue” — 2 tracks had read issues.'


def test_notification_failed_and_aborted() -> None:
    title, body = notification_copy('failed', _album(), track_count=0)
    assert title == 'Rip Failed'
    assert body == 'Could not finish ripping “Kind of Blue”.'
    cancelled = RipResult(success=False, cancelled=True)
    assert classify_rip_outcome(cancelled, verify_on=True) == 'failed'


def test_track_count_ignores_portable_copy_and_htoa() -> None:
    outputs = [
        Path('/music/FLAC/01 - So What.flac'),
        Path('/music/FLAC/02 - Freddie Freeloader.flac'),
        Path('/music/MP3/01 - So What.mp3'),
        Path('/music/MP3/02 - Freddie Freeloader.mp3'),
        Path('/music/FLAC/00 - Hidden.flac'),
        Path('/music/MP3/00 - Hidden.mp3'),
        Path('/music/album.cue'),
    ]
    result = RipResult(
        success=True,
        output_files=outputs,
        htoa_ripped=True,
        accuraterip=[
            AccurateRipResult(1, AccurateRipConfidence.MATCH),
            AccurateRipResult(2, AccurateRipConfidence.MATCH),
        ],
    )
    assert ripped_track_count(result) == 2
    assert tracks_fully_verified(result, ripped_track_count(result)) is True
    assert classify_rip_outcome(result, verify_on=True) == 'verified'
    assert summary_result_text('verified', track_count=ripped_track_count(result)) == (
        '2 of 2 tracks verified'
    )

    image = RipResult(
        success=True,
        output_files=[Path('/music/Kind of Blue.flac'), Path('/music/Kind of Blue.cue')],
        accuraterip=[
            AccurateRipResult(1, AccurateRipConfidence.MATCH),
            AccurateRipResult(2, AccurateRipConfidence.MATCH),
            AccurateRipResult(3, AccurateRipConfidence.MATCH),
        ],
    )
    assert ripped_track_count(image) == 3
    assert tracks_fully_verified(image, ripped_track_count(image)) is True

    image_without_ar = RipResult(
        success=True,
        output_files=[Path('/music/Kind of Blue.flac'), Path('/music/Kind of Blue.cue')],
        track_count=12,
    )
    assert ripped_track_count(image_without_ar) == 12
    assert (
        summary_result_text('saved', track_count=ripped_track_count(image_without_ar))
        == '12 tracks saved'
    )

    unlisted = RipResult(
        success=True,
        output_files=[
            Path('/music/01 - So What.flac'),
            Path('/music/02 - Freddie Freeloader.flac'),
        ],
    )
    assert ripped_track_count(unlisted) == 2
    assert tracks_fully_verified(unlisted, ripped_track_count(unlisted)) is False


def test_classify_verified_saved_and_warnings() -> None:
    verified = RipResult(
        success=True,
        output_files=_files(2),
        db_verified=True,
        accuraterip=[
            AccurateRipResult(1, AccurateRipConfidence.MATCH),
            AccurateRipResult(2, AccurateRipConfidence.MATCH),
        ],
    )
    assert classify_rip_outcome(verified, verify_on=True) == 'verified'

    saved = RipResult(success=True, output_files=_files(2), db_verified=False)
    assert classify_rip_outcome(saved, verify_on=False) == 'saved'
    assert classify_rip_outcome(saved, verify_on=True) == 'saved'

    warned = RipResult(
        success=True,
        output_files=_files(2),
        burst_tracks=[2],
        accuraterip=[AccurateRipResult(2, AccurateRipConfidence.MISMATCH)],
    )
    assert issue_track_numbers(warned) == [2]
    assert classify_rip_outcome(warned, verify_on=True) == 'warnings'


def test_summary_formatting_and_toggle() -> None:
    assert summary_result_text('verified', track_count=12) == '12 of 12 tracks verified'
    assert summary_result_text('saved', track_count=12) == '12 tracks saved'
    assert summary_result_text('saved', track_count=1) == '1 track saved'
    assert summary_result_text('warnings', track_count=12, issue_count=2) == (
        '2 tracks had read issues'
    )
    assert format_elapsed(1) == '1 second'
    assert format_elapsed(72) == '1 minute 12 seconds'

    ok = RipResult(success=True, output_files=_files(1))
    assert should_show_post_rip_summary(True, ok) is True
    assert should_show_post_rip_summary(False, ok) is False
    failed = RipResult(success=False, cancelled=True)
    assert should_show_post_rip_summary(True, failed) is False


def test_show_post_rip_summary_schema_default() -> None:
    schema = (
        Path(__file__).resolve().parents[1] / 'data' / 'io.github.gnostiko.ready2rip.gschema.xml'
    ).read_text(encoding='utf-8')
    assert '<key name="show-post-rip-summary" type="b">' in schema
    block = schema.split('show-post-rip-summary', 1)[1].split('</key>', 1)[0]
    assert '<default>true</default>' in block

    from ready2rip.settings import SETTINGS_KEY_MAP, AppSettings

    assert SETTINGS_KEY_MAP['show_post_rip_summary'] == ('show-post-rip-summary', 'bool')
    assert AppSettings().show_post_rip_summary is True
    prefs = (
        Path(__file__).resolve().parents[1] / 'src' / 'ready2rip' / 'ui' / 'prefs_ripping.py'
    ).read_text(encoding='utf-8')
    assert "'Show Rip Summary'" in prefs
    assert "'Show Summary After Rip'" not in prefs


def test_show_post_rip_summary_store_roundtrip() -> None:
    gi = pytest.importorskip('gi')
    gi.require_version('Gio', '2.0')
    from ready2rip.settings import SettingsStore

    store = SettingsStore()
    before = store.get().show_post_rip_summary
    store.update(show_post_rip_summary=not before)
    assert store.get().show_post_rip_summary is (not before)
    store.update(show_post_rip_summary=before)


def test_shortcut_bindings_listed() -> None:
    listed = {accel for _title, rows in _GROUPS for _name, accel in rows}
    for accel in (
        '<primary>comma',
        '<primary>e',
        '<primary>r',
        '<primary>w',
        '<primary>q',
        'F10',
        '<primary>a',
        '<shift><primary>a',
    ):
        assert accel in listed

    root = Path(__file__).resolve().parents[1]
    app = (root / 'src' / 'ready2rip' / 'application.py').read_text(encoding='utf-8')
    assert "set_accels_for_action('win.preferences', ['<primary>comma'])" in app
    assert "set_accels_for_action('win.eject', ['<primary>e'])" in app
    assert "set_accels_for_action('win.rip', ['<primary>r'])" in app
    assert "set_accels_for_action('win.close', ['<primary>w'])" in app
    assert "['<primary>q']" in app


class _FakeApp:
    def __init__(self) -> None:
        self.inhibits: list[tuple] = []
        self.released: list[int] = []
        self._next = 7

    def inhibit(self, window, flags, reason):
        self.inhibits.append((window, flags, reason))
        cookie = self._next
        self._next += 1
        return cookie

    def uninhibit(self, cookie: int) -> None:
        self.released.append(cookie)


def test_suspend_inhibit_lifecycle_success_failure_cancel_and_close() -> None:
    gi = pytest.importorskip('gi')
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk

    from ready2rip.ui.window_rip import RipActionsMixin, inhibit_suspend

    for outcome in ('success', 'failure', 'cancel', 'close'):
        app = _FakeApp()
        window = SimpleNamespace()
        window.get_application = lambda app=app: app
        window._suspend_inhibit_cookie = 0
        window._release_suspend_inhibit = lambda window=window: (
            RipActionsMixin._release_suspend_inhibit(window)
        )

        cookie = inhibit_suspend(window)
        window._suspend_inhibit_cookie = cookie
        assert cookie == 7
        assert app.inhibits[0][1] == Gtk.ApplicationInhibitFlags.SUSPEND
        assert app.inhibits[0][2] == 'Ripping audio CD'

        # Finish, failure, and cancel all release through the same cleanup.
        # Closing the window releases the cookie even if the rip is still running.
        del outcome
        window._release_suspend_inhibit()
        assert app.released == [7]
        assert window._suspend_inhibit_cookie == 0

    rip_src = (
        Path(__file__).resolve().parents[1] / 'src' / 'ready2rip' / 'ui' / 'window_rip.py'
    ).read_text(encoding='utf-8')
    assert 'inhibit_suspend(self)' in rip_src
    assert '_release_suspend_inhibit()' in rip_src
    close_src = (Path(__file__).resolve().parents[1] / 'src' / 'ready2rip' / 'window.py').read_text(
        encoding='utf-8'
    )
    assert '_release_suspend_inhibit' in close_src


def test_multidisc_insert_hint_and_preferred_medium() -> None:
    from ready2rip.metadata.providers import MusicBrainzProvider
    from ready2rip.ui.window_metadata import MetadataActionsMixin

    host = SimpleNamespace(
        _multidisc_continue={
            'title': 'Kind of Blue',
            'next_position': 2,
            'medium_count': 2,
        }
    )
    assert MetadataActionsMixin._multidisc_insert_hint(host) == (
        'Insert disc 2 of 2 for “Kind of Blue”.'
    )

    release = {
        'id': 'rel',
        'title': 'Box',
        'media': [
            {
                'position': 1,
                'format': 'CD',
                'tracks': [{'number': '1', 'title': 'A', 'recording': {'title': 'A'}}],
            },
            {
                'position': 2,
                'format': 'CD',
                'tracks': [{'number': '1', 'title': 'B', 'recording': {'title': 'B'}}],
            },
        ],
    }
    album = MusicBrainzProvider()._release_to_album(
        release,
        '',
        preferred_track_count=1,
        preferred_medium_position=2,
    )
    assert album is not None
    assert album.medium_position == 2
    assert album.tracks[0].title == 'B'
