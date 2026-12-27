# SPDX-License-Identifier: GPL-3.0-or-later
"""First-run gating and sample-offset dialog states."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from ready2rip.disc.enumerate import OpticalDrive
from ready2rip.drive_profiles import (
    SOURCE_DETECTED,
    SOURCE_MANUAL,
    STATE_CONFIRMED,
    STATE_LISTED,
    STATE_PROVISIONAL,
    STATE_UNKNOWN,
    dump_drive_profiles,
    empty_profile,
)
from ready2rip.drive_setup import (
    drive_setup_skipped_this_session,
    needs_drive_setup,
    reset_drive_setup_session_skip,
    skip_drive_setup_this_session,
)

DRIVE = OpticalDrive(
    device='/dev/sr0',
    name='sr0',
    vendor='ASUS',
    model='BW-16D1HT',
    rev='A1',
    serial='',
    key='ASUS:BW-16D1HT',
    label='ASUS BW-16D1HT',
)


class _Store:
    def __init__(self, **kwargs) -> None:
        profile = kwargs.pop('profile', None)
        profiles = {'version': 1, 'selected': DRIVE.key, 'profiles': {}}
        if profile is not None:
            profiles['profiles'][DRIVE.key] = profile
        self._snap = SimpleNamespace(
            device=kwargs.get('device', DRIVE.device),
            drive_profiles=dump_drive_profiles(profiles),
            drive_sample_offset=int(kwargs.get('drive_sample_offset', 0)),
            drive_offset_configured=bool(kwargs.get('drive_offset_configured', False)),
            drive_offset_device=kwargs.get('drive_offset_device', ''),
        )

    def get(self):
        return self._snap

    def update(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self._snap, key, value)
        return self._snap


def _profile(*, source: str, state: str, offset: int = 6) -> dict:
    profile = empty_profile(label=DRIVE.label, vendor=DRIVE.vendor, model=DRIVE.model)
    profile['source'] = source
    profile['state'] = state
    profile['sample_offset'] = offset
    return profile


@pytest.fixture(autouse=True)
def _reset_session_skip():
    reset_drive_setup_session_skip()
    yield
    reset_drive_setup_session_skip()


@pytest.fixture
def connected(monkeypatch):
    monkeypatch.setattr(
        'ready2rip.disc.enumerate.enumerate_optical_drives',
        lambda **_kwargs: [DRIVE],
    )
    monkeypatch.setattr(
        'ready2rip.drive_offsets.lookup_listed_offset',
        lambda *_args, **_kwargs: None,
    )


@pytest.mark.parametrize(
    ('source', 'state'),
    [
        (SOURCE_MANUAL, STATE_CONFIRMED),
        (SOURCE_DETECTED, STATE_CONFIRMED),
        (SOURCE_DETECTED, STATE_PROVISIONAL),
        ('drive-list', STATE_LISTED),
    ],
)
def test_needs_drive_setup_skips_known_profiles(connected, source, state) -> None:
    store = _Store(profile=_profile(source=source, state=state, offset=6))
    assert needs_drive_setup(store) is False
    assert store.get().drive_sample_offset == 6
    assert store.get().drive_offset_configured is True


def test_needs_drive_setup_applies_listed_drive_offsets(connected, monkeypatch) -> None:
    monkeypatch.setattr(
        'ready2rip.drive_offsets.lookup_listed_offset',
        lambda *_args, **_kwargs: 6,
    )
    store = _Store(profile=_profile(source='drive-list', state=STATE_UNKNOWN, offset=0))
    assert needs_drive_setup(store) is False
    assert store.get().drive_sample_offset == 6
    assert store.get().drive_offset_configured is True


def test_needs_drive_setup_true_only_when_unknown(connected) -> None:
    store = _Store(profile=_profile(source='drive-list', state=STATE_UNKNOWN, offset=0))
    assert needs_drive_setup(store) is True


def test_needs_drive_setup_false_without_a_drive(monkeypatch) -> None:
    monkeypatch.setattr(
        'ready2rip.disc.enumerate.enumerate_optical_drives',
        lambda **_kwargs: [],
    )
    store = _Store()
    assert needs_drive_setup(store) is False


def test_skip_for_now_is_session_only() -> None:
    assert drive_setup_skipped_this_session() is False
    skip_drive_setup_this_session()
    assert drive_setup_skipped_this_session() is True


def _dialog_labels(widget) -> list[str]:
    found: list[str] = []
    getter = getattr(widget, 'get_label', None)
    if callable(getter):
        text = getter()
        if text:
            found.append(str(text))
    title = getattr(widget, 'get_title', None)
    if callable(title):
        text = title()
        if text:
            found.append(str(text))
    subtitle = getattr(widget, 'get_subtitle', None)
    if callable(subtitle):
        text = subtitle()
        if text:
            found.append(str(text))
    child = getattr(widget, 'get_first_child', None)
    if callable(child):
        node = widget.get_first_child()
        while node is not None:
            found.extend(_dialog_labels(node))
            node = node.get_next_sibling()
    return found


@pytest.fixture
def gtk_dialog(monkeypatch):
    os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
    os.environ.setdefault('GTK_A11Y', 'none')
    gi = pytest.importorskip('gi')
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, Gtk

    from ready2rip.disc.drive_status import DriveTrayState
    from ready2rip.setup_dialog import DriveSetupDialog

    if not Gtk.init_check():
        pytest.skip('GTK display is unavailable')
    Adw.init()
    monkeypatch.setattr(
        'ready2rip.setup_dialog.enumerate_optical_drives',
        lambda **_kwargs: [DRIVE],
    )
    monkeypatch.setattr(
        'ready2rip.setup_dialog.query_drive_status',
        lambda _device: SimpleNamespace(state=DriveTrayState.NO_DISC),
    )
    store = _Store(
        profile=_profile(source='drive-list', state=STATE_UNKNOWN),
        drive_sample_offset=0,
    )
    dialog = DriveSetupDialog(store)
    yield dialog, DriveTrayState
    dialog.close()


def test_dialog_starts_on_intro_and_disables_detect_without_disc(gtk_dialog) -> None:
    dialog, DriveTrayState = gtk_dialog
    assert dialog.visible_page() == 'intro'
    dialog.apply_tray_status(DriveTrayState.NO_DISC)
    assert dialog._detect_btn.get_sensitive() is False
    assert dialog._intro_hint.get_visible() is True
    assert dialog._intro_hint.get_label() == (
        'Insert a popular store-bought audio CD to calibrate your drive.'
    )
    assert dialog._drive_row.get_subtitle() == 'No disc inserted'
    assert dialog._ready_icon.get_visible() is False

    dialog.apply_tray_status(DriveTrayState.TRAY_OPEN)
    assert dialog._detect_btn.get_sensitive() is False
    assert dialog._drive_row.get_subtitle() == 'Tray open'
    assert dialog._ready_icon.get_visible() is False

    dialog.apply_tray_status(DriveTrayState.DISC_OK)
    assert dialog._detect_btn.get_sensitive() is True
    assert dialog._intro_hint.get_visible() is True
    assert dialog._drive_row.get_subtitle() == 'Disc ready'
    assert dialog._ready_icon.get_visible() is True
    assert dialog._ready_icon.has_css_class('success')


def test_dialog_state_transitions(gtk_dialog) -> None:
    dialog, DriveTrayState = gtk_dialog
    dialog.apply_tray_status(DriveTrayState.DISC_OK)
    dialog._show_page('progress')
    assert dialog.visible_page() == 'progress'

    dialog.show_confirmed(6)
    assert dialog.visible_page() == 'confirmed'
    assert dialog._confirmed_title.get_label() == 'Drive Ready'
    assert dialog._confirmed_desc.get_label().startswith('Sample offset: +6')

    dialog.show_provisional(6)
    assert dialog.visible_page() == 'provisional'
    assert dialog._provisional_title.get_label() == 'Almost Done'
    assert 'Found +6 on this CD' in dialog._provisional_desc.get_label()
    dialog._on_check_second()
    assert dialog.visible_page() == 'intro'

    dialog._on_manual()
    assert dialog.visible_page() == 'manual'
    assert dialog._nav.get_visible_page() is dialog._manual_page
    dialog._on_back()
    assert dialog.visible_page() == 'intro'
    assert dialog._nav.get_visible_page() is dialog._root_page


def test_failed_save_shows_problem_instead_of_drive_ready(gtk_dialog, monkeypatch) -> None:
    from ready2rip.drive_setup import CalibrationResult

    dialog, DriveTrayState = gtk_dialog
    dialog.apply_tray_status(DriveTrayState.DISC_OK)
    dialog._show_result(
        DRIVE.device,
        CalibrationResult(success=True, offset=6, state='confirmed'),
        CalibrationResult(
            success=False,
            offset=0,
            message='The selected disc drive is no longer connected.',
        ),
    )
    assert dialog.visible_page() == 'result'
    assert dialog._result_title.get_label() == 'Could Not Detect Offset'
    assert 'no longer connected' in dialog._result_desc.get_label()

    monkeypatch.setattr(
        'ready2rip.setup_dialog.save_calibration',
        lambda *_args, **_kwargs: CalibrationResult(
            success=False,
            message='The selected disc drive is no longer connected.',
        ),
    )
    dialog._manual_offset.set_value(12)
    dialog._on_save_manual()
    assert dialog.visible_page() == 'result'
    assert dialog._result_title.get_label() == 'Could Not Save Offset'
    assert 'no longer connected' in dialog._result_desc.get_label()


def test_skip_header_button_is_intro_only_and_skips_setup(gtk_dialog) -> None:
    dialog, DriveTrayState = gtk_dialog
    assert dialog._skip_btn.get_visible() is True
    assert dialog._skip_btn.get_label() == 'Skip'
    assert dialog._header.get_show_end_title_buttons() is False
    assert dialog._header.get_show_title() is False

    dialog.apply_tray_status(DriveTrayState.DISC_OK)
    dialog._show_page('progress')
    assert dialog._skip_btn.get_visible() is False
    assert dialog._header.get_show_end_title_buttons() is True
    assert dialog._header.get_show_title() is False

    dialog._show_page('intro')
    assert dialog._skip_btn.get_visible() is True
    dialog._skip_btn.emit('clicked')
    assert drive_setup_skipped_this_session() is True


def test_progress_bar_updates_and_manual_enter_saves(gtk_dialog, monkeypatch) -> None:
    from ready2rip.drive_setup import CalibrationResult

    dialog, DriveTrayState = gtk_dialog
    dialog.apply_tray_status(DriveTrayState.DISC_OK)
    dialog._show_page('progress')
    assert dialog._progress.get_visible() is True
    assert dialog._update_progress('Checking offsets', 0.4) is False
    assert dialog._progress.get_fraction() == 0.4
    assert dialog.get_default_widget() is dialog._cancel_btn

    saved = {}

    def fake_save(_store, *, device, offset, source='manual', **_kwargs):
        saved['offset'] = offset
        saved['source'] = source
        return CalibrationResult(success=True, offset=offset, state='confirmed')

    monkeypatch.setattr('ready2rip.setup_dialog.save_calibration', fake_save)
    monkeypatch.setattr(
        'ready2rip.setup_dialog.DriveSetupDialog._listed_offset_for_drive',
        lambda self: None,
    )
    dialog._on_manual()
    assert dialog.visible_page() == 'manual'
    assert dialog.get_default_widget() is dialog._save_manual_btn
    dialog._manual_offset.set_value(18)
    dialog.get_default_widget().emit('clicked')
    assert saved == {'offset': 18, 'source': 'manual'}
    assert dialog.visible_page() == 'confirmed'
    assert dialog.get_default_widget() is dialog._done_btn

    dialog._show_page('intro')
    assert dialog.get_default_widget() is dialog._detect_btn


def test_failed_detection_offers_retry_another_cd_and_manual(gtk_dialog, monkeypatch) -> None:
    dialog, DriveTrayState = gtk_dialog
    dialog.apply_tray_status(DriveTrayState.DISC_OK)
    monkeypatch.setattr(
        'ready2rip.setup_dialog.DriveSetupDialog._listed_offset_for_drive',
        lambda self: 6,
    )
    dialog.show_problem('Could Not Detect Offset', 'This disc is not in the database.')
    assert dialog.visible_page() == 'result'
    assert dialog._result_desc.get_label().startswith('This disc is not in the database.')
    assert 'offset list as +6' in dialog._result_desc.get_label()
    assert dialog._retry_btn.get_label() == 'Try Again'
    assert dialog._listed_btn.get_visible() is True
    assert dialog._result_manual_btn.get_visible() is True
    labels = []
    node = dialog._result_manual_btn.get_parent()
    child = node.get_first_child() if node is not None else None
    while child is not None:
        getter = getattr(child, 'get_label', None)
        if callable(getter) and getter():
            labels.append(getter())
        child = child.get_next_sibling()
    assert 'Try Another CD' in labels
    assert 'Enter Offset Manually' in labels


def test_dialog_copy_never_shows_device_paths(gtk_dialog) -> None:
    dialog, DriveTrayState = gtk_dialog
    dialog.apply_tray_status(DriveTrayState.DISC_OK)
    pages = ['intro', 'progress', 'confirmed', 'provisional', 'result', 'manual']
    blob = []
    for page in pages:
        dialog._show_page(page)
        blob.extend(_dialog_labels(dialog.get_child() or dialog))
    text = '\n'.join(blob)
    assert '/dev/sr0' not in text
    assert '/dev/sr' not in text
    assert 'ASUS BW-16D1HT' in text
