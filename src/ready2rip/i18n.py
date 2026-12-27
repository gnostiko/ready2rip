# SPDX-License-Identifier: GPL-3.0-or-later
"""Gettext helpers for Ready2Rip.

``init_i18n()`` binds both the C library catalog (GTK) and Python's gettext
module. When the app is run uninstalled, a missing locale directory is safe:
lookups return the original English strings.
"""

from __future__ import annotations

import gettext
import locale
import os
from contextlib import suppress
from pathlib import Path

from ready2rip import config

_ = gettext.gettext
ngettext = gettext.ngettext


def N_(message: str) -> str:
    """Mark *message* for extraction without translating it yet."""
    return message


def C_(context: str, message: str) -> str:
    """Translate *message* with a short disambiguating *context*."""
    return gettext.pgettext(context, message)


def _resolve_localedir() -> str:
    """Locale directory for catalogs, including uninstalled checkouts."""
    override = (os.environ.get('READY2RIP_LOCALEDIR') or '').strip()
    if override:
        return override
    raw = (getattr(config, 'LOCALEDIR', '') or '').strip()
    if raw and not (raw.startswith('@') and raw.endswith('@')):
        return raw
    # Source tree: po/ is not compiled, so this path simply yields English.
    return str(Path(__file__).resolve().parent / 'locale')


def init_i18n() -> None:
    """Bind the Ready2Rip translation catalog for GTK and Python."""
    package = (getattr(config, 'GETTEXT_PACKAGE', '') or 'ready2rip').strip() or 'ready2rip'
    localedir = _resolve_localedir()
    try:
        locale.setlocale(locale.LC_ALL, '')
    except locale.Error:
        pass
    _bind_locale_catalog(package, localedir)
    gettext.bindtextdomain(package, localedir)
    gettext.textdomain(package)


def _bind_locale_catalog(package: str, localedir: str) -> None:
    """Bind the C library catalog used by GTK templates, when available."""
    bindings = (
        ('bindtextdomain', (package, localedir)),
        ('textdomain', (package,)),
        ('bind_textdomain_codeset', (package, 'UTF-8')),
    )
    for name, args in bindings:
        func = getattr(locale, name, None)
        if callable(func):
            with suppress(Exception):
                func(*args)
