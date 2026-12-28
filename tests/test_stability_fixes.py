# SPDX-License-Identifier: GPL-3.0-or-later
"""Stability and lifecycle regression tests."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.metadata.cache import MetadataCache
from ready2rip.metadata.lyrics import write_lyrics_sidecar
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.paths import (
    atomic_write_text,
    build_output_paths,
    sanitize_component,
)
from ready2rip.rip.cue import write_cue_sheet
from ready2rip.rip.engine import RipEngine
from ready2rip.rip.engine_types import RipJob
from ready2rip.rip.paranoia_run import run_paranoia_streaming
from ready2rip.rip.riplog import RipLog

_SRC = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip'
_SLEEPER = [sys.executable, '-c', 'import time; time.sleep(30)']


def test_sanitize_component_truncates_utf8_bytes_and_trailing_dots() -> None:
    title = '日' * 80
    cleaned = sanitize_component(title)
    assert len(cleaned.encode('utf-8')) <= 180
    assert cleaned == '日' * 60
    assert sanitize_component('Album. ') == 'Album'
    assert sanitize_component('   ...   ') == 'Unknown'
    emoji = '🎵' * 50
    clipped = sanitize_component(emoji)
    assert len(clipped.encode('utf-8')) <= 180
    clipped.encode('utf-8').decode('utf-8')


def test_build_output_paths_disambiguates_duplicate_titles(tmp_path: Path) -> None:
    album = AlbumMetadata(
        title='Dupes',
        artist='Band',
        tracks=[
            TrackMetadata(number=1, title='Intro', artist='Band'),
            TrackMetadata(number=2, title='Intro', artist='Band'),
        ],
    )
    claimed: set[Path] = set()
    _dir, first = build_output_paths(
        base_dir=tmp_path,
        album_folder_template='{album}',
        filename_template='{title}',
        album=album,
        track_number=1,
        extension='.flac',
        claimed=claimed,
    )
    _dir, second = build_output_paths(
        base_dir=tmp_path,
        album_folder_template='{album}',
        filename_template='{title}',
        album=album,
        track_number=2,
        extension='.flac',
        claimed=claimed,
    )
    assert first.name == 'Intro.flac'
    assert second.name == 'Intro (2).flac'


def test_planned_audio_paths_disambiguate_duplicate_titles(tmp_path: Path) -> None:
    album = AlbumMetadata(
        title='Dupes',
        artist='Band',
        tracks=[
            TrackMetadata(number=1, title='Intro', artist='Band'),
            TrackMetadata(number=2, title='Intro', artist='Band'),
        ],
    )
    job = RipJob(
        device='/dev/sr0',
        track_numbers=[1, 2],
        output_directory=tmp_path,
        album=album,
        filename_template='{title}',
        album_folder_template='{album}',
    )
    engine = RipEngine()
    paths = engine.planned_audio_paths(job)
    assert [path.name for path in paths] == ['Intro.flac', 'Intro (2).flac']
    # A second lookup for the same track keeps the claimed name.
    again = engine._destinations_for_track(job, 1)
    assert again[0].out_path.name == 'Intro.flac'


def test_atomic_write_text_replaces_existing_file(tmp_path: Path) -> None:
    path = tmp_path / 'note.txt'
    path.write_text('old', encoding='utf-8')
    atomic_write_text(path, 'new\n')
    assert path.read_text(encoding='utf-8') == 'new\n'
    leftovers = [p for p in tmp_path.iterdir() if p.name.startswith('.')]
    assert leftovers == []


def test_cache_cue_lyrics_and_log_use_atomic_writes(tmp_path: Path, monkeypatch) -> None:
    seen: list[Path] = []
    real = atomic_write_text

    def wrapped(path, text, **kwargs):
        seen.append(Path(path))
        return real(path, text, **kwargs)

    monkeypatch.setattr('ready2rip.metadata.cache.atomic_write_text', wrapped)
    monkeypatch.setattr('ready2rip.rip.cue.atomic_write_text', wrapped)
    monkeypatch.setattr('ready2rip.metadata.lyrics.atomic_write_text', wrapped)
    monkeypatch.setattr('ready2rip.rip.riplog.atomic_write_text', wrapped)

    disc = DiscInfo(
        device='/dev/sr0',
        freedb_id='abcd1234',
        tracks=[TrackInfo(number=1, length_sectors=1000, start_sector=0)],
    )
    album = AlbumMetadata(
        title='Album',
        artist='Artist',
        tracks=[TrackMetadata(number=1, title='Song', artist='Artist', lyrics='Hello')],
    )
    cache = MetadataCache(root=tmp_path / 'cache')
    cache.save(disc, album)
    assert any(path.suffix == '.json' for path in seen)

    cue = tmp_path / 'album.cue'
    write_cue_sheet(
        cue,
        image_filename='album.flac',
        file_type='FLAC',
        disc=disc,
        album=album,
        file_start_sector=0,
    )
    assert cue in seen
    assert 'FILE' in cue.read_text(encoding='utf-8')

    audio = tmp_path / '01 - Song.flac'
    audio.write_bytes(b'')
    sidecar = write_lyrics_sidecar(audio, album.tracks[0])
    assert sidecar is not None and sidecar in seen

    log_path = RipLog().write(tmp_path, filename='rip.log')
    assert log_path in seen
    assert log_path.read_text(encoding='utf-8')


def test_cancel_during_popen_stops_capture_process(monkeypatch) -> None:
    engine = RipEngine()
    started: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    def popen(*args, **kwargs):
        proc = real_popen(*args, **kwargs)
        started.append(proc)
        engine.cancel()
        return proc

    monkeypatch.setattr('ready2rip.rip.engine_paranoia.subprocess.Popen', popen)
    with pytest.raises(RuntimeError, match='Rip cancelled'):
        engine._run_capture_text(_SLEEPER, what='sleeper', timeout=5)
    assert started
    assert started[0].poll() is not None


def test_paranoia_stops_when_cancel_lands_during_register() -> None:
    cancelled = {'value': False}
    seen: list[subprocess.Popen] = []

    def register(proc: subprocess.Popen) -> None:
        seen.append(proc)
        cancelled['value'] = True

    started = time.monotonic()
    run_paranoia_streaming(
        _SLEEPER,
        what='sleeper',
        is_cancelled=lambda: cancelled['value'],
        register_proc=register,
    )
    assert seen
    assert seen[0].poll() is not None
    assert time.monotonic() - started < 10


def test_cover_thumb_loader_restarts_after_queue_drains(monkeypatch) -> None:
    gi = pytest.importorskip('gi')
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk

    from ready2rip.ui import release_thumbs
    from ready2rip.ui.release_thumbs import CoverThumbLoader

    monkeypatch.setattr(
        release_thumbs,
        '_THUMB_CACHE',
        {},
    )

    def fake_download(self, url, source=''):
        return None

    monkeypatch.setattr(
        'ready2rip.artwork.fetch.ArtworkFetcher._download_image',
        fake_download,
    )
    loader = CoverThumbLoader()
    frame = Gtk.Box()
    loader.queue('release-one', frame)
    thread = loader._thread
    assert thread is not None
    thread.join(timeout=2.0)
    assert loader._thread is None

    loader.queue('release-two', frame)
    thread = loader._thread
    assert thread is not None
    thread.join(timeout=2.0)
    assert loader._thread is None
    loader.close()


def test_deferred_drive_setup_skips_when_active_window_is_none() -> None:
    pytest.importorskip('gi')
    from ready2rip.application import Application

    app = Application()
    assert app.props.active_window is None
    assert app._deferred_drive_setup(None) is False


def test_close_during_active_rip_unlocks_tray_and_marks_closed(monkeypatch) -> None:
    pytest.importorskip('gi')
    from gi.repository import GLib

    from ready2rip.window import Ready2RipWindow

    unlocked: list[tuple[str, bool]] = []
    cancelled = {'n': 0}
    joined = {'n': 0}
    removed: list[int] = []

    class _Engine:
        def cancel(self) -> None:
            cancelled['n'] += 1

    win = Ready2RipWindow.__new__(Ready2RipWindow)
    win._ripping = True
    win._close_after_rip_confirm = True
    win._closed = False
    win._rip_engine = _Engine()
    win._device = '/dev/sr0'
    win._rip_thread = None
    win._cover_context_menu = None
    win._banner_tick_id = None
    for attr, source_id in (
        ('_poll_id', 3),
        ('_auto_rip_id', None),
        ('_auto_eject_id', None),
        ('_cache_save_id', None),
        ('_progress_hide_id', None),
        ('_bottom_bar_hide_id', None),
        ('_banner_release_id', None),
        ('_banner_reset_id', None),
        ('_cover_settle_id', None),
        ('_cover_fit_id', None),
        ('_progress_idle_id', None),
    ):
        setattr(win, attr, source_id)
    win._save_window_state = lambda: None
    win._cancel_window_sources = lambda: Ready2RipWindow._cancel_window_sources(win)
    win._unlock_tray_after_rip = lambda: Ready2RipWindow._unlock_tray_after_rip(win)
    win._join_rip_thread = lambda timeout=2.0: joined.__setitem__('n', joined['n'] + 1)

    monkeypatch.setattr(
        'ready2rip.disc.drive_status.set_tray_lock',
        lambda device, locked: unlocked.append((device, locked)) or True,
    )
    monkeypatch.setattr('ready2rip.drive_setup.cancel_active_calibration', lambda **_k: None)
    original = GLib.source_remove
    GLib.source_remove = lambda source_id: removed.append(source_id) or True
    try:
        assert Ready2RipWindow._on_close_request(win) is False
    finally:
        GLib.source_remove = original

    assert win._closed is True
    assert cancelled['n'] == 1
    assert unlocked == [('/dev/sr0', False)]
    assert joined['n'] == 1
    assert removed == [3]
    assert win._poll_id is None


def test_deferred_drive_setup_clears_flag_when_window_closed(monkeypatch) -> None:
    pytest.importorskip('gi')
    from ready2rip.application import Application

    class Win:
        _closed = True

        def __init__(self) -> None:
            self.open = True
            self.presented = False

        def set_drive_setup_open(self, is_open: bool) -> None:
            self.open = bool(is_open)

        def present_drive_setup(self) -> None:
            self.presented = True

    monkeypatch.setattr('ready2rip.window.Ready2RipWindow', Win)
    app = Application()
    win = Win()
    assert app._deferred_drive_setup(win) is False
    assert win.presented is False
    assert win.open is False


def test_close_request_cancels_timers_without_dialog() -> None:
    pytest.importorskip('gi')
    from gi.repository import GLib

    from ready2rip.window import Ready2RipWindow

    removed: list[int] = []

    def source_remove(source_id: int) -> bool:
        removed.append(source_id)
        return True

    win = Ready2RipWindow.__new__(Ready2RipWindow)
    ids = {
        '_poll_id': 11,
        '_auto_rip_id': 12,
        '_auto_eject_id': 13,
        '_cache_save_id': 14,
        '_progress_hide_id': 15,
        '_bottom_bar_hide_id': 16,
        '_banner_release_id': 17,
        '_banner_reset_id': 18,
        '_cover_settle_id': 19,
        '_cover_fit_id': 20,
    }
    for attr, source_id in ids.items():
        setattr(win, attr, source_id)
    win._progress_idle_id = None
    original = GLib.source_remove
    GLib.source_remove = source_remove  # type: ignore[method-assign]
    try:
        Ready2RipWindow._cancel_window_sources(win)
    finally:
        GLib.source_remove = original  # type: ignore[method-assign]
    assert sorted(removed) == sorted(ids.values())
    assert all(getattr(win, attr) is None for attr in ids)


def test_prerip_artwork_fetch_runs_off_the_main_thread() -> None:
    rip = (_SRC / 'ui' / 'window_rip.py').read_text(encoding='utf-8')
    start = rip.split('def _start_rip_after_offset_check', 1)[1].split(
        'def _continue_rip_after_artwork', 1
    )[0]
    assert 'Fetching artwork' in start
    assert 'run_in_background' in start
    assert 'fetch_best' in start
    work = start.split('def work', 1)[1].split('def on_done', 1)[0]
    assert 'fetch_best' in work
    before_work = start.split('def work', 1)[0]
    assert 'fetch_best' not in before_work


def test_sweep_skips_fresh_scratch_when_age_limited(tmp_path: Path, monkeypatch) -> None:
    out = tmp_path / 'Music'
    scratch = out / '.ready2rip-tmp'
    fresh = scratch / 'ready2rip-fresh'
    fresh.mkdir(parents=True)
    stale = scratch / 'ready2rip-stale'
    stale.mkdir()
    old = time.time() - 3600
    os.utime(stale, (old, old))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr('ready2rip.rip.tmpdir.tempfile.gettempdir', lambda: str(tmp_path / 'tmp'))
    (tmp_path / 'tmp').mkdir()

    from ready2rip.rip.tmpdir import sweep_orphaned_scratch

    assert sweep_orphaned_scratch(out, max_age_s=60) == 1
    assert fresh.is_dir()
    assert not stale.exists()


def test_join_rip_thread_waits_briefly() -> None:
    pytest.importorskip('gi')
    from ready2rip.window import Ready2RipWindow

    started = threading.Event()
    release = threading.Event()

    def worker() -> None:
        started.set()
        release.wait(timeout=2.0)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    assert started.wait(timeout=1.0)
    win = Ready2RipWindow.__new__(Ready2RipWindow)
    win._rip_thread = thread
    timer = threading.Timer(0.05, release.set)
    timer.start()
    Ready2RipWindow._join_rip_thread(win, timeout=1.0)
    timer.join(timeout=1.0)
    assert not thread.is_alive()
