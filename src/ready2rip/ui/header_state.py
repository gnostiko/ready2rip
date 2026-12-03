# SPDX-License-Identifier: GPL-3.0-or-later
"""Header bar Rip button state (gi-free so CI can test it).

HIG (Header Bars, Buttons): the primary action sits at the start of the header
bar with the suggested style; while it runs, the same button becomes a
destructive Cancel in place. An insensitive button carries a tooltip that says
why it cannot be used; an enabled one names the shortcut. Cancel needs no hint.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RipButtonState:
    page: str  # 'rip' or 'cancel' (stack page; both labels share one width)
    sensitive: bool
    destructive: bool
    tooltip: str


def rip_button_state(
    *,
    ripping: bool,
    has_disc: bool,
    selected_tracks: int,
    copy_image: bool = False,
) -> RipButtonState:
    if ripping:
        return RipButtonState('cancel', True, True, '')
    if not has_disc:
        return RipButtonState('rip', False, False, 'Insert an audio CD to rip it')
    if copy_image:
        return RipButtonState('rip', True, False, 'Rip the whole disc as an image (Ctrl+R)')
    if selected_tracks <= 0:
        return RipButtonState('rip', False, False, 'Select at least one track to rip')
    noun = 'track' if selected_tracks == 1 else 'tracks'
    return RipButtonState('rip', True, False, f'Rip {selected_tracks} selected {noun} (Ctrl+R)')
