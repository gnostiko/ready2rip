# SPDX-License-Identifier: GPL-3.0-or-later
"""Small widget helpers."""

from __future__ import annotations

import gi

gi.require_version('Adw', '1')
from gi.repository import Adw


def loading_spinner(**kwargs) -> Adw.Spinner:
    """Adw.Spinner used for in-progress states."""
    return Adw.Spinner(**kwargs)
