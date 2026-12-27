# SPDX-License-Identifier: GPL-3.0-or-later
"""Import namespace for Ready2RipWindow mixin modules.

Mixin modules import names explicitly from this hub.
"""

from __future__ import annotations

import logging
import time

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gio, GLib, Gtk

from ready2rip.accuraterip import AccurateRipConfidence
from ready2rip.artwork.fetch import (
    ArtworkFetcher,
    ArtworkSourceOptions,
    apply_artwork_to_picture,
)
from ready2rip.disc.cdmeta import enrich_album_from_disc
from ready2rip.disc.discid_util import identifiers_from_disc
from ready2rip.disc.drive_status import (
    DriveTrayState,
    eject_drive,
    empty_tray_copy,
    query_drive_status,
)
from ready2rip.disc.probe import probe_disc
from ready2rip.drive_setup import needs_drive_setup
from ready2rip.icons import apply_icon
from ready2rip.metadata.album_edit import gap_fill_album
from ready2rip.metadata.lyrics import LYRICS_KIND_LABELS, lyrics_kind, lyrics_view
from ready2rip.metadata.providers import LookupCancelled
from ready2rip.metadata.release_search import (
    ReleaseSearchClient,
    SearchError,
    disc_match_pool,
    disc_track_lengths_s,
    prefill_text,
)
from ready2rip.paths import track_meta_for
from ready2rip.rip.engine import RipEngine, RipResult, RipState
from ready2rip.settings import normalize_existing_files_policy
from ready2rip.setup_dialog import DriveSetupDialog
from ready2rip.ui.choose_release import ChooseReleaseDialog
from ready2rip.ui.find_release import FindReleaseDialog
from ready2rip.ui.header_state import rip_button_state
from ready2rip.ui.toasts import make_toast
from ready2rip.window_styles import progress_value_text

log = logging.getLogger(__name__)

__all__ = [
    'LYRICS_KIND_LABELS',
    'AccurateRipConfidence',
    'Adw',
    'ArtworkFetcher',
    'ArtworkSourceOptions',
    'ChooseReleaseDialog',
    'DriveSetupDialog',
    'DriveTrayState',
    'FindReleaseDialog',
    'GLib',
    'Gio',
    'Gtk',
    'LookupCancelled',
    'ReleaseSearchClient',
    'RipEngine',
    'RipResult',
    'RipState',
    'SearchError',
    'apply_artwork_to_picture',
    'apply_icon',
    'disc_match_pool',
    'disc_track_lengths_s',
    'eject_drive',
    'empty_tray_copy',
    'enrich_album_from_disc',
    'gap_fill_album',
    'gi',
    'identifiers_from_disc',
    'log',
    'logging',
    'lyrics_kind',
    'lyrics_view',
    'make_toast',
    'needs_drive_setup',
    'normalize_existing_files_policy',
    'prefill_text',
    'probe_disc',
    'progress_value_text',
    'query_drive_status',
    'rip_button_state',
    'time',
    'track_meta_for',
]
