# SPDX-License-Identifier: GPL-3.0-or-later
"""drive-profiles migration, priority, and detection decisions."""

from __future__ import annotations

from ready2rip.disc.enumerate import OpticalDrive, assign_drive_keys, serial_key
from ready2rip.drive_profiles import (
    SOURCE_DETECTED,
    SOURCE_DRIVE_LIST,
    SOURCE_MANUAL,
    STATE_CONFIRMED,
    STATE_LISTED,
    STATE_PROVISIONAL,
    STATE_UNKNOWN,
    apply_detection_decision,
    apply_listed_offset,
    calibration_subtitle,
    decide_detection,
    dump_drive_profiles,
    empty_profile,
    ensure_profile_for_drive,
    migrate_legacy_profiles,
    offset_is_ready,
    parse_drive_profiles,
    resolved_offset,
)


def _drive() -> OpticalDrive:
    return OpticalDrive(
        device='/dev/sr0',
        name='sr0',
        vendor='ASUS',
        model='BW-16D1HT',
        rev='A1',
        serial='',
        key='ASUS:BW-16D1HT',
        label='ASUS BW-16D1HT',
    )


def test_migrate_legacy_offset_into_matching_profile() -> None:
    data = migrate_legacy_profiles(
        raw_profiles='{}',
        device='/dev/sr0',
        drive_sample_offset=6,
        drive_offset_configured=True,
        drive_offset_device='/dev/sr0',
        drive_overread_lead_in=True,
        drive_overread_lead_out=False,
        drive_overread_probed=True,
        drive_overread_device='/dev/sr0',
        drives=[_drive()],
    )
    assert data['version'] == 1
    profile = data['profiles']['ASUS:BW-16D1HT']
    assert profile['sample_offset'] == 6
    assert profile['state'] == STATE_CONFIRMED
    assert profile['overread_lead_in'] is True
    assert profile['overread_probed'] is True
    dumped = dump_drive_profiles(data)
    again = parse_drive_profiles(dumped)
    assert again['profiles']['ASUS:BW-16D1HT']['sample_offset'] == 6


def test_offset_resolution_priority() -> None:
    manual = empty_profile(vendor='ASUS', model='BW-16D1HT')
    manual.update(sample_offset=12, source=SOURCE_MANUAL, state=STATE_CONFIRMED)
    assert resolved_offset(manual)[0] == 12

    detected = empty_profile(vendor='ASUS', model='BW-16D1HT')
    detected.update(sample_offset=6, source=SOURCE_DETECTED, state=STATE_PROVISIONAL)
    apply_listed_offset(detected, 48)
    assert resolved_offset(detected) == (6, SOURCE_DETECTED, STATE_PROVISIONAL)

    listed = empty_profile(vendor='ASUS', model='BW-16D1HT')
    apply_listed_offset(listed, 48)
    assert resolved_offset(listed)[0] == 48
    assert resolved_offset(listed)[2] == STATE_LISTED
    assert offset_is_ready(listed)

    unknown = empty_profile(vendor='ASUS', model='BW-16D1HT')
    assert resolved_offset(unknown) == (0, SOURCE_DRIVE_LIST, STATE_UNKNOWN)
    assert not offset_is_ready(unknown)


def test_listed_offset_never_overwrites_manual() -> None:
    profile = empty_profile()
    profile.update(sample_offset=30, source=SOURCE_MANUAL, state=STATE_CONFIRMED)
    apply_listed_offset(profile, 6)
    assert profile['sample_offset'] == 30
    assert profile['source'] == SOURCE_MANUAL


def test_single_match_confirmed_when_listed_agrees() -> None:
    profile = empty_profile()
    decision = decide_detection(profile, disc_id='disc-a', matches=[6], listed_offset=6)
    assert decision.action == 'save'
    assert decision.state == STATE_CONFIRMED
    apply_detection_decision(profile, decision, disc_id='disc-a')
    assert profile['sample_offset'] == 6
    assert profile['state'] == STATE_CONFIRMED


def test_single_match_provisional_then_second_disc_confirms() -> None:
    profile = empty_profile()
    first = decide_detection(profile, disc_id='disc-a', matches=[102], listed_offset=None)
    assert first.state == STATE_PROVISIONAL
    apply_detection_decision(profile, first, disc_id='disc-a')
    assert calibration_subtitle(profile) == 'Check with another CD'

    second = decide_detection(profile, disc_id='disc-b', matches=[102], listed_offset=None)
    assert second.action == 'confirm'
    apply_detection_decision(profile, second, disc_id='disc-b')
    assert profile['state'] == STATE_CONFIRMED
    assert calibration_subtitle(profile) == '+102'


def test_contradiction_against_provisional_does_not_overwrite() -> None:
    profile = empty_profile()
    first = decide_detection(profile, disc_id='disc-a', matches=[6], listed_offset=None)
    apply_detection_decision(profile, first, disc_id='disc-a')
    clash = decide_detection(profile, disc_id='disc-b', matches=[48], listed_offset=None)
    assert clash.action == 'contradict'
    apply_detection_decision(profile, clash, disc_id='disc-b')
    assert profile['sample_offset'] == 6
    assert profile['state'] == STATE_PROVISIONAL


def test_disjoint_candidates_recover_on_the_next_disc() -> None:
    profile = empty_profile()
    first = decide_detection(profile, disc_id='disc-a', matches=[6, 48], listed_offset=None)
    assert first.action == 'candidates'
    apply_detection_decision(profile, first, disc_id='disc-a')
    assert profile['candidate_offsets'] == [6, 48]

    second = decide_detection(profile, disc_id='disc-b', matches=[102], listed_offset=None)
    assert second.action == 'save'
    assert second.offset == 102
    apply_detection_decision(profile, second, disc_id='disc-b')
    assert profile['sample_offset'] == 102
    assert profile['candidate_offsets'] == []

    third = decide_detection(profile, disc_id='disc-c', matches=[102], listed_offset=None)
    assert third.action == 'confirm'


def test_multiple_candidates_intersect_on_next_disc() -> None:
    profile = empty_profile()
    first = decide_detection(profile, disc_id='disc-a', matches=[6, 48, 102], listed_offset=None)
    assert first.action == 'candidates'
    apply_detection_decision(profile, first, disc_id='disc-a')
    assert profile['candidate_offsets'] == [6, 48, 102]

    second = decide_detection(profile, disc_id='disc-b', matches=[48, 667], listed_offset=48)
    assert second.action == 'save'
    assert second.offset == 48
    assert second.state == STATE_CONFIRMED


def test_manual_offset_is_not_overwritten_by_detection() -> None:
    profile = empty_profile()
    profile.update(sample_offset=30, source=SOURCE_MANUAL, state=STATE_CONFIRMED)
    decision = decide_detection(profile, disc_id='disc-a', matches=[6], listed_offset=6)
    assert decision.action == 'noop'
    apply_detection_decision(profile, decision, disc_id='disc-a')
    assert profile['sample_offset'] == 30
    assert profile['source'] == SOURCE_MANUAL


def test_calibration_subtitle_unknown() -> None:
    assert calibration_subtitle(empty_profile()) == 'Not detected yet'


def test_confirmed_profile_keeps_match_and_contradicts_mismatch() -> None:
    profile = empty_profile()
    profile.update(sample_offset=6, source=SOURCE_DETECTED, state=STATE_CONFIRMED)

    same = decide_detection(profile, disc_id='disc-b', matches=[6], listed_offset=None)
    assert same.action == 'confirm'
    assert same.state == STATE_CONFIRMED
    apply_detection_decision(profile, same, disc_id='disc-b')
    assert profile['state'] == STATE_CONFIRMED
    assert profile['sample_offset'] == 6

    clash = decide_detection(profile, disc_id='disc-c', matches=[48], listed_offset=48)
    assert clash.action == 'contradict'
    assert clash.offset == 48
    apply_detection_decision(profile, clash, disc_id='disc-c')
    assert profile['state'] == STATE_CONFIRMED
    assert profile['sample_offset'] == 6


def test_ambiguous_candidates_keep_listed_offset() -> None:
    profile = empty_profile(vendor='ASUS', model='BW-16D1HT')
    apply_listed_offset(profile, 6)
    decision = decide_detection(
        profile,
        disc_id='disc-a',
        matches=[6, 48],
        listed_offset=6,
    )
    assert decision.action == 'candidates'
    apply_detection_decision(profile, decision, disc_id='disc-a')
    assert profile['state'] == STATE_LISTED
    assert profile['sample_offset'] == 6
    assert profile['source'] == SOURCE_DRIVE_LIST
    assert profile['candidate_offsets'] == [6, 48]
    assert resolved_offset(profile) == (6, SOURCE_DRIVE_LIST, STATE_LISTED)
    assert offset_is_ready(profile)


def test_serial_calibration_survives_unplugging_identical_drive() -> None:
    first = OpticalDrive(
        device='/dev/sr0',
        name='sr0',
        vendor='HL-DT-ST',
        model='DVDRAM GUE1N',
        serial='AAA111',
    )
    second = OpticalDrive(
        device='/dev/sr1',
        name='sr1',
        vendor='HL-DT-ST',
        model='DVDRAM GUE1N',
        serial='BBB222',
    )
    assign_drive_keys([first, second])
    data = {'version': 1, 'selected': '', 'profiles': {}}
    profile = ensure_profile_for_drive(data, first)
    profile['sample_offset'] = 12
    profile['source'] = SOURCE_DETECTED
    profile['state'] = STATE_CONFIRMED
    data['profiles'][first.key] = profile
    assert first.key == serial_key('HL-DT-ST', 'DVDRAM GUE1N', 'AAA111')

    remaining = OpticalDrive(
        device='/dev/sr0',
        name='sr0',
        vendor='HL-DT-ST',
        model='DVDRAM GUE1N',
        serial='AAA111',
    )
    assign_drive_keys([remaining])
    assert remaining.key == 'HL-DT-ST:DVDRAM GUE1N'
    found = ensure_profile_for_drive(data, remaining)
    assert found['sample_offset'] == 12
    assert found['state'] == STATE_CONFIRMED
    assert resolved_offset(found)[0] == 12


def test_missing_drive_does_not_create_ghost_profile(monkeypatch) -> None:
    from ready2rip.drive_profiles import _probe_orphan_drive, profiles_need_migration

    assert _probe_orphan_drive('/dev/sr99') is None

    class _Empty:
        vendor = ''
        model = ''
        serial = ''
        revision = ''

    monkeypatch.setattr('ready2rip.drive_profiles.Path.exists', lambda _self: True)
    monkeypatch.setattr(
        'ready2rip.disc.drive_info.probe_drive',
        lambda *_args, **_kwargs: _Empty(),
    )
    assert _probe_orphan_drive('/dev/sr0') is None

    data = migrate_legacy_profiles(
        raw_profiles='{}',
        device='/dev/sr99',
        drive_sample_offset=6,
        drive_offset_configured=True,
        drive_offset_device='/dev/sr99',
        drive_overread_lead_in=False,
        drive_overread_lead_out=False,
        drive_overread_probed=True,
        drive_overread_device='/dev/sr99',
        drives=[],
    )
    assert data.get('profiles') == {}
    assert not any(str(key).startswith('device:') for key in (data.get('profiles') or {}))
    assert profiles_need_migration(dump_drive_profiles(data))


def test_migrate_missing_target_does_not_stamp_other_drive(monkeypatch) -> None:
    connected = OpticalDrive(
        device='/dev/sr0',
        name='sr0',
        vendor='PIONEER',
        model='DVD-RW',
        serial='',
        key='PIONEER:DVD-RW',
        label='PIONEER DVD-RW',
    )
    monkeypatch.setattr(
        'ready2rip.drive_profiles._probe_orphan_drive',
        lambda _device: None,
    )
    data = migrate_legacy_profiles(
        raw_profiles='{}',
        device='/dev/sr1',
        drive_sample_offset=6,
        drive_offset_configured=True,
        drive_offset_device='/dev/sr1',
        drive_overread_lead_in=False,
        drive_overread_lead_out=False,
        drive_overread_probed=False,
        drive_overread_device='',
        drives=[connected],
    )
    stamped = data['profiles'].get('PIONEER:DVD-RW')
    assert stamped is None or stamped.get('state') != STATE_CONFIRMED
    assert stamped is None or stamped.get('sample_offset') != 6
