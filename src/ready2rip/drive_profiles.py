# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-drive sample-offset profiles stored as versioned JSON."""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ready2rip.disc.enumerate import (
    OpticalDrive,
    enumerate_optical_drives,
    friendly_drive_name,
    model_key,
    profile_lookup_keys,
    serial_key,
)
from ready2rip.i18n import _

log = logging.getLogger(__name__)

PROFILES_VERSION = 1
EMPTY_PROFILES = {'version': PROFILES_VERSION, 'selected': '', 'profiles': {}}

SOURCE_DRIVE_LIST = 'drive-list'
SOURCE_DETECTED = 'detected'
SOURCE_MANUAL = 'manual'

STATE_UNKNOWN = 'unknown'
STATE_LISTED = 'listed'
STATE_PROVISIONAL = 'provisional'
STATE_CONFIRMED = 'confirmed'


def empty_profile(
    *,
    label: str = '',
    vendor: str = '',
    model: str = '',
    rev: str = '',
    serial: str = '',
) -> dict[str, Any]:
    return {
        'label': label or friendly_drive_name(vendor, model),
        'vendor': vendor,
        'model': model,
        'rev': rev,
        'serial': serial,
        'sample_offset': 0,
        'source': SOURCE_DRIVE_LIST,
        'state': STATE_UNKNOWN,
        'seen_disc_ids': [],
        'candidate_offsets': [],
        'overread_lead_in': False,
        'overread_lead_out': False,
        'overread_probed': False,
    }


def parse_drive_profiles(raw: str | None) -> dict[str, Any]:
    """Parse stored JSON; return an empty v1 document on any problem."""
    text = (raw or '').strip()
    if not text or text == '{}':
        return deepcopy(EMPTY_PROFILES)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return deepcopy(EMPTY_PROFILES)
    if not isinstance(data, dict):
        return deepcopy(EMPTY_PROFILES)
    profiles = data.get('profiles')
    if not isinstance(profiles, dict):
        profiles = {}
    clean: dict[str, Any] = {}
    for key, value in profiles.items():
        if isinstance(key, str) and isinstance(value, dict):
            clean[key] = _normalize_profile(value)
    selected = data.get('selected')
    if not isinstance(selected, str):
        selected = ''
    version = data.get('version')
    try:
        version_i = int(version) if version is not None else PROFILES_VERSION
    except (TypeError, ValueError):
        version_i = PROFILES_VERSION
    return {'version': version_i or PROFILES_VERSION, 'selected': selected, 'profiles': clean}


def dump_drive_profiles(data: dict[str, Any]) -> str:
    payload = {
        'version': int(data.get('version') or PROFILES_VERSION),
        'selected': str(data.get('selected') or ''),
        'profiles': data.get('profiles') or {},
    }
    return json.dumps(payload, separators=(',', ':'), sort_keys=True)


def _normalize_profile(value: dict[str, Any]) -> dict[str, Any]:
    base = empty_profile(
        label=str(value.get('label') or ''),
        vendor=str(value.get('vendor') or ''),
        model=str(value.get('model') or ''),
        rev=str(value.get('rev') or ''),
        serial=str(value.get('serial') or ''),
    )
    try:
        base['sample_offset'] = int(value.get('sample_offset') or 0)
    except (TypeError, ValueError):
        base['sample_offset'] = 0
    source = str(value.get('source') or SOURCE_DRIVE_LIST)
    if source not in (SOURCE_DRIVE_LIST, SOURCE_DETECTED, SOURCE_MANUAL):
        source = SOURCE_DRIVE_LIST
    base['source'] = source
    state = str(value.get('state') or STATE_UNKNOWN)
    if state not in (STATE_UNKNOWN, STATE_LISTED, STATE_PROVISIONAL, STATE_CONFIRMED):
        state = STATE_UNKNOWN
    base['state'] = state
    seen = value.get('seen_disc_ids') or []
    base['seen_disc_ids'] = [str(x) for x in seen if str(x)]
    cands = value.get('candidate_offsets') or []
    out_cands: list[int] = []
    for item in cands:
        try:
            out_cands.append(int(item))
        except (TypeError, ValueError):
            continue
    base['candidate_offsets'] = out_cands
    base['overread_lead_in'] = bool(value.get('overread_lead_in'))
    base['overread_lead_out'] = bool(value.get('overread_lead_out'))
    base['overread_probed'] = bool(value.get('overread_probed'))
    return base


def profiles_need_migration(raw: str | None) -> bool:
    text = (raw or '').strip()
    if not text or text == '{}':
        return True
    data = parse_drive_profiles(text)
    return int(data.get('version') or 0) < PROFILES_VERSION or not data.get('profiles')


def migrate_legacy_profiles(
    *,
    raw_profiles: str | None,
    device: str,
    drive_sample_offset: int,
    drive_offset_configured: bool,
    drive_offset_device: str,
    drive_overread_lead_in: bool,
    drive_overread_lead_out: bool,
    drive_overread_probed: bool,
    drive_overread_device: str,
    drives: list[OpticalDrive] | None = None,
) -> dict[str, Any]:
    """Fold legacy single-drive keys into the matching hardware profile."""
    data = parse_drive_profiles(raw_profiles)
    if data.get('profiles') and int(data.get('version') or 0) >= PROFILES_VERSION:
        if not profiles_need_migration(raw_profiles):
            return data

    connected = drives if drives is not None else enumerate_optical_drives(allow_sgio=False)
    target_device = (drive_offset_device or drive_overread_device or device or '').strip()
    drive = _match_device(connected, target_device)
    # A recorded device that is not connected must not be stamped onto a
    # different drive. Fall back to the only connected drive only when no
    # target device was recorded at all.
    if drive is None and not target_device and len(connected) == 1:
        drive = connected[0]
    if drive is None:
        drive = _probe_orphan_drive(target_device or device)

    if drive is None:
        legacy = (
            bool(drive_offset_configured)
            or int(drive_sample_offset or 0) != 0
            or bool(drive_overread_probed)
        )
        if legacy:
            # Keep the legacy keys eligible for migration once the drive returns.
            return data
        data['version'] = PROFILES_VERSION
        return data

    key = drive.key or model_key(drive.vendor, drive.model) or f'device:{drive.name}'
    profile = data['profiles'].get(key) or empty_profile(
        label=drive.friendly_name,
        vendor=drive.vendor,
        model=drive.model,
        rev=drive.rev,
        serial=drive.serial,
    )
    if drive_offset_configured:
        profile['sample_offset'] = int(drive_sample_offset)
        if profile.get('source') != SOURCE_MANUAL:
            profile['source'] = SOURCE_DETECTED
            profile['state'] = STATE_CONFIRMED
    elif int(drive_sample_offset):
        profile['sample_offset'] = int(drive_sample_offset)
        profile['source'] = SOURCE_MANUAL
        profile['state'] = STATE_CONFIRMED
    if drive_overread_probed:
        profile['overread_lead_in'] = bool(drive_overread_lead_in)
        profile['overread_lead_out'] = bool(drive_overread_lead_out)
        profile['overread_probed'] = True
    data['profiles'][key] = profile
    data['selected'] = key
    data['version'] = PROFILES_VERSION
    return data


def _match_device(drives: list[OpticalDrive], device: str) -> OpticalDrive | None:
    if not device:
        return None
    for drive in drives:
        if drive.device == device:
            return drive
    return None


def _probe_orphan_drive(device: str) -> OpticalDrive | None:
    if not device or not Path(device).exists():
        return None
    try:
        from ready2rip.disc.drive_info import probe_drive
        from ready2rip.disc.enumerate import OpticalDrive as Drive
        from ready2rip.disc.enumerate import assign_drive_keys, friendly_drive_name
    except Exception:
        return None
    try:
        info = probe_drive(device, allow_optical=False)
    except Exception:
        return None
    if info is None:
        return None
    identity = (
        (info.vendor or '').strip() or (info.model or '').strip() or (info.serial or '').strip()
    )
    if not identity:
        return None
    drive = Drive(
        device=device,
        name=device.rsplit('/', 1)[-1],
        vendor=info.vendor,
        model=info.model,
        rev=info.revision,
        serial=info.serial,
        label=friendly_drive_name(info.vendor, info.model),
    )
    assign_drive_keys([drive])
    return drive


def profile_key_for_drive(data: dict[str, Any], drive: OpticalDrive) -> str:
    """Return the stored profile key for *drive*, or the key a new profile should use."""
    profiles = data.get('profiles') or {}
    current = drive.key or model_key(drive.vendor, drive.model)
    unit_key = serial_key(drive.vendor, drive.model, drive.serial) if drive.serial else ''
    # A calibration saved while two identical drives were connected lives under
    # the serial key. After one is unplugged the remaining drive's key reverts
    # to vendor:model, so the serial entry must still win over a shared model profile.
    if unit_key and unit_key in profiles and current != unit_key:
        return unit_key
    for key in profile_lookup_keys(
        key=current,
        vendor=drive.vendor,
        model=drive.model,
        serial=drive.serial,
    ):
        if key in profiles:
            return key
    return current or unit_key


def ensure_profile_for_drive(data: dict[str, Any], drive: OpticalDrive) -> dict[str, Any]:
    key = drive.key or model_key(drive.vendor, drive.model)
    profiles = data.setdefault('profiles', {})
    found = profile_key_for_drive(data, drive)
    profile = profiles.get(found) if found else None
    storage_key = found if profile is not None else key
    if profile is None:
        profile = empty_profile(
            label=drive.friendly_name,
            vendor=drive.vendor,
            model=drive.model,
            rev=drive.rev,
            serial=drive.serial,
        )
    elif key and found != key and found == model_key(drive.vendor, drive.model):
        # Two identical drives are connected: copy the shared model profile
        # onto this unit's serial key so each drive can keep its own offset.
        profile = deepcopy(profile)
        storage_key = key
    profile['label'] = drive.friendly_name
    profile['vendor'] = drive.vendor or profile.get('vendor') or ''
    profile['model'] = drive.model or profile.get('model') or ''
    profile['rev'] = drive.rev or profile.get('rev') or ''
    if drive.serial:
        profile['serial'] = drive.serial
    profiles[storage_key] = _normalize_profile(profile)
    return profiles[storage_key]


def apply_listed_offset(profile: dict[str, Any], listed: int | None) -> dict[str, Any]:
    """Fill an unknown profile from DriveOffsets.bin without touching manual offsets."""
    if listed is None:
        return profile
    if profile.get('source') == SOURCE_MANUAL:
        return profile
    state = profile.get('state')
    if state in (STATE_CONFIRMED, STATE_PROVISIONAL):
        return profile
    profile['sample_offset'] = int(listed)
    profile['source'] = SOURCE_DRIVE_LIST
    profile['state'] = STATE_LISTED
    return profile


def resolved_offset(profile: dict[str, Any] | None) -> tuple[int, str, str]:
    """Return ``(offset, source, state)`` using the spec priority order."""
    if not profile:
        return 0, SOURCE_DRIVE_LIST, STATE_UNKNOWN
    source = str(profile.get('source') or SOURCE_DRIVE_LIST)
    state = str(profile.get('state') or STATE_UNKNOWN)
    try:
        offset = int(profile.get('sample_offset') or 0)
    except (TypeError, ValueError):
        offset = 0
    if source == SOURCE_MANUAL:
        return offset, SOURCE_MANUAL, STATE_CONFIRMED if state == STATE_UNKNOWN else state
    if state in (STATE_CONFIRMED, STATE_PROVISIONAL) and source == SOURCE_DETECTED:
        return offset, SOURCE_DETECTED, state
    if state == STATE_LISTED:
        return offset, SOURCE_DRIVE_LIST, STATE_LISTED
    if state in (STATE_CONFIRMED, STATE_PROVISIONAL):
        return offset, source, state
    return 0, source, STATE_UNKNOWN


def offset_is_ready(profile: dict[str, Any] | None) -> bool:
    """True when ripping with AccurateRip verification may proceed."""
    _offset, _source, state = resolved_offset(profile)
    return state in (STATE_LISTED, STATE_PROVISIONAL, STATE_CONFIRMED)


def calibration_subtitle(profile: dict[str, Any] | None) -> str:
    """Preferences expander subtitle for the current drive profile."""
    if not profile:
        return _('Not detected yet')
    _offset, source, state = resolved_offset(profile)
    if state == STATE_PROVISIONAL:
        return _('Check with another CD')
    if source == SOURCE_MANUAL or state == STATE_CONFIRMED:
        return f'{int(profile.get("sample_offset") or 0):+d}'
    if state == STATE_LISTED:
        return f'{int(profile.get("sample_offset") or 0):+d}'
    return _('Not detected yet')


@dataclass
class DetectionDecision:
    """How a disc's matching offsets should update a drive profile."""

    action: str  # save | confirm | candidates | contradict | ignore | noop
    offset: int | None = None
    state: str = STATE_UNKNOWN
    candidates: list[int] | None = None
    message: str = ''


def decide_detection(
    profile: dict[str, Any],
    *,
    disc_id: str,
    matches: list[int],
    listed_offset: int | None,
) -> DetectionDecision:
    """Apply sector-450 / full-scan results without overwriting a manual offset."""
    if profile.get('source') == SOURCE_MANUAL:
        return DetectionDecision(action='noop', message='Manual offset kept.')

    unique = sorted(set(int(x) for x in matches))
    seen = [str(x) for x in (profile.get('seen_disc_ids') or [])]
    different_disc = bool(disc_id) and disc_id not in seen
    current_state = str(profile.get('state') or STATE_UNKNOWN)
    try:
        current_offset = int(profile.get('sample_offset') or 0)
    except (TypeError, ValueError):
        current_offset = 0
    prior_candidates = []
    for item in profile.get('candidate_offsets') or []:
        try:
            prior_candidates.append(int(item))
        except (TypeError, ValueError):
            continue

    if prior_candidates and unique:
        narrowed = sorted(set(unique) & set(prior_candidates))
        # A later disc whose matches miss the stored candidates means the first
        # set was incomplete. Evaluate this disc on its own so detection can
        # recover without a manual offset.
        unique = narrowed if narrowed else unique

    if not unique:
        return DetectionDecision(
            action='ignore',
            message='No matching sample offset on this disc.',
        )

    if len(unique) > 1:
        return DetectionDecision(
            action='candidates',
            candidates=unique,
            message='Several possible offsets; check with another CD.',
        )

    found = unique[0]
    if current_state == STATE_CONFIRMED:
        if found == current_offset:
            return DetectionDecision(action='confirm', offset=found, state=STATE_CONFIRMED)
        return DetectionDecision(
            action='contradict',
            offset=found,
            message='Check with another CD',
        )

    if current_state == STATE_PROVISIONAL and different_disc and found != current_offset:
        return DetectionDecision(
            action='contradict',
            offset=found,
            message='Check with another CD',
        )

    agrees = listed_offset is not None and int(listed_offset) == found
    if agrees:
        return DetectionDecision(action='save', offset=found, state=STATE_CONFIRMED)

    if current_state == STATE_PROVISIONAL and different_disc and found == current_offset:
        return DetectionDecision(action='confirm', offset=found, state=STATE_CONFIRMED)

    return DetectionDecision(action='save', offset=found, state=STATE_PROVISIONAL)


def apply_detection_decision(
    profile: dict[str, Any],
    decision: DetectionDecision,
    *,
    disc_id: str,
) -> dict[str, Any]:
    """Mutate *profile* from a :class:`DetectionDecision`."""
    if decision.action in ('noop', 'ignore', 'contradict'):
        return profile
    seen = list(profile.get('seen_disc_ids') or [])
    if disc_id and disc_id not in seen:
        seen.append(disc_id)
    profile['seen_disc_ids'] = seen
    if decision.action == 'candidates':
        profile['candidate_offsets'] = list(decision.candidates or [])
        usable = profile.get('state') in (STATE_LISTED, STATE_CONFIRMED, STATE_PROVISIONAL)
        if usable:
            # Keep a listed, provisional, or confirmed offset until a later
            # disc narrows the candidates. Ambiguous matches must not demote
            # a usable offset to unknown or replace its source.
            return profile
        profile['source'] = SOURCE_DETECTED
        profile['state'] = STATE_UNKNOWN
        return profile
    if decision.offset is None:
        return profile
    profile['sample_offset'] = int(decision.offset)
    profile['source'] = SOURCE_DETECTED
    profile['state'] = decision.state
    profile['candidate_offsets'] = []
    return profile
