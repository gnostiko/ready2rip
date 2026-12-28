# SPDX-License-Identifier: GPL-3.0-or-later
"""Compact post-rip summary dialog."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk

from ready2rip.i18n import _, ngettext
from ready2rip.rip.finish import format_elapsed, summary_result_text
from ready2rip.rip.outcome import (
    STATUS_ACCURATERIP,
    STATUS_BURST,
    STATUS_FAILED,
    STATUS_RECOVERED,
    STATUS_SECURE,
    STATUS_UNVERIFIED,
)
from ready2rip.ui.dialogs import add_alert_responses, build_alert_dialog, present_alert_dialog

_ATTENTION_CATEGORIES = frozenset({STATUS_FAILED, STATUS_BURST, STATUS_UNVERIFIED})
_WARNING_CATEGORIES = frozenset({STATUS_RECOVERED, STATUS_BURST, STATUS_UNVERIFIED})
_SUCCESS_CATEGORIES = frozenset({STATUS_ACCURATERIP, STATUS_SECURE})


def _track_title(album, number: int) -> str:
    if album is None:
        return ''
    for track in getattr(album, 'tracks', None) or []:
        if int(getattr(track, 'number', 0) or 0) == int(number):
            return (getattr(track, 'title', None) or '').strip()
    return ''


def _status_css_class(category: str, *, has_issue: bool = False) -> str:
    if category == STATUS_FAILED:
        return 'error'
    if category in _WARNING_CATEGORIES or has_issue:
        return 'warning'
    if category in _SUCCESS_CATEGORIES:
        return 'success'
    return 'dim-label'


def _needs_attention(status, issues: set[int]) -> bool:
    category = getattr(status, 'category', '')
    if category in _ATTENTION_CATEGORIES:
        return True
    if bool(getattr(status, 'truncated', False)) or int(status.number) in issues:
        return True
    return category == STATUS_RECOVERED and bool(getattr(status, 'had_errors', False))


def _failure_text(statuses: list, track_count: int) -> str:
    failed = sum(1 for status in statuses if getattr(status, 'category', '') == STATUS_FAILED)
    if not failed:
        return _('Rip did not finish')
    total = max(int(track_count), len(statuses), failed)
    # Translators: {n} of {total} tracks failed to rip.
    return ngettext(
        '{n} of {total} track failed',
        '{n} of {total} tracks failed',
        total,
    ).format(n=failed, total=total)


def _attention_row(
    album,
    number: int,
    *,
    label: str,
    css_class: str,
    subtitle: str = '',
) -> Adw.ActionRow:
    # Translators: {n} is the track number.
    title = _track_title(album, number) or _('Track {n}').format(n=number)
    row = Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False)
    prefix = Gtk.Label(label=f'{number:02d}', valign=Gtk.Align.CENTER, xalign=0.5)
    prefix.add_css_class('dim-label')
    prefix.add_css_class('numeric')
    row.add_prefix(prefix)
    suffix = Gtk.Label(label=label, valign=Gtk.Align.CENTER)
    suffix.add_css_class('caption')
    suffix.add_css_class(css_class)
    row.add_suffix(suffix)
    return row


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
    track_statuses=None,
    retry_label: str | None = None,
    on_retry: Callable[[], None] | None = None,
) -> Adw.AlertDialog:
    """Show album, result, elapsed time, tracks needing attention, and actions."""
    statuses = list(track_statuses or [])
    if outcome == 'failed':
        result_text = _failure_text(statuses, track_count)
        heading = _('Rip Failed')
    else:
        result_text = summary_result_text(
            outcome, track_count=track_count, issue_count=len(issue_tracks)
        )
        heading = _('Rip Complete') if outcome != 'warnings' else _('Rip Finished with Warnings')
    dialog = build_alert_dialog(
        heading=heading,
        body=(f'{album_title or _("Audio CD")}\n{result_text} · {format_elapsed(elapsed_s)}'),
    )

    issues = {int(number) for number in issue_tracks or [] if int(number) > 0}
    by_number = {int(status.number): status for status in statuses}
    attention = sorted(
        {number for number, status in by_number.items() if _needs_attention(status, issues)}
        | issues
    )
    if attention:
        listbox = Gtk.ListBox(
            selection_mode=Gtk.SelectionMode.NONE,
            valign=Gtk.Align.START,
            margin_top=1,
            margin_bottom=1,
            margin_start=1,
            margin_end=1,
        )
        listbox.add_css_class('boxed-list')
        for number in attention:
            status = by_number.get(number)
            if status is None:
                listbox.append(
                    _attention_row(album, number, label=_('Read issues'), css_class='warning')
                )
                continue
            category = getattr(status, 'category', '')
            truncated = bool(getattr(status, 'truncated', False))
            has_issue = number in issues
            subtitle = ''
            if truncated:
                subtitle = _('Recovery truncated')
            elif has_issue and category != STATUS_FAILED:
                subtitle = _('Read issues')
            listbox.append(
                _attention_row(
                    album,
                    number,
                    label=status.label,
                    css_class=_status_css_class(category, has_issue=has_issue or truncated),
                    subtitle=subtitle,
                )
            )
        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            propagate_natural_height=True,
            max_content_height=220,
        )
        scrolled.set_child(listbox)
        dialog.set_extra_child(scrolled)

    add_alert_responses(
        dialog,
        (('done', _('Done')),),
        close_response='done',
    )
    if retry_label and on_retry is not None:
        add_alert_responses(
            dialog,
            (('retry', retry_label),),
            default_response='retry',
            suggested='retry',
        )
    if folder:
        add_alert_responses(
            dialog,
            (('open', _('Open Folder')),),
            default_response=None if (retry_label and on_retry is not None) else 'open',
            suggested=None if (retry_label and on_retry is not None) else 'open',
        )

    def on_response(_dlg: Adw.AlertDialog, response: str) -> None:
        if response == 'open' and folder:
            open_folder(folder)
        elif response == 'retry' and on_retry is not None:
            on_retry()

    if not (folder or (retry_label and on_retry is not None)):
        dialog.set_default_response('done')

    return present_alert_dialog(
        parent,
        dialog,
        on_response if folder or (retry_label and on_retry is not None) else None,
    )
