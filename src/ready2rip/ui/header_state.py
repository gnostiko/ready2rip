# SPDX-License-Identifier: GPL-3.0-or-later
"""Header bar Rip button state (gi-free so CI can test it).

The primary action sits at the start of the header bar with the suggested
style; while a rip runs, the same button becomes a destructive Stop in place.
An insensitive button carries a tooltip that says why it cannot be used; an
enabled one names the shortcut. Stop needs no hint.
"""

from __future__ import annotations

from dataclasses import dataclass

from ready2rip.i18n import _, ngettext


@dataclass(frozen=True)
class RipButtonState:
    page: str  # 'rip' or 'stop' (stack page; both labels share one width)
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
        return RipButtonState('stop', True, True, '')
    if not has_disc:
        return RipButtonState('rip', False, False, _('Insert an audio CD to rip it'))
    if copy_image:
        return RipButtonState('rip', True, False, _('Rip the whole disc as an image (Ctrl+R)'))
    if selected_tracks <= 0:
        return RipButtonState('rip', False, False, _('Select at least one track to rip'))
    # Translators: {n} is how many tracks are selected. Ctrl+R is the shortcut.
    tip = ngettext(
        'Rip {n} selected track (Ctrl+R)',
        'Rip {n} selected tracks (Ctrl+R)',
        selected_tracks,
    ).format(n=selected_tracks)
    return RipButtonState('rip', True, False, tip)
