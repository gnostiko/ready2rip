# SPDX-License-Identifier: GPL-3.0-or-later
"""Gi-free tests for Verify-column appearance."""

from __future__ import annotations

from pathlib import Path

from ready2rip.accuraterip import (
    AccurateRipConfidence,
    AccurateRipResult,
    local_verify_fail,
    local_verify_ok,
)
from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.metadata.cache import MetadataCache, accuraterip_from_dicts, accuraterip_to_dicts
from ready2rip.metadata.models import AlbumMetadata
from ready2rip.verify_mark import (
    CSS_ERROR,
    CSS_OK,
    CSS_WARNING,
    ICON_ERROR,
    ICON_OK,
    ICON_WARNING,
    TOOLTIP_AR_MISMATCH,
    TOOLTIP_AR_VERIFIED,
    TOOLTIP_CRC_MATCH,
    TOOLTIP_CRC_MATCH_ERROR,
    TOOLTIP_CRC_MATCH_MISMATCH,
    TOOLTIP_CRC_MATCH_NOT_IN_DB,
    TOOLTIP_CRC_MISMATCH,
    TOOLTIP_NOT_IN_DB,
    attach_crc_verified,
    verify_mark,
    verify_tooltip,
)


def _ar(conf: AccurateRipConfidence, *, crc=None, local=False, message='') -> AccurateRipResult:
    return AccurateRipResult(
        1,
        conf,
        message=message,
        local=local,
        crc_verified=crc,
    )


def test_ar_match_is_green_verified_even_if_not_crc_tested() -> None:
    mark = verify_mark(_ar(AccurateRipConfidence.MATCH, crc=None))
    assert mark.visible and mark.icon_name == ICON_OK and mark.css_class == CSS_OK
    assert mark.tooltip == TOOLTIP_AR_VERIFIED
    # CRC match must not change the AccurateRip-verified tooltip.
    assert verify_mark(_ar(AccurateRipConfidence.MATCH, crc=True)).tooltip == TOOLTIP_AR_VERIFIED


def test_crc_match_without_ar_is_green_with_distinct_tooltip() -> None:
    not_in_db = verify_mark(_ar(AccurateRipConfidence.NOT_IN_DB, crc=True))
    assert not_in_db.visible and not_in_db.icon_name == ICON_OK and not_in_db.css_class == CSS_OK
    assert not_in_db.tooltip == TOOLTIP_CRC_MATCH_NOT_IN_DB

    local_ok = verify_mark(
        attach_crc_verified(local_verify_ok(1, message='Track 1 ripped OK'), True)
    )
    assert local_ok.visible and local_ok.icon_name == ICON_OK
    assert local_ok.tooltip == TOOLTIP_CRC_MATCH
    # The two “green check” states stay distinguishable.
    assert local_ok.tooltip != TOOLTIP_AR_VERIFIED
    assert not_in_db.tooltip != TOOLTIP_AR_VERIFIED


def test_untested_track_is_not_a_crc_checkmark() -> None:
    # AccurateRip off, no test & copy (Burst, or a local “ripped OK”).
    hidden = verify_mark(local_verify_ok(1))
    assert not hidden.visible and hidden.tooltip == ''

    # In the database? Still AccurateRip verified (tested above). Not in the
    # database and not tested: warning, not a red X and not a green check.
    warn = verify_mark(_ar(AccurateRipConfidence.NOT_IN_DB, crc=None))
    assert warn.visible and warn.icon_name == ICON_WARNING and warn.css_class == CSS_WARNING
    assert warn.tooltip == TOOLTIP_NOT_IN_DB


def test_ar_mismatch_with_crc_match_is_warning_not_green() -> None:
    mark = verify_mark(_ar(AccurateRipConfidence.MISMATCH, crc=True))
    assert mark.visible and mark.icon_name == ICON_WARNING and mark.css_class == CSS_WARNING
    assert mark.tooltip == TOOLTIP_CRC_MATCH_MISMATCH
    assert mark.icon_name != ICON_OK


def test_ar_error_with_crc_match_is_warning_not_green() -> None:
    mark = verify_mark(_ar(AccurateRipConfidence.ERROR, crc=True, message='lookup failed'))
    assert mark.visible and mark.icon_name == ICON_WARNING
    assert mark.tooltip == TOOLTIP_CRC_MATCH_ERROR


def test_crc_mismatch_is_red() -> None:
    mark = verify_mark(attach_crc_verified(local_verify_fail(1, 'Test & copy CRC mismatch'), False))
    assert mark.visible and mark.icon_name == ICON_ERROR and mark.css_class == CSS_ERROR
    assert mark.tooltip == TOOLTIP_CRC_MISMATCH

    assert (
        verify_mark(_ar(AccurateRipConfidence.MISMATCH, crc=False)).tooltip == TOOLTIP_CRC_MISMATCH
    )


def test_untested_ar_mismatch_and_error_stay_red() -> None:
    mismatch = verify_mark(_ar(AccurateRipConfidence.MISMATCH, crc=None))
    assert mismatch.icon_name == ICON_ERROR and mismatch.tooltip == TOOLTIP_AR_MISMATCH
    err = verify_mark(_ar(AccurateRipConfidence.ERROR, crc=None, message='lookup failed'))
    assert err.icon_name == ICON_ERROR and err.tooltip == 'lookup failed'


def test_hidden_when_result_is_none() -> None:
    mark = verify_mark(None)
    assert not mark.visible and mark.icon_name == '' and mark.tooltip == ''


def test_tooltips_are_short_sentence_case_fragments() -> None:
    tips = {
        TOOLTIP_AR_VERIFIED,
        TOOLTIP_CRC_MATCH,
        TOOLTIP_CRC_MATCH_NOT_IN_DB,
        TOOLTIP_CRC_MATCH_MISMATCH,
        TOOLTIP_CRC_MATCH_ERROR,
        TOOLTIP_NOT_IN_DB,
        TOOLTIP_AR_MISMATCH,
        TOOLTIP_CRC_MISMATCH,
    }
    for tip in tips:
        assert tip[0].isupper() and not tip.endswith('.')
        assert '  ' not in tip
        assert len(tip) <= 40


def test_cache_roundtrip_keeps_crc_verified(tmp_path: Path) -> None:
    result = AccurateRipResult(
        2,
        AccurateRipConfidence.NOT_IN_DB,
        message='Track not in AccurateRip database',
        crc_verified=True,
    )
    rows = accuraterip_to_dicts([result])
    assert rows[0]['crc_verified'] is True
    loaded = accuraterip_from_dicts(rows)
    assert loaded[0].crc_verified is True
    assert verify_mark(loaded[0]).tooltip == TOOLTIP_CRC_MATCH_NOT_IN_DB

    # Older cache entries without the field are “not tested”.
    legacy = accuraterip_from_dicts(
        [{'track_number': 1, 'confidence': 'NOT_IN_DB', 'message': 'missing'}]
    )
    assert legacy[0].crc_verified is None
    assert verify_mark(legacy[0]).tooltip == TOOLTIP_NOT_IN_DB

    cache = MetadataCache(tmp_path, prune_on_init=False)
    info = DiscInfo(
        device='/dev/sr0',
        tracks=[TrackInfo(number=1, start_sector=0, length_sectors=1000)],
        freedb_id='aabbccdd',
    )
    cache.save(
        info,
        AlbumMetadata(title='Cached'),
        accuraterip=[result],
        accuraterip_offset=6,
    )
    again = cache.load(info)
    assert again.accuraterip[0].crc_verified is True
    assert again.accuraterip[0].confidence is AccurateRipConfidence.NOT_IN_DB


def test_verify_tooltip_includes_status_confidence_and_crc() -> None:
    result = AccurateRipResult(
        1,
        AccurateRipConfidence.MATCH,
        confidence_count=12,
        crc_v2='abcd1234',
        matched_version='v2',
    )
    tip = verify_tooltip('AccurateRip Verified', result)
    assert tip.startswith('AccurateRip Verified')
    assert 'confidence 12' in tip
    assert 'ABCD1234' in tip
    mismatch = verify_tooltip(
        'Secure',
        AccurateRipResult(1, AccurateRipConfidence.MISMATCH, crc_verified=True),
    )
    assert mismatch.startswith('Secure')
    assert 'AccurateRip mismatch' in mismatch
    assert 'CRCs match' in mismatch
