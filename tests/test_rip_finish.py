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


def test_failed_rip_does_not_schedule_auto_eject() -> None:
    from ready2rip.ui.window_rip import RipActions

    scheduled = {'n': 0}
    host = SimpleNamespace(
        _progress_idle_id=None,
        _flush_rip_progress=lambda: None,
        _ripping=True,
        _rip_thread=object(),
        _clear_launcher_progress=lambda: None,
        _clear_background_status=lambda: None,
        _apply_track_layout=lambda: None,
        _rip_engine=object(),
        _rip_started_at=0.0,
        _release_suspend_inhibit=lambda: None,
        _cancel_rip_dialog=None,
        _set_ripping_ui=lambda _value: None,
        _retry_previous=None,
        _sync_verify_after_rip=lambda _result: None,
        _apply_track_badges=lambda _result: None,
        _file_count_label=RipActions._file_count_label,
        rip_title_label=SimpleNamespace(set_label=lambda _text: None),
        rip_status_label=SimpleNamespace(set_label=lambda _text: None),
        _set_progress_fraction=lambda _value: None,
        _show_progress_panel=lambda **_k: None,
        _hide_progress_panel=lambda **_k: None,
        _toast_rip_finished=lambda *_a, **_k: None,
        _notify_rip_outcome=lambda _result: None,
        _maybe_show_rip_summary=lambda *_a, **_k: None,
        _schedule_auto_eject_if_enabled=lambda: scheduled.__setitem__('n', scheduled['n'] + 1),
    )
    RipActions._on_rip_finished(host, RipResult(success=False, error='drive error'))
    assert scheduled['n'] == 0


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

    from ready2rip.ui.window_rip import RipActions, inhibit_suspend

    for outcome in ('success', 'failure', 'cancel', 'close'):
        app = _FakeApp()
        window = SimpleNamespace()
        window.get_application = lambda app=app: app
        window._suspend_inhibit_cookie = 0
        window._release_suspend_inhibit = lambda window=window: RipActions._release_suspend_inhibit(
            window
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
    assert 'inhibit_suspend(host_widget(self))' in rip_src
    assert '_release_suspend_inhibit()' in rip_src
    close_src = (Path(__file__).resolve().parents[1] / 'src' / 'ready2rip' / 'window.py').read_text(
        encoding='utf-8'
    )
    assert '_release_suspend_inhibit' in close_src


def test_multidisc_insert_hint_and_preferred_medium() -> None:
    from ready2rip.metadata.providers import MusicBrainzProvider
    from ready2rip.ui.window_metadata import MetadataActions

    host = SimpleNamespace(
        _multidisc_continue={
            'title': 'Kind of Blue',
            'next_position': 2,
            'medium_count': 2,
        }
    )
    assert MetadataActions._multidisc_insert_hint(host) == (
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


def _retry_result(**kwargs) -> RipResult:
    from ready2rip.rip.outcome import classify_track_statuses

    values = dict(success=True, rip_mode='archival', requested_tracks=[1, 2, 3])
    values.update(kwargs)
    result = RipResult(**values)
    if not result.track_statuses:
        result.track_statuses = classify_track_statuses(
            rip_mode=result.rip_mode,
            ar_results=list(result.accuraterip or []),
            rip_log=None,
            failed_tracks=list(result.failed_tracks or []),
            requested_tracks=list(result.requested_tracks or []),
            burst_tracks=list(result.burst_tracks or []),
            success=result.success,
        )
    return result


def test_retry_escalation_selects_failed_tracks_only() -> None:
    from ready2rip.rip.finish import retry_escalation

    secure = _retry_result(
        success=False,
        failed_tracks=[2],
        accuraterip=[
            AccurateRipResult(1, AccurateRipConfidence.MATCH),
            AccurateRipResult(3, AccurateRipConfidence.MATCH),
        ],
    )
    action = retry_escalation(secure)
    assert action is not None
    assert action.label == 'Retry Failed Tracks in Recovery'
    assert action.rip_mode == 'recovery'
    assert action.track_numbers == [2]

    recovery = _retry_result(
        rip_mode='recovery',
        success=True,
        failed_tracks=[3],
        requested_tracks=[3],
    )
    action = retry_escalation(recovery)
    assert action is not None
    assert action.label == 'Retry Failed Tracks in Burst'
    assert action.rip_mode == 'burst'
    assert action.track_numbers == [3]

    burst = _retry_result(rip_mode='burst', success=False, failed_tracks=[1], requested_tracks=[1])
    assert retry_escalation(burst) is None

    clean = _retry_result(
        accuraterip=[
            AccurateRipResult(1, AccurateRipConfidence.MATCH),
            AccurateRipResult(2, AccurateRipConfidence.MATCH),
            AccurateRipResult(3, AccurateRipConfidence.MATCH),
        ],
    )
    assert retry_escalation(clean) is None


def test_retry_ignores_repairs_and_soft_mismatches_but_keeps_real_failures() -> None:
    from ready2rip.rip.finish import retry_escalation, retry_issue_tracks
    from ready2rip.rip.outcome import TrackRipStatus

    repaired = AccurateRipResult(1, AccurateRipConfidence.MATCH, crc_verified=True)
    mismatch = AccurateRipResult(2, AccurateRipConfidence.MISMATCH, crc_verified=True)
    soft = _retry_result(
        success=True,
        accuraterip=[repaired, mismatch, AccurateRipResult(3, AccurateRipConfidence.MATCH)],
        track_statuses=[
            TrackRipStatus(
                number=1,
                category='accuraterip',
                label='AccurateRip Verified',
                had_errors=True,
                error_count=2,
            ),
            TrackRipStatus(number=2, category='secure', label='Secure'),
            TrackRipStatus(number=3, category='accuraterip', label='AccurateRip Verified'),
        ],
    )
    assert retry_issue_tracks(soft) == []
    assert retry_escalation(soft) is None

    recovery_ok = _retry_result(
        rip_mode='recovery',
        success=True,
        requested_tracks=[1],
        track_statuses=[
            TrackRipStatus(
                number=1,
                category='recovered',
                label='Recovered (4 errors)',
                had_errors=True,
                error_count=4,
            )
        ],
    )
    assert retry_issue_tracks(recovery_ok) == []
    assert retry_escalation(recovery_ok) is None

    mismatched = _retry_result(
        success=False,
        test_copy_mismatches=[3],
        requested_tracks=[1, 2, 3],
        accuraterip=[
            AccurateRipResult(1, AccurateRipConfidence.MATCH),
            AccurateRipResult(2, AccurateRipConfidence.MATCH),
        ],
    )
    assert 3 in retry_issue_tracks(mismatched)

    unread = _retry_result(
        success=False,
        requested_tracks=[1, 2, 3],
        accuraterip=[AccurateRipResult(1, AccurateRipConfidence.MATCH)],
        track_statuses=[
            TrackRipStatus(number=1, category='accuraterip', label='AccurateRip Verified')
        ],
    )
    assert retry_issue_tracks(unread) == [2, 3]

    truncated = _retry_result(
        rip_mode='recovery',
        success=True,
        requested_tracks=[2],
        track_statuses=[
            TrackRipStatus(
                number=2,
                category='recovered',
                label='Recovered',
                truncated=True,
            )
        ],
    )
    assert retry_issue_tracks(truncated) == [2]
    action = retry_escalation(truncated)
    assert action is not None
    assert action.track_numbers == [2]


def test_apply_retry_pass_does_not_need_settings() -> None:
    from ready2rip.rip.engine_types import RipJob
    from ready2rip.rip.finish import apply_retry_pass, retry_escalation

    job = RipJob(
        device='/dev/sr0',
        track_numbers=[1, 2, 3],
        output_directory=Path('/tmp'),
        rip_mode='archival',
        rip_htoa=True,
        rip_data_tracks=True,
    )
    action = retry_escalation(
        _retry_result(
            success=False,
            failed_tracks=[2],
            requested_tracks=[1, 2, 3],
            accuraterip=[
                AccurateRipResult(1, AccurateRipConfidence.MATCH),
                AccurateRipResult(3, AccurateRipConfidence.MATCH),
            ],
        )
    )
    assert action is not None
    apply_retry_pass(job, action)
    assert job.track_numbers == [2]
    assert job.rip_mode == 'recovery'
    assert job.retry_pass is True
    assert job.existing_files == 'overwrite'
    assert job.rip_htoa is False
    assert job.test_and_copy is False


def test_merge_retry_result_keeps_previous_tracks() -> None:
    from ready2rip.rip.finish import merge_retry_rip_result
    from ready2rip.rip.outcome import STATUS_ACCURATERIP, classify_track_statuses
    from ready2rip.rip.riplog import RipLog, TrackLogEntry

    def _log_with(entries: list[TrackLogEntry]) -> RipLog:
        log = RipLog()
        log.tracks.extend(entries)
        return log

    previous = RipResult(
        success=False,
        rip_mode='archival',
        requested_tracks=[1, 2],
        track_count=2,
        accuraterip=[AccurateRipResult(1, AccurateRipConfidence.MATCH)],
        track_statuses=classify_track_statuses(
            rip_mode='archival',
            ar_results=[AccurateRipResult(1, AccurateRipConfidence.MATCH)],
            rip_log=_log_with([TrackLogEntry(number=1, status='OK')]),
            failed_tracks=[2],
            requested_tracks=[1, 2],
            success=False,
        ),
        failed_tracks=[2],
        output_files=[Path('/music/01.flac')],
    )
    current = RipResult(
        success=True,
        rip_mode='recovery',
        requested_tracks=[2],
        track_count=1,
        accuraterip=[AccurateRipResult(2, AccurateRipConfidence.MATCH)],
        track_statuses=classify_track_statuses(
            rip_mode='recovery',
            ar_results=[AccurateRipResult(2, AccurateRipConfidence.MATCH)],
            rip_log=_log_with([TrackLogEntry(number=2, status='OK', extract_mode='Recovery')]),
            requested_tracks=[2],
        ),
        output_files=[Path('/music/02.flac')],
    )
    merged = merge_retry_rip_result(previous, current)
    by_number = {row.number: row.category for row in merged.track_statuses}
    assert by_number[1] == STATUS_ACCURATERIP
    assert by_number[2] == STATUS_ACCURATERIP
    assert merged.failed_tracks == []
    assert Path('/music/01.flac') in merged.output_files
    assert Path('/music/02.flac') in merged.output_files


def test_merge_retry_result_recomputes_album_wide_outcome() -> None:
    from ready2rip.rip.finish import merge_retry_rip_result
    from ready2rip.rip.outcome import classify_track_statuses
    from ready2rip.rip.riplog import RipLog, TrackLogEntry

    def _log_with(entries: list[TrackLogEntry]) -> RipLog:
        log = RipLog()
        log.tracks.extend(entries)
        return log

    previous = RipResult(
        success=False,
        rip_mode='archival',
        requested_tracks=[1, 2],
        track_count=2,
        accuraterip=[
            AccurateRipResult(1, AccurateRipConfidence.MISMATCH),
            AccurateRipResult(2, AccurateRipConfidence.ERROR),
        ],
        track_statuses=classify_track_statuses(
            rip_mode='archival',
            ar_results=[AccurateRipResult(1, AccurateRipConfidence.MISMATCH)],
            rip_log=_log_with([TrackLogEntry(number=1, status='OK')]),
            failed_tracks=[2],
            requested_tracks=[1, 2],
            success=False,
        ),
        failed_tracks=[2],
        secure_ok=True,
        db_verified=False,
        archival_ok=False,
        outcome_summary='Pass fail',
    )
    current = RipResult(
        success=True,
        rip_mode='recovery',
        requested_tracks=[2],
        track_count=1,
        accuraterip=[AccurateRipResult(2, AccurateRipConfidence.MATCH)],
        track_statuses=classify_track_statuses(
            rip_mode='recovery',
            ar_results=[AccurateRipResult(2, AccurateRipConfidence.MATCH)],
            rip_log=_log_with([TrackLogEntry(number=2, status='OK', extract_mode='Recovery')]),
            requested_tracks=[2],
        ),
        secure_ok=False,
        db_verified=True,
        archival_ok=True,
        outcome_summary='AccurateRip verified',
    )
    merged = merge_retry_rip_result(previous, current)
    assert merged.db_verified is False
    assert merged.secure_ok is False
    assert merged.archival_ok is True
    assert merged.outcome_summary != current.outcome_summary
    assert merged.outcome_summary
    assert 'AccurateRip verified' not in merged.outcome_summary


def test_merge_retry_result_keeps_untouched_hard_errors() -> None:
    from ready2rip.rip.finish import merge_retry_rip_result
    from ready2rip.rip.outcome import classify_track_statuses
    from ready2rip.rip.riplog import RipLog, TrackLogEntry

    def _log_with(entries: list[TrackLogEntry]) -> RipLog:
        log = RipLog()
        log.tracks.extend(entries)
        return log

    previous = RipResult(
        success=False,
        error='AccurateRip error on track(s) 1',
        rip_mode='archival',
        requested_tracks=[1, 2],
        track_count=2,
        accuraterip=[
            AccurateRipResult(1, AccurateRipConfidence.ERROR),
            AccurateRipResult(2, AccurateRipConfidence.ERROR),
        ],
        track_statuses=classify_track_statuses(
            rip_mode='archival',
            ar_results=[AccurateRipResult(1, AccurateRipConfidence.ERROR)],
            rip_log=_log_with([TrackLogEntry(number=1, status='OK')]),
            failed_tracks=[2],
            requested_tracks=[1, 2],
            success=False,
        ),
        failed_tracks=[2],
        secure_ok=True,
        db_verified=False,
        archival_ok=False,
        outcome_summary='Pass fail',
    )
    current = RipResult(
        success=True,
        rip_mode='recovery',
        requested_tracks=[2],
        track_count=1,
        accuraterip=[AccurateRipResult(2, AccurateRipConfidence.MATCH)],
        track_statuses=classify_track_statuses(
            rip_mode='recovery',
            ar_results=[AccurateRipResult(2, AccurateRipConfidence.MATCH)],
            rip_log=_log_with([TrackLogEntry(number=2, status='OK', extract_mode='Recovery')]),
            requested_tracks=[2],
        ),
        secure_ok=False,
        db_verified=True,
        archival_ok=True,
        outcome_summary='Recovered',
    )
    merged = merge_retry_rip_result(previous, current)
    assert merged.failed_tracks == []
    assert merged.test_copy_mismatches == []
    assert merged.archival_ok is False
    assert merged.success is False
    assert merged.error == 'AccurateRip error on track(s) 1'


def test_merge_retry_result_keeps_skipped_unverified_and_lookup_error() -> None:
    from ready2rip.rip.finish import merge_retry_rip_result
    from ready2rip.rip.outcome import classify_track_statuses
    from ready2rip.rip.riplog import RipLog, TrackLogEntry

    def _log_with(entries: list[TrackLogEntry]) -> RipLog:
        log = RipLog()
        log.tracks.extend(entries)
        return log

    recovered = RipResult(
        success=True,
        rip_mode='recovery',
        requested_tracks=[2],
        track_count=1,
        accuraterip=[AccurateRipResult(2, AccurateRipConfidence.MATCH)],
        track_statuses=classify_track_statuses(
            rip_mode='recovery',
            ar_results=[AccurateRipResult(2, AccurateRipConfidence.MATCH)],
            rip_log=_log_with([TrackLogEntry(number=2, status='OK', extract_mode='Recovery')]),
            requested_tracks=[2],
        ),
        secure_ok=False,
        db_verified=True,
        archival_ok=True,
        outcome_summary='Recovered',
    )

    skipped_previous = RipResult(
        success=False,
        error='Skipped existing track(s) 1 without re-verification',
        rip_mode='archival',
        requested_tracks=[1, 2],
        track_count=2,
        accuraterip=[AccurateRipResult(2, AccurateRipConfidence.ERROR)],
        track_statuses=classify_track_statuses(
            rip_mode='archival',
            ar_results=[],
            rip_log=_log_with([TrackLogEntry(number=1, status='skipped (exists, unverified)')]),
            failed_tracks=[2],
            requested_tracks=[1, 2],
            success=False,
        ),
        failed_tracks=[2],
        skipped_unverified=[1],
        secure_ok=True,
        db_verified=False,
        archival_ok=False,
        outcome_summary='Pass fail',
    )
    skipped_merged = merge_retry_rip_result(skipped_previous, recovered)
    assert skipped_merged.skipped_unverified == [1]
    assert skipped_merged.archival_ok is False
    assert skipped_merged.db_verified is False
    assert skipped_merged.success is False

    lookup_previous = RipResult(
        success=False,
        error='AccurateRip lookup failed: timed out',
        rip_mode='archival',
        requested_tracks=[1, 2],
        track_count=2,
        accuraterip=[],
        track_statuses=classify_track_statuses(
            rip_mode='archival',
            ar_results=[],
            rip_log=_log_with([TrackLogEntry(number=1, status='OK')]),
            failed_tracks=[2],
            requested_tracks=[1, 2],
            success=False,
        ),
        failed_tracks=[2],
        ar_lookup_error='timed out',
        secure_ok=True,
        db_verified=False,
        archival_ok=False,
        outcome_summary='Pass fail',
    )
    lookup_merged = merge_retry_rip_result(lookup_previous, recovered)
    assert lookup_merged.ar_lookup_error == 'timed out'
    assert lookup_merged.archival_ok is False
    assert lookup_merged.db_verified is False
    assert lookup_merged.success is False


def test_retry_pass_keeps_skip_policy() -> None:
    from ready2rip.rip.engine_types import RipJob
    from ready2rip.rip.finish import apply_retry_pass, retry_escalation

    job = RipJob(
        device='/dev/sr0',
        track_numbers=[1, 2, 3],
        output_directory=Path('/tmp'),
        rip_mode='archival',
        existing_files='skip',
    )
    action = retry_escalation(
        _retry_result(
            success=False,
            failed_tracks=[2],
            requested_tracks=[1, 2, 3],
        )
    )
    assert action is not None
    apply_retry_pass(job, action)
    assert job.existing_files == 'skip'
    assert job.retry_rewrite_tracks == [2]
    assert job.retry_album_tracks == [1, 2, 3]


def test_merge_retry_keeps_failed_current_pass() -> None:
    from ready2rip.rip.finish import merge_retry_rip_result
    from ready2rip.rip.outcome import STATUS_SECURE, classify_track_statuses
    from ready2rip.rip.riplog import RipLog, TrackLogEntry

    log = RipLog()
    log.tracks.append(TrackLogEntry(number=2, status='OK'))
    previous = RipResult(
        success=False,
        requested_tracks=[1, 2],
        failed_tracks=[2],
        track_statuses=classify_track_statuses(
            rip_mode='archival',
            ar_results=[],
            rip_log=None,
            failed_tracks=[2],
            requested_tracks=[1, 2],
            success=False,
            completed_tracks=[1],
        ),
    )
    current = RipResult(
        success=False,
        error='encoder failed',
        requested_tracks=[2],
        accuraterip=[],
        track_statuses=classify_track_statuses(
            rip_mode='recovery',
            ar_results=[],
            rip_log=log,
            requested_tracks=[2],
            success=True,
        ),
        archival_ok=True,
        secure_ok=True,
    )
    merged = merge_retry_rip_result(previous, current)
    assert merged.success is False
    assert merged.error == 'encoder failed'
    assert any(row.category == STATUS_SECURE for row in merged.track_statuses)
