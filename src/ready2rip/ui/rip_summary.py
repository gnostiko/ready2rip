# SPDX-License-Identifier: GPL-3.0-or-later
"""Compact post-rip summary dialog."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk

from ready2rip.i18n import _
from ready2rip.rip.finish import (
    format_elapsed,
    issue_track_lines,
    summary_result_text,
)


def present_rip_summary(
    parent: Gtk.Window | Gtk.Widget,
    *,
    outcome: str,
    album_title: str,
    track_count: int,
    issue_tracks: list[int],
    elapsed_s: float,
    album=None,
    folder: str | None,
    open_folder: Callable[[str], None],
) -> Adw.AlertDialog:
    """Show album, result, elapsed time, and Open Folder / Done."""
    result_text = summary_result_text(
        outcome, track_count=track_count, issue_count=len(issue_tracks)
    )
    dialog = Adw.AlertDialog(
        heading=_('Rip Complete') if outcome != 'warnings' else _('Rip Finished with Warnings'),
        body=(f'{album_title or _("Audio CD")}\n{result_text} · {format_elapsed(elapsed_s)}'),
    )

    if outcome == 'warnings' and issue_tracks:
        group = Adw.PreferencesGroup(title=_('Tracks with Issues'))
        for line in issue_track_lines(issue_tracks, album):
            group.add(Adw.ActionRow(title=line, use_markup=False))
        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            propagate_natural_height=True,
            max_content_height=220,
        )
        scrolled.set_child(group)
        dialog.set_extra_child(scrolled)

    dialog.add_response('done', _('Done'))
    dialog.set_close_response('done')
    if folder:
        dialog.add_response('open', _('Open Folder'))
        dialog.set_response_appearance('open', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('open')

        def on_response(_dlg: Adw.AlertDialog, response: str) -> None:
            if response == 'open':
                open_folder(folder)

        dialog.connect('response', on_response)
    else:
        dialog.set_default_response('done')

    dialog.present(parent)
    return dialog
