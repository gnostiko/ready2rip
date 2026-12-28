# SPDX-License-Identifier: GPL-3.0-or-later
"""Pending failed-track retry must stay bound to the disc that produced it."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
os.environ.setdefault('GTK_A11Y', 'none')

gi = pytest.importorskip('gi')
gi.require_version('Gtk', '4.0')

from ready2rip.rip.engine_types import RipResult
from ready2rip.rip.finish import RetryEscalation
from ready2rip.ui.window_drive import DriveMonitor
from ready2rip.ui.window_rip import RipActions


def _host(*, disc_id: str) -> SimpleNamespace:
    host = SimpleNamespace(
        _disc=SimpleNamespace(tracks=[object()]),
        _ids=None,
        _pending_retry=RetryEscalation(
            label='Retry Failed Tracks in Recovery',
            rip_mode='recovery',
            track_numbers=[2],
            disc_id=disc_id,
        ),
        _retry_previous=RipResult(success=False),
        _disc_identity_key=lambda _info, _ids: disc_id,
    )
    host._current_retry_disc_id = lambda: RipActions._current_retry_disc_id(host)
    host._clear_retry_state = lambda: RipActions._clear_retry_state(host)
    host._pending_retry_for_current_disc = lambda: RipActions._pending_retry_for_current_disc(host)
    return host


def test_pending_retry_clears_when_disc_id_does_not_match() -> None:
    host = _host(disc_id='disc-a')
    host._disc_identity_key = lambda _info, _ids: 'disc-b'
    assert RipActions._pending_retry_for_current_disc(host) is None
    assert host._pending_retry is None
    assert host._retry_previous is None


def test_pending_retry_kept_for_the_same_disc() -> None:
    host = _host(disc_id='disc-a')
    retry = RipActions._pending_retry_for_current_disc(host)
    assert retry is not None
    assert retry.track_numbers == [2]
    assert host._retry_previous is not None


def test_eject_clears_pending_retry() -> None:
    host = _host(disc_id='disc-a')
    host._album = object()
    host._disc_release_candidates = None
    host._accuraterip_results = []
    host._accuraterip_offset = None
    host._verify_display = {}
    host._cancel_metadata_lookup = lambda: None
    host._clear_artwork = lambda: None
    host.stack = SimpleNamespace(set_visible_child_name=lambda _name: None)
    host._set_rip_sensitive = lambda _value: None
    host._set_lookup_controls_sensitive = lambda _value: None
    host._set_status_page_icon = lambda _icon: None
    host.status_page = SimpleNamespace(
        set_title=lambda _title: None,
        set_description=lambda _text: None,
    )
    host._multidisc_insert_hint = lambda: ''
    host._rebuild_track_list = lambda _info: None
    host._fill_album_edit_fields = lambda _album: None
    host._update_album_header = lambda *_args: None

    host._track_rip_statuses = {1: object()}
    DriveMonitor._clear_disc_ui_for_empty(
        host,
        title='Tray Open',
        description='Disc ejected.',
    )
    assert host._pending_retry is None
    assert host._retry_previous is None
    assert host._disc is None
    assert host._track_rip_statuses == {}


def test_refresh_with_a_different_disc_clears_pending_retry() -> None:
    from ready2rip.disc.drive_status import DriveStatus, DriveTrayState
    from ready2rip.disc.probe import DiscInfo, TrackInfo

    host = _host(disc_id='disc-a')
    host._disc = SimpleNamespace(tracks=[object()], device='disc-a')
    host.store = SimpleNamespace(
        get=lambda: SimpleNamespace(
            drive_sample_offset=0,
            auto_lookup_metadata=False,
            auto_rip=False,
        )
    )
    host._cancel_metadata_lookup = lambda: None
    host._clear_artwork = lambda: None
    host._accuraterip_results = []
    host._accuraterip_offset = None
    host._verify_display = {}
    host.stack = SimpleNamespace(set_visible_child_name=lambda _name: None)
    host._defer_clear_window_focus = lambda: None
    host._ripping = False
    host._looking_up = False
    host._set_rip_sensitive = lambda _value: None
    host._set_lookup_controls_sensitive = lambda _value: None
    host._meta_cache = SimpleNamespace(
        load=lambda *_a, **_k: SimpleNamespace(
            album=None, artwork=None, accuraterip=None, accuraterip_offset=None
        ),
        has_useful_metadata=lambda _album: False,
    )
    host._blank_album_for_disc = lambda _info: SimpleNamespace(
        musicbrainz_release_id='',
        source='',
    )
    host._fill_album_edit_fields = lambda _album: None
    host._rebuild_track_list = lambda _info: None
    host._update_album_header = lambda *_args: None
    host._on_art_album_geometry = lambda: None
    host._apply_verify_results_to_rows = lambda **_k: None
    host._toast = lambda *_a, **_k: None
    host._start_disc_meta_enrich = lambda **_k: None
    host._start_multidisc_continue = lambda: False
    host._disc_identity_key = lambda info, _ids: getattr(info, 'device', '')

    info = DiscInfo(
        device='disc-b',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=100)],
    )
    DriveMonitor._apply_probe_result(
        host,
        '/dev/sr0',
        DriveStatus(device='/dev/sr0', state=DriveTrayState.DISC_OK),
        info,
        SimpleNamespace(musicbrainz_discid='', freedb_id=''),
    )
    assert host._pending_retry is None
    assert host._retry_previous is None


def test_retry_siblings_ignore_zero_padded_track_numbers(tmp_path) -> None:
    from pathlib import Path

    from ready2rip.disc.probe import DiscInfo, TrackInfo
    from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
    from ready2rip.rip.engine import RipEngine, RipJob
    from ready2rip.rip.run_context import RipRunContext

    album_dir = tmp_path / 'Pad Album'
    album_dir.mkdir()
    track = album_dir / '001 - One.wav'
    track.write_bytes(b'RIFF' + b'\0' * 64)
    job = RipJob(
        device='/dev/sr0',
        track_numbers=[2],
        output_directory=tmp_path,
        encode_format='wav',
        album=AlbumMetadata(
            title='Pad Album',
            artist='Pad',
            tracks=[TrackMetadata(number=1, title='One', artist='Pad')],
        ),
        filename_template='{track:03d} - {title}',
        album_folder_template='{album}',
        retry_pass=True,
        rip_htoa=False,
        disc_info=DiscInfo(
            device='/dev/sr0',
            tracks=[TrackInfo(number=1, start_sector=0, length_sectors=75)],
        ),
    )
    ctx = RipRunContext(job=job, album_dir=album_dir, outputs=[])
    RipEngine()._stage_retry_siblings(ctx)
    assert ctx.htoa_ripped is False
    assert ctx.htoa_path is None
    assert Path(track) not in ctx.htoa_paths


def test_retry_siblings_prefer_keep_both_and_skip_unselected(tmp_path) -> None:
    from pathlib import Path

    from ready2rip.disc.probe import DiscInfo, TrackInfo
    from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
    from ready2rip.rip.engine import RipEngine, RipJob
    from ready2rip.rip.run_context import RipRunContext

    album_dir = tmp_path / 'Keep Album'
    album_dir.mkdir()
    old = album_dir / '01 - One.wav'
    kept = album_dir / '01 - One (2).wav'
    other = album_dir / '03 - Three.wav'
    old.write_bytes(b'OLD')
    kept.write_bytes(b'NEW')
    other.write_bytes(b'OTHER')
    os.utime(old, (1, 1))
    os.utime(kept, (2, 2))
    job = RipJob(
        device='/dev/sr0',
        track_numbers=[2],
        output_directory=tmp_path,
        encode_format='wav',
        album=AlbumMetadata(
            title='Keep Album',
            artist='Keep',
            tracks=[
                TrackMetadata(number=1, title='One', artist='Keep'),
                TrackMetadata(number=2, title='Two', artist='Keep'),
                TrackMetadata(number=3, title='Three', artist='Keep'),
            ],
        ),
        filename_template='{track:02d} - {title}',
        album_folder_template='{album}',
        retry_pass=True,
        retry_album_tracks=[1, 2],
        retry_previous_outputs=[kept],
        rip_htoa=False,
        disc_info=DiscInfo(
            device='/dev/sr0',
            tracks=[
                TrackInfo(number=1, start_sector=0, length_sectors=75),
                TrackInfo(number=2, start_sector=75, length_sectors=75),
                TrackInfo(number=3, start_sector=150, length_sectors=75),
            ],
        ),
    )
    ctx = RipRunContext(job=job, album_dir=album_dir, outputs=[])
    RipEngine()._stage_retry_siblings(ctx)
    assert (1, kept) in ctx.track_output_pairs
    assert Path(other) not in ctx.outputs
    assert Path(old) not in ctx.outputs


def test_retry_offer_is_bound_to_the_disc_that_finished() -> None:
    host = _host(disc_id='disc-a')
    host._clear_retry_state()
    host.store = SimpleNamespace(get=lambda: SimpleNamespace(show_post_rip_summary=False))
    offered = {}
    started: list[bool] = []
    toasts: list[str] = []
    host._present_retry_failed_tracks = lambda _esc, on_retry: offered.update(retry=on_retry)
    host._start_rip = lambda: started.append(True)
    host._toast = toasts.append
    result = RipResult(
        success=False, rip_mode='archival', requested_tracks=[1, 2], failed_tracks=[2]
    )
    RipActions._maybe_show_rip_summary(host, result, elapsed_s=1.0)

    host._disc_identity_key = lambda _info, _ids: 'disc-b'
    offered['retry']()
    assert started == []
    assert host._pending_retry is None
    assert toasts

    host._disc_identity_key = lambda _info, _ids: 'disc-a'
    offered['retry']()
    assert started == [True]
    assert host._pending_retry.disc_id == 'disc-a'
