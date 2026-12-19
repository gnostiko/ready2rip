# SPDX-License-Identifier: GPL-3.0-or-later
"""Main application window."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from ready2rip import config
from ready2rip.artwork.fetch import (
    ArtworkImage,
    apply_artwork_to_picture,
    blank_cover_texture,
    rescale_cover_paintable,
    widget_scale_factor,
)
from ready2rip.disc.discid_util import DiscIdentifiers
from ready2rip.disc.drive_status import (
    DriveStatus,
    DriveTrayState,
)
from ready2rip.disc.probe import DiscInfo
from ready2rip.icons import apply_icon
from ready2rip.metadata.album_edit import mark_album_edited, set_album_artist, set_track_credits
from ready2rip.metadata.cache import MetadataCache
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.paths import (
    track_meta_for,
)
from ready2rip.rip.engine import RipEngine, RipProgress
from ready2rip.settings import SettingsStore
from ready2rip.tags.artists import normalize_artists
from ready2rip.ui.adaptive import (
    COMPACT_CONDITION,
    LAYOUT_NARROW,
    LAYOUT_WIDE,
    NARROW_CONDITION,
    TIGHT_CONDITION,
)
from ready2rip.ui.async_util import run_in_background
from ready2rip.ui.cover_layout import (
    cover_edge,
    cover_frame_halign,
    distribute_extra_height,
    fitted_cover_size,
    matched_cover_edge,
)
from ready2rip.ui.cover_menu import cover_menu_model
from ready2rip.ui.prefs_controller import PreferencesController
from ready2rip.ui.toasts import make_toast
from ready2rip.ui.window_drive import DriveMonitorMixin
from ready2rip.ui.window_metadata import MetadataActionsMixin
from ready2rip.ui.window_rip import RipActionsMixin
from ready2rip.util import normalize_release_date, parse_disc_field
from ready2rip.window_styles import install_window_styles

log = logging.getLogger(__name__)

_WINDOW_UI = str(Path(__file__).with_name('window.ui'))

_ADW_TEMPLATE_TYPES = (
    'ApplicationWindow',
    'ToolbarView',
    'HeaderBar',
    'WindowTitle',
    'ToastOverlay',
    'StatusPage',
    'Clamp',
    'PreferencesGroup',
    'ActionRow',
    'ComboRow',
    'EntryRow',
    'SpinRow',
    'SwitchRow',
)
_adw_types_ensured = False


def ensure_adw_template_types() -> None:
    """Register Adw widgets used by window.ui for GtkBuilder.

    AppImage / some PyGObject builds skip this until type_ensure runs;
    without it, templates fail with "Invalid object type 'AdwToolbarView'".
    Call after Adw.Application startup — not at import time.
    """
    global _adw_types_ensured
    if _adw_types_ensured:
        return
    Adw.init()
    for name in _ADW_TEMPLATE_TYPES:
        typ = getattr(Adw, name, None)
        if typ is not None:
            GObject.type_ensure(typ)
    _adw_types_ensured = True


@Gtk.Template(filename=_WINDOW_UI)
class Ready2RipWindow(
    RipActionsMixin,
    DriveMonitorMixin,
    MetadataActionsMixin,
    Adw.ApplicationWindow,
):
    __gtype_name__ = 'Ready2RipWindow'

    toast_overlay = Gtk.Template.Child()
    toolbar_view = Gtk.Template.Child()
    window_title = Gtk.Template.Child()
    menu_button = Gtk.Template.Child()
    status_page = Gtk.Template.Child()
    stack = Gtk.Template.Child()
    track_edit_group = Gtk.Template.Child()
    album_edit_group = Gtk.Template.Child()
    release_details_group = Gtk.Template.Child()
    rip_button = Gtk.Template.Child()
    rip_button_stack = Gtk.Template.Child()
    eject_button = Gtk.Template.Child()
    find_release_button = Gtk.Template.Child()
    header_bar = Gtk.Template.Child()
    content_box = Gtk.Template.Child()
    art_album_row = Gtk.Template.Child()
    art_group = Gtk.Template.Child()
    art_cover_row = Gtk.Template.Child()
    cover_frame = Gtk.Template.Child()
    cover_overlay = Gtk.Template.Child()
    cover_picture = Gtk.Template.Child()
    cover_placeholder = Gtk.Template.Child()
    cover_hover = Gtk.Template.Child()
    cover_menu_button = Gtk.Template.Child()
    cover_size_label = Gtk.Template.Child()
    cover_embed_lossy_label = Gtk.Template.Child()
    cover_embed_lossless_label = Gtk.Template.Child()
    rip_revealer = Gtk.Template.Child()
    rip_title_label = Gtk.Template.Child()
    rip_status_label = Gtk.Template.Child()
    rip_progress_bar = Gtk.Template.Child()

    _COVER_SIZE = 280  # first paint only; real size from cover_edge()
    _COVER_SETTLE_MS = 160  # quiet time after a resize before the sharp cover render
    # HIG minimum window size (also required for Adw.Breakpoint).
    _MIN_WIDTH = 360
    _MIN_HEIGHT = 294
    _COVER_PLACEHOLDER_ICON_SIZE = 48

    def __init__(self, store: SettingsStore | None = None, **kwargs) -> None:
        super().__init__(**kwargs)
        self._disc: DiscInfo | None = None
        self._ids: DiscIdentifiers | None = None
        self._album: AlbumMetadata | None = None
        self._track_rows: list[Gtk.Widget] = []
        self._track_checks: dict[int, Gtk.CheckButton] = {}
        self._track_title_entries: dict[int, Gtk.Entry] = {}
        self._track_artist_entries: dict[int, Gtk.Entry] = {}
        self._track_composer_entries: dict[int, Gtk.Entry] = {}
        self._track_title_labels: dict[int, Gtk.Label] = {}
        self._track_artist_labels: dict[int, Gtk.Label] = {}
        self._track_composer_labels: dict[int, Gtk.Label] = {}
        self._track_status_labels: dict[int, Gtk.Image] = {}
        self._track_lyrics_buttons: dict[int, Gtk.MenuButton] = {}
        self._track_lyrics_extras_buttons: dict[int, Gtk.MenuButton] = {}
        self._track_data_rows: dict[int, Gtk.ListBoxRow] = {}
        self._track_title_fields: dict[int, Gtk.Widget] = {}
        self._track_artist_fields: dict[int, Gtk.Widget] = {}
        self._track_composer_fields: dict[int, Gtk.Widget] = {}
        self._track_credit_entries: dict[int, dict[str, Gtk.Entry]] = {}
        self._track_credit_labels: dict[int, dict[str, Gtk.Label]] = {}
        self._show_track_credits = False
        self._tracks_editing = False
        self._track_edit_button: Gtk.Button | None = None
        self._track_select_all: Gtk.CheckButton | None = None
        self._syncing_select_all = False
        self._track_lead_size = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self._track_extras_size = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self._track_status_size = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self._track_dur_size = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self._track_lyrics_size = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self._track_lyrics_header: Gtk.Widget | None = None
        self._track_field_grids: list = []
        self._track_header_fields = None
        self._track_status_header: Gtk.Widget | None = None
        self._track_compact = False
        self._track_tight = False
        self._active_size_classes: set[str] = set()
        self._art_layout_view = None
        self._album_field_rows: list[Gtk.Widget] = []
        self._album_title_row: Adw.EntryRow | None = None
        self._album_artist_row: Adw.EntryRow | None = None
        self._album_date_row: Adw.EntryRow | None = None
        self._album_genre_row: Adw.EntryRow | None = None
        self._release_details = None  # ui.release_details.ReleaseDetails
        self._album_disc_row: Adw.EntryRow | None = None
        self._track_credit_expanders: dict[int, Gtk.ToggleButton] = {}
        self._track_credit_revealers: dict[int, Gtk.Revealer] = {}
        self._track_header_suffix: Gtk.Widget | None = None
        self._lookup_generation = 0
        self._looking_up = False
        self._lookup_client = None
        # Disc ID / TOC matches for the loaded disc (None = not looked up yet).
        self._disc_release_candidates = None
        self._find_release_dialog = None
        self._release_picker = None  # ui.choose_release.ChooseReleaseDialog
        self._lookup_toast: Adw.Toast | None = None
        self._setup_dialog_open = False
        self._pending_rip_after_setup = False
        self._pending_auto_lookup = False
        self._artwork: ArtworkImage | None = None
        self._artwork_embed: ArtworkImage | None = None  # lossy embed size
        self._artwork_embed_lossless: ArtworkImage | None = None
        # Last AccurateRip results for this disc (persisted in metadata cache).
        self._accuraterip_results: list = []
        self._accuraterip_offset: int | None = None
        # Mid-rip Verify icons (AR and/or local); may include synthetic local marks.
        self._verify_display: dict = {}
        self._art_generation = 0
        self._lyrics_generation = 0
        self._ripping = False
        self._rip_engine: RipEngine | None = None
        self._rip_started_at = 0.0
        self._cancel_rip_dialog: Adw.AlertDialog | None = None
        self._suppress_meta_write = False
        self._meta_cache = MetadataCache()
        self._cache_save_id: int | None = None
        self._progress_hide_id: int | None = None
        self._bottom_bar_hide_id: int | None = None
        self._banner_release_id: int | None = None
        self._banner_reset_id: int | None = None
        self._auto_eject_id: int | None = None
        self._auto_rip_id: int | None = None
        self._drive_status: DriveStatus | None = None
        self._last_tray_state: DriveTrayState | None = None
        # Disc identity last auto-ripped / loaded (avoid re-ripping same media).
        self._auto_rip_disc_key: str | None = None
        self._auto_rip_pending = False
        self._poll_id: int | None = None
        # Drop stale background probe results when a newer probe starts.
        self._probe_generation = 0
        self._probe_in_flight = False
        self._poll_generation = 0
        self._poll_in_flight = False
        self._pending_progress: RipProgress | None = None
        # Verify icons coalesce separately so banner progress cannot drop them.
        self._pending_verify: dict = {}
        self._progress_idle_id: int | None = None
        self._progress_queue_lock = threading.Lock()
        self._banner_shown = 0.0
        self._banner_target = 0.0
        self._banner_css_frac = -1.0
        self._banner_tick_id: int | None = None
        self._banner_last_us = 0
        self._banner_hold = False
        self._cover_fit_id: int | None = None
        self._cover_settle_id: int | None = None
        self._cover_crisp_size: int | None = None
        self._cover_edge_cache_key: tuple | None = None
        self._cover_edge_cached: int | None = None
        self._art_stacked = False
        self.store = store if store is not None else SettingsStore()
        self._device = self.store.get().device
        self._restore_window_state()

        self._settings_dialog: Adw.Dialog | None = None
        # Preferences pages: Ripping / Output / Metadata
        self.verify_group = Adw.PreferencesGroup(title='Verify')
        self.extras_group = Adw.PreferencesGroup(title='Extras')
        self.automation_group = Adw.PreferencesGroup(title='Automation')
        self.destination_group = Adw.PreferencesGroup(title='Destination')
        self.format_group = Adw.PreferencesGroup(title='Format')
        self.folder_naming_group = Adw.PreferencesGroup(title='Album Folder')
        self.filename_naming_group = Adw.PreferencesGroup(title='Track Filename')
        self.device_group = Adw.PreferencesGroup(title='Device')
        self.lookup_group = Adw.PreferencesGroup(title='Lookup')
        self.artwork_group = Adw.PreferencesGroup(title='Artwork')
        self.lyrics_group = Adw.PreferencesGroup(title='Lyrics')
        self.tags_group = Adw.PreferencesGroup(title='Tags')
        self.prefs = PreferencesController(self)

        self._setup_window_actions()
        self._setup_header_icons()
        self._setup_settings_dialog()
        self._setup_cover_widget()
        self._setup_progress_styles()
        self.prefs.build()
        self._build_album_edit_rows()
        self._build_release_details()
        # Title the Tracks group early so the disc page is ready before a disc loads.
        self.track_edit_group.set_title('Tracks')
        self.connect('close-request', self._on_close_request)
        # Do not touch the optical drive during construction — cdparanoia / ioctl
        # can block for tens of seconds and makes AppImage / cold start feel stuck.
        # Defer probe + drive panel until the window is shown.
        # Set the final startup status text now so the first frame matches
        # _deferred_startup (avoids a title/description length jump).
        device = self._current_device()
        self.status_page.set_title('Looking for a Disc')
        self.status_page.set_description(f'Looking for an audio CD on {device}…')
        self.connect('notify::is-active', self._on_is_active_changed)
        GLib.idle_add(self._deferred_startup)

    def _current_device(self) -> str:
        """Configured optical device (settings → last used → ``/dev/sr0``)."""
        return self.store.get().device or self._device or '/dev/sr0'

    @property
    def current_device(self) -> str:
        """Configured optical device path for Preferences and probes."""
        return self._current_device()

    def set_device(self, device: str) -> None:
        """Remember the last-used optical device path."""
        self._device = device

    @property
    def artwork(self):
        """Current cover image, if any."""
        return self._artwork

    @property
    def artwork_embed(self):
        """Lossy/portable embed cover, if prepared."""
        return self._artwork_embed

    @property
    def artwork_embed_lossless(self):
        """Lossless/archive embed cover, if prepared."""
        return self._artwork_embed_lossless

    def toast(self, title: str, timeout: int = 3) -> None:
        """Show a transient bottom toast."""
        self._toast(title, timeout=timeout)

    def sync_copy_image_ui(self) -> None:
        """Dim track selection and Portable Copy when Copy Image is on."""
        self._sync_copy_image_ui()

    def refresh_disc(self, *, from_monitor: bool = False) -> None:
        """Kick off a background disc probe."""
        self._refresh_disc(from_monitor=from_monitor)

    def update_overread_row(self) -> None:
        """Refresh Drive → Overread from stored probe + sample offset."""
        self._update_overread_row()

    def schedule_overread_probe(self) -> None:
        """Background MMC overread probe after offset save."""
        self._schedule_overread_probe()

    def refresh_lyrics_indicators(self) -> None:
        """Show lyrics buttons only on tracks that have lyrics."""
        self._refresh_lyrics_indicators()

    def clear_auto_rip_pending(self) -> None:
        """Drop a queued auto-rip after the user turns Auto-rip off."""
        self._auto_rip_pending = False

    def maybe_refetch_artwork(self) -> None:
        """Re-query covers when artwork sources change."""
        self._maybe_refetch_artwork()

    def prepare_embed_artwork(self) -> None:
        """Resize the current cover for embed preview sizes."""
        self._prepare_embed_artwork()

    def update_cover_size_label(self) -> None:
        """Refresh the cover size labels under the artwork frame."""
        self._update_cover_size_label()

    def rebuild_tracks_preserving_selection(self) -> None:
        """Rebuild track rows after tag-detail changes, keeping check state."""
        if self._disc is None:
            return
        selected = {num: check.get_active() for num, check in self._track_checks.items()}
        self._rebuild_track_list(self._disc)
        for num, was in selected.items():
            if num in self._track_checks:
                self._track_checks[num].set_active(was)

    def start_lyrics_fetch_if_ready(self) -> None:
        """Fetch lyrics when an album with useful metadata is loaded."""
        album = self._album
        if album is not None and self._meta_cache.has_useful_metadata(album):
            self._start_lyrics_fetch(album)

    def start_artwork_fetch_if_missing(self) -> None:
        """Fetch artwork when an album is loaded and no cover is present."""
        if self._album is not None and self._artwork is None:
            self._start_artwork_fetch(self._album)

    def _deferred_startup(self) -> bool:
        """Run after the first UI frame so the window appears immediately."""
        device = self._current_device()
        self._device = device
        # Album EntryRows must not open in edit mode on launch.
        self._clear_window_focus()
        self._start_async_probe(device, reason='startup')
        return GLib.SOURCE_REMOVE

    def _clear_window_focus(self) -> bool:
        """Drop keyboard focus so Adw.EntryRow does not look like it is editing."""
        self.set_focus(None)
        return GLib.SOURCE_REMOVE

    def _defer_clear_window_focus(self) -> None:
        GLib.idle_add(self._clear_window_focus)

    def _setup_window_actions(self) -> None:
        """Window actions used by the header bar and keyboard shortcuts."""
        for name, handler in (
            ('rip', self._on_rip_clicked),
            ('eject', self._on_eject_clicked),
            ('close', lambda *_: self.close()),
            ('preferences', self._on_preferences),
            ('find-release', self._on_find_release),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', handler)
            self.add_action(action)

        app = self.get_application()
        if app is not None and hasattr(app, 'build_primary_menu'):
            self.menu_button.set_menu_model(app.build_primary_menu())
        if hasattr(self.menu_button, 'set_primary'):
            self.menu_button.set_primary(True)
        self._set_action_enabled('rip', False)
        self._set_action_enabled('find-release', False)

    def _setup_header_icons(self) -> None:
        """Resolve symbolic icons against the active theme (with fallbacks)."""
        display = self.get_display()
        apply_icon(self.menu_button, 'open-menu-symbolic', display=display)
        apply_icon(self.eject_button, 'media-eject-symbolic', display=display)
        apply_icon(self.find_release_button, 'system-search-symbolic', display=display)
        # Empty-state status page is text-only (no disc icon), same as tray-open.
        self.status_page.set_icon_name(None)
        apply_icon(self.cover_placeholder, 'folder-music-symbolic', display=display)

    def _on_close_request(self, *_args) -> bool:
        self._save_window_state()
        menu = getattr(self, '_cover_context_menu', None)
        if menu is not None and menu.get_parent() is not None:
            menu.unparent()
        if self._ripping and self._rip_engine is not None:
            self._rip_engine.cancel()
        if self._banner_tick_id is not None:
            self.remove_tick_callback(self._banner_tick_id)
            self._banner_tick_id = None
        return False

    def _setup_settings_dialog(self) -> None:
        """Preferences dialog: Ripping, Output and Metadata pages."""
        pages: list[tuple[str, str, tuple[Adw.PreferencesGroup, ...]]] = [
            (
                'Ripping',
                'media-optical-symbolic',
                (
                    self.device_group,
                    self.verify_group,
                    self.extras_group,
                    self.automation_group,
                ),
            ),
            (
                'Output',
                'document-properties-symbolic',
                (
                    self.destination_group,
                    self.format_group,
                    self.folder_naming_group,
                    self.filename_naming_group,
                ),
            ),
            (
                'Metadata',
                'audio-x-generic-symbolic',
                (
                    self.lookup_group,
                    self.artwork_group,
                    self.lyrics_group,
                    self.tags_group,
                ),
            ),
        ]

        # Adw.PreferencesDialog (libadwaita 1.5+): one page per tab with its own
        # scrolling, a header view switcher that becomes a bottom bar when narrow,
        # and search across every row title and subtitle.
        dialog = Adw.PreferencesDialog()
        dialog.set_title('Preferences')
        dialog.set_search_enabled(True)
        dialog.set_content_height(700)
        for title, icon, groups in pages:
            page = Adw.PreferencesPage(title=title, icon_name=icon)
            page.set_name(title.lower())
            for group in groups:
                page.add(group)
            dialog.add(page)
        self._settings_dialog = dialog

    def _on_preferences(self, *_args) -> None:
        if self._settings_dialog is None:
            self._setup_settings_dialog()
        assert self._settings_dialog is not None
        self.sync_options_from_store()
        self._settings_dialog.present(self)

    def _setup_cover_widget(self) -> None:
        """Cover beside Album; the frame follows the image aspect ratio."""
        self._cover_display_size = self._COVER_SIZE
        for widget in (self.cover_overlay, self.cover_picture):
            widget.set_hexpand(True)
            widget.set_vexpand(True)
        self.cover_frame.set_hexpand(False)
        self.cover_frame.set_vexpand(False)
        self.cover_frame.set_valign(Gtk.Align.START)
        self._sync_cover_frame_align()
        # Rounded .card corners must clip the artwork too (GTK clips children to
        # the rounded border box when overflow is hidden).
        self.cover_frame.set_overflow(Gtk.Overflow.HIDDEN)
        self._apply_cover_display_size(self._COVER_SIZE)

        self.cover_picture.set_content_fit(Gtk.ContentFit.FILL)
        if hasattr(self.cover_picture, 'set_can_shrink'):
            self.cover_picture.set_can_shrink(True)

        self._cover_pointer_inside = False
        self._set_cover_actions_visible(False)
        self._setup_cover_menu()
        self._show_placeholder_cover()
        self._sync_cover_action_sensitivity()

        # The size/embed captions are extra information, so hovering may reveal
        # them; every action lives in the always-visible Edit Cover menu.
        motion = Gtk.EventControllerMotion()
        motion.connect('enter', self._on_cover_pointer_enter)
        motion.connect('leave', self._on_cover_pointer_leave)
        self.cover_frame.add_controller(motion)
        focus = Gtk.EventControllerFocus()
        focus.connect('enter', self._on_cover_focus_enter)
        focus.connect('leave', self._on_cover_focus_leave)
        self.cover_frame.add_controller(focus)

        self._setup_art_breakpoint()
        # Re-fit when the window is resized, (un)maximized, or the disc page is
        # shown; wide layout matches the Album list height (see _cover_edge_for_window).
        for prop in ('default-width', 'default-height', 'maximized', 'fullscreened'):
            self.connect(f'notify::{prop}', self._on_art_album_geometry)
        self.album_edit_group.connect('map', self._on_art_album_geometry)
        # Text scale changes the Album row heights, so the cover re-fits too.
        Gtk.Settings.get_default().connect('notify::gtk-xft-dpi', self._on_art_album_geometry)
        self.stack.connect('notify::visible-child', self._on_stack_visible_child)

    def _setup_art_breakpoint(self) -> None:
        """Wide / narrow / compact / tight size classes via Adw.Breakpoint (libadwaita ≥ 1.4).

        HIG "Scaling & Adaptiveness": support down to 360×294 and switch layouts
        with breakpoints. Breakpoints need an explicit minimum size request.
        """
        self.set_size_request(self._MIN_WIDTH, self._MIN_HEIGHT)
        self._track_compact = False
        self._track_tight = False
        self._active_size_classes = set()
        self._art_layout_view = self._build_art_layout_view()
        if not (hasattr(self, 'add_breakpoint') and hasattr(Adw, 'Breakpoint')):
            return
        for name, condition_text in (
            ('narrow', NARROW_CONDITION),
            ('compact', COMPACT_CONDITION),
            ('tight', TIGHT_CONDITION),
        ):
            compact = name != 'narrow'
            try:
                condition = Adw.BreakpointCondition.parse(condition_text)
            except Exception:
                log.debug('Main window breakpoint unavailable', exc_info=True)
                return
            breakpoint = Adw.Breakpoint.new(condition)
            view = self._art_layout_view
            if view is not None:
                # Declarative: the breakpoint setter swaps the AdwMultiLayoutView layout.
                breakpoint.add_setter(view, 'layout-name', LAYOUT_NARROW)
            if compact and self.header_bar.find_property('show-title') is not None:
                # 360 px: the title would push the window controls off-screen.
                breakpoint.add_setter(self.header_bar, 'show-title', False)
            if compact:
                # Eject and Find Release stay on the menu (Ctrl+E / Ctrl+F);
                # hiding them frees room at 360 px when window controls show.
                breakpoint.add_setter(self.eject_button, 'visible', False)
                breakpoint.add_setter(self.find_release_button, 'visible', False)
            breakpoint.connect('apply', self._on_size_class_changed, True, name)
            breakpoint.connect('unapply', self._on_size_class_changed, False, name)
            self.add_breakpoint(breakpoint)

    def _build_art_layout_view(self):
        """Artwork + Album in an AdwMultiLayoutView (libadwaita ≥ 1.6), else None.

        Two layouts share the same children through slots: *wide* puts Artwork
        beside Album, *narrow* stacks it centered above. 18 px is the Adwaita
        spacing between adjacent groups.
        """
        if not hasattr(Adw, 'MultiLayoutView'):
            self._attach_art_album_grid(stacked=False)
            return None
        grid = self.art_album_row
        for child in (self.art_group, self.album_edit_group):
            if child.get_parent() is grid:
                grid.remove(child)
        view = Adw.MultiLayoutView()
        view.set_hexpand(True)
        for name, orientation in (
            (LAYOUT_WIDE, Gtk.Orientation.HORIZONTAL),
            (LAYOUT_NARROW, Gtk.Orientation.VERTICAL),
        ):
            box = Gtk.Box(orientation=orientation, spacing=18)
            box.set_valign(Gtk.Align.START)
            for slot_id in ('art', 'album'):
                slot = Adw.LayoutSlot.new(slot_id)
                if slot_id == 'album':
                    slot.set_hexpand(True)
                box.append(slot)
            layout = Adw.Layout.new(box)
            layout.set_name(name)
            view.add_layout(layout)
        self.art_group.set_hexpand(False)
        self.art_group.set_halign(Gtk.Align.START)
        self.art_group.set_valign(Gtk.Align.START)
        self.album_edit_group.set_hexpand(True)
        self.album_edit_group.set_halign(Gtk.Align.FILL)
        view.set_child('art', self.art_group)
        view.set_child('album', self.album_edit_group)
        view.set_layout_name(LAYOUT_WIDE)
        view.connect('notify::layout-name', self._on_art_layout_changed)
        grid.attach(view, 0, 0, 1, 1)
        return view

    def _attach_art_album_grid(self, *, stacked: bool = False) -> None:
        """Artwork beside Album (wide) or centered above it (narrow)."""
        self._art_stacked = stacked
        grid = self.art_album_row
        art = self.art_group
        album = self.album_edit_group
        if art.get_parent() is grid:
            grid.remove(art)
        if album.get_parent() is grid:
            grid.remove(album)
        # Non-homogeneous: art column tracks the square cover; Album fills rest.
        # 18px is Adwaita's medium spacing between adjacent preference groups.
        grid.set_column_homogeneous(False)
        grid.set_column_spacing(18)
        art.set_hexpand(False)
        art.set_halign(Gtk.Align.CENTER if stacked else Gtk.Align.START)
        album.set_hexpand(True)
        album.set_halign(Gtk.Align.FILL)
        grid.set_row_spacing(18 if stacked else 0)
        grid.attach(art, 0, 0, 1, 1)
        if stacked:
            grid.attach(album, 0, 1, 1, 1)
        else:
            grid.attach(album, 1, 0, 1, 1)
        self._on_art_album_geometry()

    def _on_art_layout_changed(self, view, *_args) -> None:
        self._art_stacked = view.get_layout_name() == LAYOUT_NARROW
        # Centered above Album when stacked; flush with Album when side by side.
        self.art_group.set_halign(Gtk.Align.CENTER if self._art_stacked else Gtk.Align.START)
        self._sync_cover_frame_align()
        self._on_art_album_geometry()

    def _on_size_class_changed(self, _bp, applied: bool, name: str) -> None:
        # Keyed by breakpoint, so the result does not depend on whether the old
        # class unapplies before the new one applies.
        if applied:
            self._active_size_classes.add(name)
        else:
            self._active_size_classes.discard(name)
        if self._art_layout_view is None:
            # libadwaita 1.4–1.5: no MultiLayoutView, re-attach grid cells.
            self._attach_art_album_grid(stacked=bool(self._active_size_classes))
        compact = bool({'compact', 'tight'} & self._active_size_classes)
        tight = 'tight' in self._active_size_classes
        if compact != self._track_compact or tight != self._track_tight:
            self._track_compact = compact
            self._track_tight = tight
            self._apply_track_layout()

    def _apply_track_layout(self) -> None:
        """Track columns follow width and content (see ui/adaptive.py)."""
        from ready2rip.ui.album_edit import apply_track_column_layout

        apply_track_column_layout(self)

    def _on_stack_visible_child(self, *_args) -> None:
        if self.stack.get_visible_child_name() == 'disc':
            self._on_art_album_geometry()

    def _on_art_album_geometry(self, *_args) -> None:
        """Coalesce re-fits; run after GTK has allocated the new size.

        While the window is being dragged this fires for every size change, so
        it only schedules work: a quick layout fit every 32 ms, and one crisp
        cover render once the size has been still for ``_COVER_SETTLE_MS``.
        """
        if self._cover_settle_id is not None:
            GLib.source_remove(self._cover_settle_id)
        self._cover_settle_id = GLib.timeout_add(self._COVER_SETTLE_MS, self._run_settled_cover_fit)
        if self._cover_fit_id is not None:
            return
        self._cover_fit_id = GLib.timeout_add(32, self._run_fit_cover)

    def _run_fit_cover(self) -> bool:
        """Mid-resize: resize the cover slot; reuse the current texture (GPU-scaled)."""
        self._cover_fit_id = None
        self._fit_cover_to_column(crisp=False)
        return GLib.SOURCE_REMOVE

    def _run_settled_cover_fit(self) -> bool:
        """Resize finished: render the cover once, sharp, at its final size."""
        self._cover_settle_id = None
        self._fit_cover_to_column(crisp=True)
        return GLib.SOURCE_REMOVE

    def _cover_edge_for_window(self) -> int:
        """Square cover edge (public GTK API only).

        Wide: the cover matches the Album list, whose natural height (stock
        Adwaita rows) is the floor; extra width room may grow the cover and the
        rows share it evenly. Height is ignored so bottom-edge resize does not
        shift Artwork / Album. Stacked: from content width only.
        """
        content_w = self.content_box.get_width()
        if content_w <= 0:
            default_w, _h = self.get_default_size()
            content_w = max(0, min(self.get_width() or default_w, 920) - 24)
        stacked = self._art_stacked
        rows = self._visible_album_rows()
        row_sig = tuple(
            (id(row), row.get_visible()) for row in getattr(self, '_album_field_rows', [])
        )
        cache_key = (content_w, stacked, row_sig)
        if cache_key == self._cover_edge_cache_key and self._cover_edge_cached is not None:
            return self._cover_edge_cached

        for row in rows:
            row.set_size_request(-1, -1)
        if stacked or not rows:
            edge = cover_edge(content_w, 0, stacked=stacked)
        else:
            bases = [max(0, row.measure(Gtk.Orientation.VERTICAL, -1)[1]) for row in rows]
            listbox = rows[0].get_parent()
            list_h = listbox.measure(Gtk.Orientation.VERTICAL, -1)[1] if listbox else sum(bases)
            edge = matched_cover_edge(list_h, content_w, 0)
            for row, height in zip(
                rows, distribute_extra_height(bases, edge - list_h), strict=True
            ):
                if height != row.measure(Gtk.Orientation.VERTICAL, -1)[1]:
                    row.set_size_request(-1, height)
        self._cover_edge_cache_key = cache_key
        self._cover_edge_cached = edge
        return edge

    def _visible_album_rows(self) -> list[Gtk.Widget]:
        return [row for row in getattr(self, '_album_field_rows', []) if row.get_visible()]

    def _fit_cover_to_column(self, *, force: bool = False, crisp: bool = True) -> None:
        """Apply the cover size (wide: matched to the Album list height).

        *crisp* False (mid-resize) keeps the current texture and lets the GPU
        scale it; True builds (or reuses from the cache) the exact-size one.
        """
        size = self._cover_edge_for_window()
        prev = getattr(self, '_cover_display_size', None)
        if size == prev and not force and (not crisp or self._cover_crisp_size == size):
            return
        width, height = self._cover_frame_size(size)
        self._apply_cover_display_size(size)
        if not crisp and rescale_cover_paintable(self.cover_picture, width, height):
            self._sync_cover_widgets_to_paintable()
            self._cover_crisp_size = None
            return
        if self._artwork is not None:
            art = self._artwork
            generation = self._art_generation
            apply_artwork_to_picture(
                self.cover_picture,
                art,
                edge=size,
                is_current=lambda: (
                    self._artwork is art
                    and self._art_generation == generation
                    and getattr(self, '_cover_display_size', None) == size
                ),
                on_applied=self._sync_cover_widgets_to_paintable,
            )
        else:
            self._apply_blank_cover_paintable(size)
        self._cover_crisp_size = size

    def _restore_window_state(self) -> None:
        """GNOME pattern: restore last size / maximized state before first map."""
        try:
            width, height, maximized = self.store.load_window_state()
        except Exception:
            log.debug('Could not restore window state', exc_info=True)
            return
        if width > 0 and height > 0:
            self.set_default_size(max(width, self._MIN_WIDTH), max(height, self._MIN_HEIGHT))
        if maximized:
            self.maximize()

    def _save_window_state(self) -> None:
        # get_default_size() is the unmaximized size, which is what we restore.
        width, height = self.get_default_size()
        try:
            self.store.save_window_state(width, height, self.is_maximized())
        except Exception:
            log.debug('Could not save window state', exc_info=True)

    def _cover_frame_size(self, edge: int) -> tuple[int, int]:
        """Widget size of the cover frame inside an *edge*×*edge* slot."""
        art = getattr(self, '_artwork', None)
        if art is None:
            return edge, edge
        return fitted_cover_size(art.width, art.height, edge)

    def _sync_cover_frame_align(self) -> None:
        """Top-align always; center tall covers in the column.

        The Artwork and Album headings already share a top edge, so the
        frame hangs from that edge rather than floating. Tall covers are
        narrower than the slot and are centered horizontally so they do
        not hug the leading edge; the Artwork heading stays start-aligned
        and the column stays *edge* wide. Wide and square covers fill the
        width. When the groups are stacked, the frame is centered like
        the Artwork column itself.
        """
        stacked = bool(getattr(self, '_art_stacked', False))
        edge = int(getattr(self, '_cover_display_size', self._COVER_SIZE) or self._COVER_SIZE)
        requested = self.cover_frame.get_size_request()
        width = requested[0] if requested[0] > 0 else self._cover_frame_size(edge)[0]
        name = cover_frame_halign(stacked=stacked, frame_width=width, edge=edge)
        self.cover_frame.set_halign(Gtk.Align.CENTER if name == 'center' else Gtk.Align.START)
        self.cover_frame.set_valign(Gtk.Align.START)

    def _sync_cover_widgets_to_paintable(self) -> None:
        """Size the frame to the paintable so ContentFit.FILL is not stretched."""
        paintable = self.cover_picture.get_paintable()
        if paintable is None:
            return
        try:
            width = max(1, int(paintable.get_intrinsic_width()))
            height = max(1, int(paintable.get_intrinsic_height()))
        except Exception:
            log.debug('Could not read cover paintable size', exc_info=True)
            return
        for widget in (self.cover_overlay, self.cover_picture, self.cover_frame):
            widget.set_size_request(width, height)
        self._sync_cover_frame_align()

    def _apply_cover_display_size(self, size: int) -> None:
        self._cover_display_size = size
        width, height = self._cover_frame_size(size)
        for widget in (self.cover_overlay, self.cover_picture, self.cover_frame):
            widget.set_size_request(width, height)
        # Column stays the slot width so the Album list does not jump when the
        # frame is narrower than the square (tall covers). The row hugs the
        # frame, so a shorter (wide) cover does not leave an empty card.
        self.art_cover_row.set_size_request(size, -1)
        self.art_group.set_size_request(size, -1)
        self._sync_cover_frame_align()
        icon_px = max(32, min(self._COVER_PLACEHOLDER_ICON_SIZE, min(width, height) // 4))
        self.cover_placeholder.set_pixel_size(icon_px)

    def _apply_blank_cover_paintable(self, size: int) -> None:
        """Hold the cover slot open at *size* when no artwork is loaded."""
        scale = widget_scale_factor(self)
        texture = blank_cover_texture(size, scale=scale)
        if texture is not None:
            self.cover_picture.set_paintable(texture)
        self.cover_picture.set_content_fit(Gtk.ContentFit.FILL)

    def _setup_progress_styles(self) -> None:
        """Install cover / track / progress CSS and wire the rip progress bar."""
        install_window_styles(self.get_display())
        self._apply_banner_fill()

    def _on_is_active_changed(self, *_args) -> None:
        """Drop a stale rip-finished notification when the user focuses the app."""
        if not self.is_active():
            return
        app = self.get_application()
        if app is not None:
            app.withdraw_notification('rip-finished')

    def _setup_cover_menu(self) -> None:
        """Edit Cover menu: osd corner button plus right-click / long-press.

        HIG: actions must not depend on hover (touch has none). One Gio.Menu
        backs both the button and the context popover; the window actions keep
        sensitivity in one place.
        """
        for name, handler in (
            ('cover-search', self._on_search_art_clicked),
            ('cover-choose', self._on_choose_art_clicked),
            ('cover-remove', self._on_clear_art_clicked),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', handler)
            self.add_action(action)
        menu = cover_menu_model()
        apply_icon(self.cover_menu_button, 'document-edit-symbolic', display=self.get_display())
        self.cover_menu_button.set_menu_model(menu)

        self._cover_context_menu = Gtk.PopoverMenu.new_from_model(menu)
        self._cover_context_menu.set_has_arrow(False)
        self._cover_context_menu.set_halign(Gtk.Align.START)
        self._cover_context_menu.set_parent(self.cover_frame)
        click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        click.connect('pressed', self._on_cover_context_pressed)
        self.cover_frame.add_controller(click)
        long_press = Gtk.GestureLongPress()
        long_press.set_touch_only(True)
        long_press.connect('pressed', self._on_cover_context_pressed)
        self.cover_frame.add_controller(long_press)
        # Shift+F10 / Menu key open the same menu when the button has focus.
        self.cover_menu_button.update_property(
            [Gtk.AccessibleProperty.DESCRIPTION],
            ['Search online, choose a file, or remove the cover'],
        )

    def _on_cover_context_pressed(self, gesture, *args) -> None:
        x, y = (args[-2], args[-1]) if len(args) >= 2 else (0.0, 0.0)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        self._cover_context_menu.set_pointing_to(rect)
        self._cover_context_menu.popup()
        if isinstance(gesture, Gtk.GestureSingle):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _set_cover_actions_enabled(self, enabled: bool) -> None:
        """Search/Choose follow *enabled*; Remove also needs artwork."""
        self._set_action_enabled('cover-search', enabled)
        self._set_action_enabled('cover-choose', enabled)
        self._set_action_enabled('cover-remove', enabled and self._artwork is not None)

    def _set_cover_actions_visible(self, visible: bool) -> None:
        # Only the informational captions fade in; actions are always visible.
        self.cover_hover.set_opacity(1.0 if visible else 0.0)
        if visible:
            self._update_cover_size_label()

    def _cover_actions_should_show(self) -> bool:
        if getattr(self, '_cover_pointer_inside', False):
            return True
        return bool(self.cover_menu_button.get_active() or self.cover_menu_button.has_focus())

    def _refresh_cover_actions_visibility(self) -> None:
        self._set_cover_actions_visible(self._cover_actions_should_show())

    def _on_cover_pointer_enter(self, *_args) -> None:
        self._cover_pointer_inside = True
        self._refresh_cover_actions_visibility()

    def _on_cover_pointer_leave(self, *_args) -> None:
        self._cover_pointer_inside = False
        self._refresh_cover_actions_visibility()

    def _on_cover_focus_enter(self, *_args) -> None:
        self._refresh_cover_actions_visibility()

    def _on_cover_focus_leave(self, *_args) -> None:
        # Defer so moving focus between cover buttons does not flicker off.
        GLib.idle_add(self._refresh_cover_actions_visibility)

    def _sync_cover_action_sensitivity(self) -> None:
        self._set_action_enabled('cover-remove', self._artwork is not None and not self._ripping)

    def _set_cover_frame_empty(self, empty: bool) -> None:
        if empty:
            self.cover_frame.add_css_class('ready2rip-cover-empty')
        else:
            self.cover_frame.remove_css_class('ready2rip-cover-empty')

    def _show_placeholder_cover(self) -> None:
        """Show the music icon in a cover slot the same size as real artwork."""
        size = getattr(self, '_cover_display_size', self._COVER_SIZE)
        self._apply_cover_display_size(size)
        self._apply_blank_cover_paintable(size)

        apply_icon(self.cover_placeholder, 'folder-music-symbolic', display=self.get_display())
        self.cover_placeholder.add_css_class('ready2rip-cover-placeholder')
        self.cover_placeholder.set_visible(True)
        self.cover_placeholder.set_opacity(1.0)
        self._set_cover_frame_empty(True)
        self._update_cover_size_label()
        self._fit_cover_to_column()

    def _update_cover_size_label(self) -> None:
        art = self._artwork
        if art is None:
            self.cover_size_label.set_visible(False)
            self.cover_size_label.set_text('')
            self.cover_embed_lossy_label.set_visible(False)
            self.cover_embed_lossy_label.set_text('')
            self.cover_embed_lossless_label.set_visible(False)
            self.cover_embed_lossless_label.set_text('')
            return

        self.cover_size_label.set_text(f'{art.width}×{art.height}')
        self.cover_size_label.set_tooltip_text('Original cover size')
        self.cover_size_label.set_visible(True)

        settings = self.store.get()
        if settings.wants_embed_artwork() and (
            self._artwork_embed is None and self._artwork_embed_lossless is None
        ):
            self._prepare_embed_artwork()

        if settings.embed_artwork and self._artwork_embed is not None:
            emb = self._artwork_embed
            self.cover_embed_lossy_label.set_text(f'Portable {emb.width}×{emb.height}')
            self.cover_embed_lossy_label.set_tooltip_text(
                'Cover size embedded in the Portable Copy'
            )
            self.cover_embed_lossy_label.set_visible(True)
        else:
            self.cover_embed_lossy_label.set_text('')
            self.cover_embed_lossy_label.set_visible(False)

        if settings.embed_artwork_lossless and self._artwork_embed_lossless is not None:
            emb_l = self._artwork_embed_lossless
            self.cover_embed_lossless_label.set_text(f'Archive {emb_l.width}×{emb_l.height}')
            self.cover_embed_lossless_label.set_tooltip_text(
                'Cover size embedded in the Archive Format'
            )
            self.cover_embed_lossless_label.set_visible(True)
        else:
            self.cover_embed_lossless_label.set_text('')
            self.cover_embed_lossless_label.set_visible(False)

    # —— Settings groups (Preferences dialog) ——

    def _update_overread_row(self) -> None:
        """Refresh Drive → Overread from stored probe + current sample offset."""
        from ready2rip.disc.overread import (
            capability_from_settings,
            format_overread_settings_status,
        )

        row = getattr(self.prefs, '_overread_row', None)
        if row is None:
            return
        # Rip worker may persist via a different SettingsStore instance.
        self.store.invalidate()
        settings = self.store.get()
        overread = capability_from_settings(
            lead_in=settings.drive_overread_lead_in,
            lead_out=settings.drive_overread_lead_out,
        )
        probed = bool(settings.drive_overread_probed)
        # Treat a probe for a different device path as stale.
        device = (settings.device or '').strip()
        saved_dev = (settings.drive_overread_device or '').strip()
        if probed and device and saved_dev:
            try:
                import os

                if os.path.realpath(device) != os.path.realpath(saved_dev):
                    probed = False
            except OSError:
                if device != saved_dev:
                    probed = False
        subtitle, tip = format_overread_settings_status(
            probed=probed,
            overread=overread,
            sample_offset=int(settings.drive_sample_offset),
        )
        row.set_subtitle(subtitle)
        row.set_tooltip_text(tip)

    def _schedule_overread_probe(self) -> None:
        """Background MMC overread probe after offset save (disc preferred)."""
        device = self._current_device()
        store = self.store

        def work() -> None:
            try:
                from ready2rip.drive_setup import probe_and_persist_overread

                probe_and_persist_overread(store, device=device)
            except Exception:
                log.warning('Overread probe failed on %s', device, exc_info=True)

        run_in_background(
            work, lambda _result: self._update_overread_row(), name='ready2rip-overread'
        )

    def sync_options_from_store(self) -> None:
        """Refresh settings widgets from store (e.g. after Drive setup)."""
        self.prefs.load()

    def __getattr__(self, name: str):
        """Forward preference rows/helpers to :attr:`prefs`."""
        if name == 'prefs' or name.startswith('__'):
            raise AttributeError(name)
        prefs = self.__dict__.get('prefs')
        if prefs is not None and hasattr(prefs, name):
            return getattr(prefs, name)
        raise AttributeError(f'{type(self).__name__!s} has no attribute {name!r}')

    # —— Header actions ——

    # —— Drive monitor / disc load ——

    @staticmethod
    def _format_art_origin(source: str | None) -> str:
        """Human label for where the cover image came from."""
        raw = (source or '').strip()
        if not raw:
            return 'Album art from unknown source'
        # Resize variants: "itunes/embed-600" → itunes
        base = raw.split('/', 1)[0].strip().lower()
        names = {
            'itunes': 'iTunes',
            'apple': 'iTunes',
            'deezer': 'Deezer',
            'coverartarchive': 'Cover Art Archive',
            'caa': 'Cover Art Archive',
            'local': 'user',
            'file': 'user',
            'user': 'user',
            'direct': 'URL',
            'url': 'URL',
            'cache': 'cache',
            'cached': 'cache',
            'musicbrainz': 'Cover Art Archive',
        }
        pretty = names.get(base)
        if pretty is None:
            pretty = base.replace('_', ' ').replace('-', ' ').strip() or 'unknown source'
        return f'Album art from {pretty}'

    @staticmethod
    def _format_metadata_origin(source: str | None) -> str:
        """Toast label for where album metadata came from."""
        raw = (source or '').strip().lower()
        if not raw or raw == 'manual':
            return 'No metadata'
        base = raw.split('+', 1)[0].strip()
        names = {
            'musicbrainz': 'MusicBrainz',
            'cd-text': 'CD-TEXT',
            'cdtext': 'CD-TEXT',
            'cache': 'cache',
        }
        pretty = names.get(base)
        if pretty is None:
            pretty = base.replace('_', ' ').replace('-', ' ').strip().title() or 'unknown'
        if '+manual' in raw or raw.endswith('+manual'):
            return f'Metadata from {pretty} (edited)'
        return f'Metadata from {pretty}'

    def _update_album_header(self, info: DiscInfo | None, album: AlbumMetadata | None) -> None:
        """Refresh window subtitle and cover placeholder."""
        self.window_title.set_title(config.APPLICATION_NAME)
        if album is not None and (album.title or album.artist):
            artist = (album.artist or '').strip()
            title = (album.title or '').strip()
            if artist and title:
                self.window_title.set_subtitle(f'{artist} · {title}')
            else:
                self.window_title.set_subtitle(title or artist)
        elif info is not None:
            n = info.track_count
            self.window_title.set_subtitle(f'{n} track' if n == 1 else f'{n} tracks')
        else:
            self.window_title.set_subtitle('')
        if self._artwork is None:
            self._show_placeholder_cover()

    def _build_album_edit_rows(self) -> None:
        from ready2rip.ui.album_edit import build_album_edit_rows

        build_album_edit_rows(self)

    def _build_release_details(self) -> None:
        from ready2rip.ui.release_details import ReleaseDetails

        self._release_details = ReleaseDetails(self, self.release_details_group)

    def _set_album_fields_editable(self, editable: bool) -> None:
        """Lock Album EntryRows while ripping without greying their text."""
        for row in self._album_field_rows:
            row.set_editable(editable)
            if editable:
                row.remove_css_class('ready2rip-album-locked')
            else:
                row.add_css_class('ready2rip-album-locked')
        if self._release_details is not None:
            self._release_details.set_editable(editable)

    def _blank_album_for_disc(self, info: DiscInfo) -> AlbumMetadata:
        tracks = [TrackMetadata(number=t.number, title='', artist='') for t in info.tracks]
        return AlbumMetadata(source='manual', tracks=tracks)

    def _ensure_album_tracks(self) -> AlbumMetadata:
        album = self._album
        if album is None:
            if self._disc is not None:
                album = self._blank_album_for_disc(self._disc)
            else:
                album = AlbumMetadata(source='manual')
            self._album = album
        if self._disc is not None:
            by_num = {t.number: t for t in album.tracks}
            new_tracks: list[TrackMetadata] = []
            for toc in self._disc.tracks:
                if toc.number in by_num:
                    new_tracks.append(by_num[toc.number])
                else:
                    new_tracks.append(TrackMetadata(number=toc.number, title='', artist=''))
            album.tracks = new_tracks
        return album

    def _fill_album_edit_fields(self, album: AlbumMetadata | None) -> None:
        self._suppress_meta_write = True
        try:
            if self._album_title_row is not None:
                self._album_title_row.set_text(album.title if album else '')
            if self._album_artist_row is not None:
                self._album_artist_row.set_text(normalize_artists(album.artist) if album else '')
            if self._album_date_row is not None:
                self._album_date_row.set_text(normalize_release_date(album.date) if album else '')
            if self._album_genre_row is not None:
                self._album_genre_row.set_text(album.genre if album else '')
            disc_num = max(1, int(album.medium_position)) if album else 1
            disc_total = max(1, int(album.medium_count)) if album else 1
            if self._album_disc_row is not None:
                self._album_disc_row.set_text(f'{disc_num}/{disc_total}')
            if self._release_details is not None:
                self._release_details.fill(album)
        finally:
            self._suppress_meta_write = False

    def _on_album_field_changed(self, *_args) -> None:
        if self._suppress_meta_write or self._disc is None:
            return
        album = self._ensure_album_tracks()
        if self._album_title_row is not None:
            album.title = self._album_title_row.get_text().strip()
        if self._album_artist_row is not None:
            if set_album_artist(album, normalize_artists(self._album_artist_row.get_text())):
                # The sort name belonged to the old artist; clear its Release Details row.
                if self._release_details is not None:
                    self._release_details.fill(album)
            self._apply_track_layout()
        if self._album_date_row is not None:
            album.date = normalize_release_date(self._album_date_row.get_text())
        if self._album_genre_row is not None:
            album.genre = self._album_genre_row.get_text().strip()
        if self._album_disc_row is not None:
            disc_num, disc_total = parse_disc_field(self._album_disc_row.get_text())
            album.medium_position = disc_num
            album.medium_count = disc_total
            normalized = f'{disc_num}/{disc_total}'
            current = self._album_disc_row.get_text().strip()
            if current and current != normalized and '/' in current:
                left, _, right = current.partition('/')
                if left.strip().isdigit() and right.strip().isdigit():
                    self._suppress_meta_write = True
                    try:
                        self._album_disc_row.set_text(normalized)
                    finally:
                        self._suppress_meta_write = False
        mark_album_edited(album)
        self._update_album_header(self._disc, album)
        # Compilation follows a Various Artists album artist; the menu follows both.
        self._after_track_artists_changed()
        self._schedule_cache_save()

    def _schedule_cache_save(self) -> None:
        """Debounce disk writes while typing in metadata fields."""
        if self._cache_save_id is not None:
            GLib.source_remove(self._cache_save_id)
            self._cache_save_id = None

        def _save() -> bool:
            self._cache_save_id = None
            self._save_metadata_cache()
            return GLib.SOURCE_REMOVE

        self._cache_save_id = GLib.timeout_add(400, _save)

    def _save_metadata_cache(self) -> None:
        if self._disc is None or self._album is None:
            return
        if not self._meta_cache.has_useful_metadata(self._album) and self._artwork is None:
            return
        ar = list(getattr(self, '_accuraterip_results', []) or [])
        # Always pass a list so an empty result clears stale on-disk Verify data.
        self._meta_cache.save(
            self._disc,
            self._album,
            self._ids,
            artwork=self._artwork,
            accuraterip=ar,
            accuraterip_offset=getattr(self, '_accuraterip_offset', None),
        )

    def _rebuild_track_list(self, info: DiscInfo | None) -> None:
        from ready2rip.ui.album_edit import rebuild_track_list

        rebuild_track_list(self, info)
        self._refresh_lyrics_indicators()
        # Rows are new widgets — restore Verify icons from in-memory AR.
        self._reapply_verify_icons()

    def _reapply_verify_icons(self) -> None:
        """Re-paint track Verify icons after a list rebuild (or clear them)."""
        display = getattr(self, '_verify_display', None) or {}
        if display:
            self._apply_verify_results_to_rows(ar_results=list(display.values()))
            return
        ar = list(getattr(self, '_accuraterip_results', []) or [])
        self._apply_verify_results_to_rows(ar_results=ar)

    def _flush_track_edits_from_entries(self) -> None:
        """Push title/artist/credit entry text into the album model.

        ``_on_track_field_changed`` is gated on ``_tracks_editing``; call this
        while still in edit mode (Done / rip start) so the flush is not a no-op.
        """
        if self._suppress_meta_write or self._disc is None:
            return
        for num in list(self._track_title_entries):
            self._on_track_field_changed(num)

    def _on_tracks_edit_toggled(self, *_args) -> None:
        if self._tracks_editing:
            self._leave_tracks_edit_mode()
        else:
            self._tracks_editing = True
            self._apply_tracks_edit_mode()

    def _leave_tracks_edit_mode(self) -> None:
        """Leave edit mode (Done, Esc, or a rip starting): flush, then fill gaps."""
        if not self._tracks_editing:
            return
        # Flush while the editing flag is still True so entry changes are saved.
        self._flush_track_edits_from_entries()
        self._tracks_editing = False
        # Folded in from the old ⋯ menu: fill empty track artists from album artist.
        self._fill_empty_track_artists()
        self._sync_track_labels_from_entries()
        self._apply_tracks_edit_mode()

    def _apply_tracks_edit_mode(self) -> None:
        editing = self._tracks_editing
        button = self._track_edit_button
        if button is not None:
            button.set_label('Done' if editing else 'Edit')
            # HIG: the confirming action of a mode is the suggested one.
            if editing:
                button.remove_css_class('flat')
                button.add_css_class('suggested-action')
            else:
                button.remove_css_class('suggested-action')
                button.add_css_class('flat')
        for num in self._track_title_entries:
            for labels, entries in (
                (self._track_title_labels, self._track_title_entries),
                (self._track_artist_labels, self._track_artist_entries),
                (self._track_composer_labels, self._track_composer_entries),
            ):
                label = labels.get(num)
                entry = entries.get(num)
                if label is not None and entry is not None:
                    label.set_visible(not editing)
                    entry.set_visible(editing)

        for num, entries in self._track_credit_entries.items():
            labels = self._track_credit_labels.get(num) or {}
            for key, entry in entries.items():
                label = labels.get(key)
                if label is not None:
                    label.set_visible(not editing)
                entry.set_visible(editing)

        # Artist column may show/hide with edit mode (progressive disclosure).
        self._apply_track_layout()

        if editing and self._track_title_entries:
            first = min(self._track_title_entries)
            self._track_title_entries[first].grab_focus()

    def _sync_people_entry_label(
        self,
        entry: Gtk.Entry,
        label: Gtk.Label,
        *,
        empty_display: str = '—',
    ) -> str:
        """Normalize a people field, sync entry/label, return canonical text."""
        text = normalize_artists(entry.get_text())
        if entry.get_text().strip() != text:
            self._suppress_meta_write = True
            try:
                entry.set_text(text)
            finally:
                self._suppress_meta_write = False
        label.set_label(text or empty_display)
        label.remove_css_class('dimmed')
        if not text:
            label.add_css_class('dimmed')
        return text

    def _sync_track_labels_from_entries(self) -> None:
        for num, title_entry in self._track_title_entries.items():
            title = title_entry.get_text().strip()
            tlab = self._track_title_labels[num]
            tlab.set_label(title or f'Track {num:02d}')
            tlab.remove_css_class('dimmed')
            if not title:
                tlab.add_css_class('dimmed')

            self._sync_people_entry_label(
                self._track_artist_entries[num],
                self._track_artist_labels[num],
            )
            composer_entry = self._track_composer_entries.get(num)
            composer_label = self._track_composer_labels.get(num)
            if composer_entry is not None and composer_label is not None:
                self._sync_people_entry_label(composer_entry, composer_label)

            credits = self._track_credit_entries.get(num) or {}
            labels = self._track_credit_labels.get(num) or {}
            people_keys = {
                'lyricist',
                'conductor',
                'producer',
                'engineer',
                'mixer',
                'performer',
                'ensemble',
                'orchestra',
            }
            for key, entry in credits.items():
                text = entry.get_text().strip()
                if key in people_keys:
                    text = normalize_artists(text)
                    if entry.get_text().strip() != text:
                        self._suppress_meta_write = True
                        try:
                            entry.set_text(text)
                        finally:
                            self._suppress_meta_write = False
                lab = labels.get(key)
                if lab is None:
                    continue
                lab.set_label(text or '—')
                lab.remove_css_class('dimmed')
                if not text:
                    lab.add_css_class('dimmed')

    def _on_track_field_changed(self, track_number: int) -> None:
        if self._suppress_meta_write or self._disc is None:
            return
        if not self._tracks_editing:
            return
        album = self._ensure_album_tracks()
        title_entry = self._track_title_entries.get(track_number)
        artist_entry = self._track_artist_entries.get(track_number)
        composer_entry = self._track_composer_entries.get(track_number)
        title = title_entry.get_text().strip() if title_entry else ''
        artist = normalize_artists(artist_entry.get_text()) if artist_entry else ''
        composer = normalize_artists(composer_entry.get_text()) if composer_entry else ''

        found = None
        for t in album.tracks:
            if t.number == track_number:
                found = t
                break
        if found is None:
            found = TrackMetadata(number=track_number)
            album.tracks.append(found)
            album.tracks.sort(key=lambda x: x.number)
        found.title = title
        set_track_credits(found, artist=artist, composer=composer)
        credits = self._track_credit_entries.get(track_number) or {}
        people_map = {
            'lyricist': 'lyricist',
            'conductor': 'conductor',
            'producer': 'producer',
            'engineer': 'engineer',
            'mixer': 'mixer',
            'performer': 'performer',
            'ensemble': 'ensemble',
            'orchestra': 'orchestra',
        }
        for key, attr in people_map.items():
            if key in credits:
                setattr(found, attr, normalize_artists(credits[key].get_text()))
        if 'work' in credits:
            found.work = credits['work'].get_text().strip()
        if 'movement' in credits:
            found.movement = credits['movement'].get_text().strip()
            if not (found.movement or '').strip():
                found.movementnumber = 0
                found.movementtotal = 0
                found.showmovement = False
            elif (found.work or '').strip():
                found.showmovement = True
            else:
                found.showmovement = False

        mark_album_edited(album)
        self._schedule_cache_save()
        self._after_track_artists_changed()

    def _set_all_tracks(self, active: bool) -> None:
        self._syncing_select_all = True
        try:
            for check in self._track_checks.values():
                check.set_active(active)
            if self._track_select_all is not None:
                self._track_select_all.set_active(active)
                self._track_select_all.set_inconsistent(False)
        finally:
            self._syncing_select_all = False
        self._sync_rip_button()

    def _on_select_all_toggled(self, button: Gtk.CheckButton) -> None:
        if self._syncing_select_all:
            return
        self._set_all_tracks(button.get_active())

    def _on_track_check_toggled(self, *_args) -> None:
        self._sync_rip_button()
        if self._syncing_select_all or self._track_select_all is None:
            return
        checks = list(self._track_checks.values())
        if not checks:
            return
        active = sum(1 for c in checks if c.get_active())
        self._syncing_select_all = True
        try:
            if active == 0:
                self._track_select_all.set_active(False)
                self._track_select_all.set_inconsistent(False)
            elif active == len(checks):
                self._track_select_all.set_active(True)
                self._track_select_all.set_inconsistent(False)
            else:
                self._track_select_all.set_inconsistent(True)
        finally:
            self._syncing_select_all = False

    def _on_track_entry_enter(self, number: int, entry: Gtk.Entry) -> None:
        """Enter in a track field: same field on the next track; last one = Done."""
        for entries in (
            self._track_title_entries,
            self._track_artist_entries,
            self._track_composer_entries,
        ):
            if entries.get(number) is entry:
                later = sorted(n for n in entries if n > number)
                if later:
                    entries[later[0]].grab_focus()
                else:
                    self._on_tracks_edit_toggled()
                return

    def _fill_empty_track_artists(self) -> None:
        """Copy the album artist (incl. multi ``A; B``) into empty track artists.

        Offers Undo in a toast. Called when leaving track edit mode.
        """
        if self._disc is None or self._ripping:
            return
        album = self._ensure_album_tracks()
        album_artist = normalize_artists(album.artist)
        if not album_artist:
            return
        filled: list[int] = []
        self._suppress_meta_write = True
        try:
            for t in album.tracks:
                if (t.artist or '').strip():
                    continue
                t.artist = album_artist
                entry = self._track_artist_entries.get(t.number)
                if entry is not None:
                    entry.set_text(album_artist)
                filled.append(t.number)
        finally:
            self._suppress_meta_write = False
        if not filled:
            return
        mark_album_edited(album)
        self._sync_track_labels_from_entries()
        self._schedule_cache_save()
        self._after_track_artists_changed()
        n = len(filled)
        toast = make_toast(
            f'Applied album artist to {n} track{"s" if n != 1 else ""}',
            timeout=5,
            button='Undo',
            on_button=lambda: self._undo_fill_track_artists(filled),
            high_priority=True,
        )
        self.toast_overlay.add_toast(toast)

    def _undo_fill_track_artists(self, numbers: list[int]) -> None:
        """Clear the artists the bulk action filled (only those that still match)."""
        album = self._album
        if album is None or self._disc is None or self._ripping:
            return
        album_artist = normalize_artists(album.artist)
        wanted = set(numbers)
        for t in album.tracks:
            if t.number in wanted and normalize_artists(t.artist) == album_artist:
                t.artist = ''
        mark_album_edited(album)
        self._refresh_track_fields_from_album()
        self._sync_track_labels_from_entries()
        self._schedule_cache_save()
        self._after_track_artists_changed()
        self._toast('Track artists restored')

    def _after_track_artists_changed(self) -> None:
        """Track artists feed the detected Compilation flag."""
        if self._release_details is not None:
            self._release_details.sync()

    def _apply_verify_results_to_rows(
        self,
        *,
        ar_results=None,
    ) -> None:
        """Show a compact status icon per track; the tooltip explains the mark."""
        from ready2rip.verify_mark import VERIFY_STATUS_CSS, verify_mark

        ar_by = {r.track_number: r for r in (ar_results or [])}
        display = self.get_display()
        for num, icon in self._track_status_labels.items():
            mark = verify_mark(ar_by.get(num))
            for css in VERIFY_STATUS_CSS:
                icon.remove_css_class(css)
            if not mark.visible:
                icon.set_tooltip_text('')
                icon.set_visible(False)
                continue
            if mark.css_class:
                icon.add_css_class(mark.css_class)
            apply_icon(icon, mark.icon_name, display=display)
            icon.set_tooltip_text(mark.tooltip)
            icon.set_visible(True)

    # —— Metadata lookup ——

    def _refresh_track_fields_from_album(self) -> None:
        """Update existing track rows in place (avoids full list rebuild)."""
        album = self._album
        if album is None:
            return
        album_artist = normalize_artists(album.artist or '')
        useful = self._meta_cache.has_useful_metadata(album)
        self._suppress_meta_write = True
        try:
            for num, title_entry in self._track_title_entries.items():
                meta = track_meta_for(album, num)
                title = meta.title if meta else ''
                artist = normalize_artists((meta.artist if meta else '') or '')
                if not artist and album_artist and useful:
                    artist = album_artist
                title_entry.set_text(title)
                artist_entry = self._track_artist_entries.get(num)
                if artist_entry is not None:
                    artist_entry.set_text(artist)
                composer_entry = self._track_composer_entries.get(num)
                if composer_entry is not None and meta is not None:
                    composer_entry.set_text(normalize_artists(meta.composer or ''))
                credits = self._track_credit_entries.get(num) or {}
                if credits and meta is not None:
                    mapping = {
                        'lyricist': normalize_artists(meta.lyricist or ''),
                        'conductor': normalize_artists(meta.conductor or ''),
                        'work': (meta.work or '').strip(),
                        'movement': (meta.movement or '').strip(),
                        'producer': normalize_artists(meta.producer or album.producer or ''),
                        'engineer': normalize_artists(meta.engineer or album.engineer or ''),
                        'mixer': normalize_artists(meta.mixer or album.mixer or ''),
                        'performer': normalize_artists(meta.performer or ''),
                        'ensemble': normalize_artists(meta.ensemble or album.ensemble or ''),
                        'orchestra': normalize_artists(meta.orchestra or album.orchestra or ''),
                    }
                    for key, value in mapping.items():
                        entry = credits.get(key)
                        if entry is not None:
                            entry.set_text(value)
            self._sync_track_labels_from_entries()
        finally:
            self._suppress_meta_write = False

    # —— Artwork ——

    def _on_search_art_clicked(self, *_args) -> None:
        """Search online for cover art."""
        album = self._album
        settings = self.store.get()
        if album is None:
            self._toast('Insert a disc or look up metadata first')
            return
        if not settings.fetch_artwork or not self._artwork_source_options().any_enabled:
            self._toast('Enable Download artwork and at least one source.')
            return
        self._start_artwork_fetch(album)
        self._toast('Searching for artwork…')

    def _on_choose_art_clicked(self, *_args) -> None:
        self._choose_local_artwork()

    def _on_clear_art_clicked(self, *_args) -> None:
        if self._artwork is None:
            self._toast('No artwork to remove')
            return
        self._clear_artwork()
        if self._album is not None:
            self._album.cover_url = ''
        self._schedule_cache_save()
        self._toast('Artwork removed')

    def _toast(self, title: str, timeout: int = 3) -> None:
        """Show a transient bottom toast (Adwaita / GNOME HIG).

        Auto-dismisses after *timeout* seconds. Timeout is clamped so toasts
        never stick forever (``0`` in libadwaita means no auto-dismiss).
        """
        # GNOME short notifications are typically ~2–5 s.
        seconds = max(2, min(int(timeout), 5))
        # Adw.Toast titles are Pango markup — escape &, <, etc. from metadata.
        toast = Adw.Toast(title=GLib.markup_escape_text(title))
        toast.set_timeout(seconds)
        try:
            toast.set_priority(Adw.ToastPriority.NORMAL)
        except (AttributeError, TypeError):
            pass
        self.toast_overlay.add_toast(toast)
