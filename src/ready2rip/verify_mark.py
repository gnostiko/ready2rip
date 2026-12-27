# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify-column appearance: icon, colour, and tooltip (gi-free).

AccurateRip MATCH is the strongest “OK” and always uses the green check with
“AccurateRip verified”. When test & copy CRCs match but AccurateRip did not
confirm the track (database miss, or AccurateRip off), the same green check
is used with a distinct tooltip so the two outcomes stay readable.

AccurateRip mismatch or error is never a plain green check, even if the two
local reads agreed: the disc may be a different pressing, or the offset may
be wrong. Those cases use a warning icon.
"""

from __future__ import annotations

from dataclasses import dataclass

from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult
from ready2rip.i18n import N_, _

# Short, sentence-case fragments (no trailing period). The middot matches
# other compact status strings in the app.
TOOLTIP_AR_VERIFIED = N_('AccurateRip verified')
TOOLTIP_CRC_MATCH = N_('CRCs match')
TOOLTIP_CRC_MATCH_NOT_IN_DB = N_('CRCs match · Not in AccurateRip')
TOOLTIP_CRC_MATCH_MISMATCH = N_('CRCs match · AccurateRip mismatch')
TOOLTIP_CRC_MATCH_ERROR = N_('CRCs match · AccurateRip error')
TOOLTIP_NOT_IN_DB = N_('Not in AccurateRip')
TOOLTIP_AR_MISMATCH = N_('AccurateRip mismatch')
TOOLTIP_AR_ERROR = N_('AccurateRip error')
TOOLTIP_CRC_MISMATCH = N_('CRCs do not match')

ICON_OK = 'emblem-ok-symbolic'
ICON_WARNING = 'dialog-warning-symbolic'
ICON_ERROR = 'window-close-symbolic'

CSS_OK = 'success'
CSS_WARNING = 'warning'
CSS_ERROR = 'error'

# CSS classes the Verify icon may carry; always stripped before re-applying.
VERIFY_STATUS_CSS = (CSS_OK, CSS_WARNING, CSS_ERROR)


@dataclass(frozen=True)
class VerifyMark:
    """How one track’s Verify icon should look."""

    icon_name: str = ''
    css_class: str = ''
    tooltip: str = ''
    visible: bool = False


HIDDEN = VerifyMark()


def attach_crc_verified(
    result: AccurateRipResult | None,
    crc_verified: bool | None,
) -> AccurateRipResult | None:
    """Copy the test & copy outcome onto a Verify result (in place)."""
    if result is not None:
        result.crc_verified = crc_verified
    return result


def verify_mark(result: AccurateRipResult | None) -> VerifyMark:
    """Map an AccurateRip (or local) result plus CRC status to a Verify icon.

    *crc_verified* on the result is True/False only when a real test & copy
    was performed; None means the track was not tested (Burst, a
    skipped re-verify, or an older cache entry).
    """
    if result is None:
        return HIDDEN

    crc = result.crc_verified
    conf = result.confidence
    local = bool(result.local)

    if conf is AccurateRipConfidence.MATCH and not local:
        return VerifyMark(ICON_OK, CSS_OK, _(TOOLTIP_AR_VERIFIED), True)

    if conf is AccurateRipConfidence.MATCH and local:
        # AccurateRip was off (or a synthetic local OK). Green only when the
        # two reads actually agreed; an untested rip is not a verification.
        if crc is True:
            return VerifyMark(ICON_OK, CSS_OK, _(TOOLTIP_CRC_MATCH), True)
        if crc is False:
            return VerifyMark(ICON_ERROR, CSS_ERROR, _(TOOLTIP_CRC_MISMATCH), True)
        return HIDDEN

    if conf is AccurateRipConfidence.NOT_IN_DB:
        if crc is True:
            return VerifyMark(ICON_OK, CSS_OK, _(TOOLTIP_CRC_MATCH_NOT_IN_DB), True)
        if crc is False:
            return VerifyMark(ICON_ERROR, CSS_ERROR, _(TOOLTIP_CRC_MISMATCH), True)
        # Untested, and the database does not know the track: not a failure
        # of the rip, so do not use the red X.
        return VerifyMark(ICON_WARNING, CSS_WARNING, _(TOOLTIP_NOT_IN_DB), True)

    if conf is AccurateRipConfidence.MISMATCH:
        if crc is True:
            return VerifyMark(ICON_WARNING, CSS_WARNING, _(TOOLTIP_CRC_MATCH_MISMATCH), True)
        if crc is False:
            return VerifyMark(ICON_ERROR, CSS_ERROR, _(TOOLTIP_CRC_MISMATCH), True)
        return VerifyMark(ICON_ERROR, CSS_ERROR, _(TOOLTIP_AR_MISMATCH), True)

    # ERROR (AccurateRip lookup/decode failure, or local_verify_fail).
    if crc is True:
        return VerifyMark(ICON_WARNING, CSS_WARNING, _(TOOLTIP_CRC_MATCH_ERROR), True)
    if crc is False:
        return VerifyMark(ICON_ERROR, CSS_ERROR, _(TOOLTIP_CRC_MISMATCH), True)
    tip = (result.message or '').strip() or _(TOOLTIP_AR_ERROR)
    return VerifyMark(ICON_ERROR, CSS_ERROR, tip, True)
