# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared native Adw.AlertDialog confirmation helper."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import gi

gi.require_version('Adw', '1')

from gi.repository import Adw

AlertResponse = tuple[str, str]
AlertCallback = Callable[[Adw.AlertDialog, str], None]


def build_alert_dialog(
    *,
    heading: str,
    body: str,
    responses: Sequence[AlertResponse] = (),
    default_response: str | None = None,
    close_response: str | None = None,
    suggested: str | None = None,
    destructive: str | None = None,
) -> Adw.AlertDialog:
    """Create a native ``Adw.AlertDialog`` with HIG response defaults."""
    dialog = Adw.AlertDialog(heading=heading, body=body)
    add_alert_responses(
        dialog,
        responses,
        default_response=default_response,
        close_response=close_response,
        suggested=suggested,
        destructive=destructive,
    )
    return dialog


def add_alert_responses(
    dialog: Adw.AlertDialog,
    responses: Sequence[AlertResponse],
    *,
    default_response: str | None = None,
    close_response: str | None = None,
    suggested: str | None = None,
    destructive: str | None = None,
) -> None:
    """Add responses and appearance / default / close choices to *dialog*."""
    for response_id, label in responses:
        dialog.add_response(response_id, label)
    if destructive:
        dialog.set_response_appearance(destructive, Adw.ResponseAppearance.DESTRUCTIVE)
    if suggested:
        dialog.set_response_appearance(suggested, Adw.ResponseAppearance.SUGGESTED)
    if default_response:
        dialog.set_default_response(default_response)
    if close_response:
        dialog.set_close_response(close_response)


def present_alert_dialog(
    parent: Any,
    dialog: Adw.AlertDialog,
    on_response: AlertCallback | None = None,
) -> Adw.AlertDialog:
    """Connect an optional response handler and present *dialog*."""
    if on_response is not None:
        dialog.connect('response', on_response)
    dialog.present(parent)
    return dialog


def present_confirm_dialog(
    parent: Any,
    *,
    heading: str,
    body: str,
    responses: Sequence[AlertResponse],
    default_response: str,
    close_response: str,
    on_response: AlertCallback | None = None,
    suggested: str | None = None,
    destructive: str | None = None,
) -> Adw.AlertDialog:
    """Build and present a confirmation ``Adw.AlertDialog``."""
    dialog = build_alert_dialog(
        heading=heading,
        body=body,
        responses=responses,
        default_response=default_response,
        close_response=close_response,
        suggested=suggested,
        destructive=destructive,
    )
    return present_alert_dialog(parent, dialog, on_response)
