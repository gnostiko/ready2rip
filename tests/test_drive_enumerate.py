# SPDX-License-Identifier: GPL-3.0-or-later
"""Optical drive enumeration and duplicate-model disambiguation."""

from __future__ import annotations

from pathlib import Path

from ready2rip.disc.enumerate import (
    OpticalDrive,
    assign_drive_keys,
    assign_drive_labels,
    enumerate_optical_drives,
    friendly_drive_name,
    model_key,
    pick_active_drive,
    profile_lookup_keys,
    serial_key,
    tray_state_subtitle,
)


def _sysfs_drive(
    root: Path, name: str, vendor: str, model: str, rev: str = '1.0', serial: str = ''
) -> None:
    device = root / 'sys' / 'block' / name / 'device'
    device.mkdir(parents=True)
    (device / 'vendor').write_text(vendor + '\n', encoding='utf-8')
    (device / 'model').write_text(model + '\n', encoding='utf-8')
    (device / 'rev').write_text(rev + '\n', encoding='utf-8')
    if serial:
        (device / 'serial').write_text(serial + '\n', encoding='utf-8')
    dev = root / 'dev'
    dev.mkdir(exist_ok=True)
    (dev / name).write_bytes(b'')


def test_enumerate_reads_sysfs_and_requires_dev_node(tmp_path: Path) -> None:
    _sysfs_drive(tmp_path, 'sr0', 'ASUS', 'BW-16D1HT', 'A204')
    # Present in sysfs but missing /dev node — skip.
    missing = tmp_path / 'sys' / 'block' / 'sr1' / 'device'
    missing.mkdir(parents=True)
    (missing / 'vendor').write_text('PIONEER\n', encoding='utf-8')
    (missing / 'model').write_text('DVD-RW\n', encoding='utf-8')
    (missing / 'rev').write_text('1\n', encoding='utf-8')
    # Non-optical block device is ignored.
    (tmp_path / 'sys' / 'block' / 'sda').mkdir()

    drives = enumerate_optical_drives(
        sys_block=tmp_path / 'sys' / 'block',
        dev_root=tmp_path / 'dev',
        by_id=tmp_path / 'by-id',
        allow_sgio=False,
        probe_fallback=False,
    )
    assert [d.name for d in drives] == ['sr0']
    assert drives[0].vendor == 'ASUS'
    assert drives[0].model == 'BW-16D1HT'
    assert drives[0].rev == 'A204'
    assert drives[0].key == 'ASUS:BW-16D1HT'
    assert '/dev/sr' not in drives[0].friendly_name
    assert drives[0].friendly_name == 'ASUS BW-16D1HT'


def test_duplicate_models_disambiguate_with_distinct_serials(tmp_path: Path) -> None:
    _sysfs_drive(tmp_path, 'sr0', 'HL-DT-ST', 'DVDRAM GUE1N', serial='AAA111')
    _sysfs_drive(tmp_path, 'sr1', 'HL-DT-ST', 'DVDRAM GUE1N', serial='BBB222')
    drives = enumerate_optical_drives(
        sys_block=tmp_path / 'sys' / 'block',
        dev_root=tmp_path / 'dev',
        by_id=tmp_path / 'missing-by-id',
        allow_sgio=False,
        probe_fallback=False,
    )
    keys = {d.device[-3:]: d.key for d in drives}
    assert keys['sr0'] == 'HL-DT-ST:DVDRAM GUE1N:AAA111'
    assert keys['sr1'] == 'HL-DT-ST:DVDRAM GUE1N:BBB222'
    labels = [d.label for d in drives]
    assert labels == ['HL-DT-ST DVDRAM GUE1N (1)', 'HL-DT-ST DVDRAM GUE1N (2)']


def test_identical_drives_without_serials_share_model_profile() -> None:
    drives = [
        OpticalDrive(device='/dev/sr0', name='sr0', vendor='ASUS', model='BW-16D1HT'),
        OpticalDrive(device='/dev/sr1', name='sr1', vendor='ASUS', model='BW-16D1HT'),
    ]
    assign_drive_keys(drives)
    assign_drive_labels(drives)
    assert drives[0].key == drives[1].key == 'ASUS:BW-16D1HT'


def test_profile_lookup_keys_prefer_serial_then_model() -> None:
    keys = profile_lookup_keys(
        key='ASUS:BW-16D1HT',
        vendor='ASUS',
        model='BW-16D1HT',
        serial='XYZ',
    )
    assert keys == [
        'ASUS:BW-16D1HT',
        serial_key('ASUS', 'BW-16D1HT', 'XYZ'),
    ]


def test_single_model_does_not_need_serial_in_key() -> None:
    drives = [
        OpticalDrive(
            device='/dev/sr0',
            name='sr0',
            vendor='ASUS',
            model='BW-16D1HT',
            serial='XYZ',
        )
    ]
    assign_drive_keys(drives)
    assert drives[0].key == model_key('ASUS', 'BW-16D1HT')


def test_pick_active_drive_auto_select_and_failover() -> None:
    a = OpticalDrive(device='/dev/sr0', name='sr0', vendor='A', model='One')
    b = OpticalDrive(device='/dev/sr1', name='sr1', vendor='B', model='Two')
    assert pick_active_drive([a], selected_device='/dev/sr9') is a
    assert pick_active_drive([], selected_device='/dev/sr0') is None
    chosen = pick_active_drive(
        [a, b],
        selected_device='/dev/sr9',
        tray_states={'/dev/sr0': 'no_disc', '/dev/sr1': 'disc_ok'},
    )
    assert chosen is b
    switched = pick_active_drive(
        [a, b],
        selected_device='/dev/sr0',
        tray_states={'/dev/sr0': 'no_disc', '/dev/sr1': 'disc_ok'},
    )
    assert switched is b
    stayed = pick_active_drive(
        [a, b],
        selected_device='/dev/sr0',
        tray_states={'/dev/sr0': 'disc_ok', '/dev/sr1': 'disc_ok'},
    )
    assert stayed is a


def test_friendly_name_and_tray_copy() -> None:
    assert friendly_drive_name('ASUS', 'ASUS BW-16D1HT') == 'ASUS BW-16D1HT'
    assert tray_state_subtitle('disc_ok') == 'Disc inserted'
    assert tray_state_subtitle('no_disc') == 'No disc'
    assert tray_state_subtitle('tray_open') == 'Tray open'
    assert '/dev/' not in tray_state_subtitle('missing')
