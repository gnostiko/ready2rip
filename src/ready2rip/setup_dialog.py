# SPDX-License-Identifier: GPL-3.0-or-later
"""First-run / re-run drive offset detection dialog."""

from __future__ import annotations

import logging
import threading
import time

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, GLib, Gtk, Pango

from ready2rip.disc.drive_status import DriveTrayState, query_drive_status
from ready2rip.disc.enumerate import enumerate_optical_drives, friendly_drive_name
from ready2rip.drive_profiles import (
    dump_drive_profiles,
    ensure_profile_for_drive,
    parse_drive_profiles,
    profile_key_for_drive,
)
from ready2rip.drive_setup import (
    CalibrationResult,
    calibrate_drive_offset,
    cancel_active_calibration,
    save_calibration,
    skip_drive_setup_this_session,
)
from ready2rip.i18n import C_, N_, _
from ready2rip.icons import apply_icon
from ready2rip.settings import SettingsStore
from ready2rip.ui.async_util import run_in_background
from ready2rip.ui.widgets import loading_spinner

log = logging.getLogger(__name__)

_INTRO_POLL_MS = 750
INSERT_DISC_HINT = N_('Insert a popular store-bought audio CD to calibrate your drive.')
NOT_IN_DATABASE = N_(
    "This CD wasn't found in the reference database. Try a different store-bought CD."
)

_SETUP_CSS = """
.ready2rip-setup-page {
    padding: 12px 0 20px 0;
}
.ready2rip-setup-icon {
    margin-bottom: 4px;
}
"""

_setup_css_provider: Gtk.CssProvider | None = None


def tray_subtitle(state: DriveTrayState | str | None) -> str:
    """User-facing tray state; never a device path."""
    value = state.value if isinstance(state, DriveTrayState) else str(state or '')
    if value == DriveTrayState.DISC_OK.value:
        return _('Disc ready')
    if value == DriveTrayState.NOT_READY.value:
        return _('Disc inserted')
    if value == DriveTrayState.TRAY_OPEN.value:
        return _('Tray open')
    if value == DriveTrayState.MISSING.value:
        return _('No disc drive connected')
    return _('No disc inserted')


def detect_ready(state: DriveTrayState | str | None) -> bool:
    """Detect is available only when a disc is loaded and the tray is closed."""
    value = state.value if isinstance(state, DriveTrayState) else str(state or '')
    return value == DriveTrayState.DISC_OK.value


def _progress_step(message: str) -> str:
    """Map calibration progress text onto the dialog's step labels."""
    text = (message or '').strip()
    lower = text.casefold()
    if lower.startswith('reading reference audio'):
        detail = text[len('Reading reference audio') :].strip()
        label = _('Reading reference audio')
        return f'{label} {detail}'.strip()
    if 'confirm' in lower:
        return _('Confirming offset')
    if 'saving' in lower:
        return _('Saving')
    if 'checking offset' in lower or 'scanning' in lower or 'popular offset' in lower:
        return _('Checking offsets')
    if 'looking up' in lower:
        return _('Looking up disc')
    if 'reading disc' in lower or 'table of contents' in lower:
        return _('Reading disc')
    return text or _('Reading disc')


def plain_setup_message(message: str) -> str:
    """Turn calibration errors into short, jargon-free dialog copy."""
    text = (message or '').strip()
    lower = text.casefold()
    if not text:
        return _('Could not measure this drive with that CD. Try a different store-bought CD.')
    if 'not in the database' in lower or "wasn't found" in lower or 'not found in' in lower:
        return _('This disc is not in the database.')
    if 'confirm read failed' in lower or 'confirm failed' in lower:
        return _('The confirm read failed.')
    if 'timed out' in lower or 'without a match' in lower:
        return _('Detection timed out.')
    if 'could not read' in lower:
        return _('Could not read audio from the drive.')
    if 'accurate rip' in lower or 'accuraterip' in lower:
        if 'lookup failed' in lower or 'network' in lower:
            return _('Could not look up this CD. Check the network and try again.')
        return _(NOT_IN_DATABASE)
    if 'no audio cd' in lower or 'no disc' in lower:
        return _('No audio CD found. Insert a regular store-bought CD.')
    if 'several possible' in lower or 'more than one' in lower:
        return _('This CD matched more than one offset. Try a different store-bought CD.')
    if 'check with another' in lower or 'different offset' in lower:
        return _('This CD found a different offset. Try another store-bought CD.')
    if 'cdparanoia' in lower or 'cd-paranoia' in lower:
        return _('The CD reader tool is missing, so the offset cannot be measured.')
    if 'cancelled' in lower:
        return _('Detection cancelled.')
    if 'disc ids' in lower:
        return _('Could not identify this CD. Try a different store-bought CD.')
    if 'long enough' in lower:
        return _('No track is long enough to measure this drive. Try a different store-bought CD.')
    if 'could not measure' in lower:
        return _('Could not measure this drive with that CD. Try a different store-bought CD.')
    if 'loading audio' in lower:
        return _('Reading audio from the CD')
    if '/dev/' in text:
        return _('Could not measure this drive with that CD. Try a different store-bought CD.')
    return text


def _friendly_label(settings) -> str:
    data = parse_drive_profiles(getattr(settings, 'drive_profiles', '') or '')
    selected = data.get('selected') or ''
    profile = (data.get('profiles') or {}).get(selected) or {}
    label = str(profile.get('label') or '').strip()
    if label and not label.startswith('/dev/'):
        return label
    try:
        drives = enumerate_optical_drives(allow_sgio=False)
    except Exception:
        drives = []
    for drive in drives:
        if drive.device == settings.device:
            return drive.friendly_name
    if drives:
        return drives[0].friendly_name
    return friendly_drive_name('', '')


class DriveSetupDialog(Adw.Dialog):
    """Adwaita dialog for detecting a drive sample offset."""

    def __init__(self, store: SettingsStore, **kwargs) -> None:
        super().__init__(**kwargs)
        self.set_title(_('Detect Sample Offset'))
        self.set_content_width(420)
        self.set_content_height(520)
        self._store = store
        self._busy = False
        self._cancel = threading.Event()
        self._leave_progress_id = None
        self._elapsed_id = None
        self._step_started = 0.0
        self._step_text = ''
        self._listed_offset: int | None = None
        self._poll_id = None
        self._poll_generation = 0
        self._poll_in_flight = False
        self._drives = []
        self._drive_keys: list[str] = []
        self._tray_state = DriveTrayState.UNKNOWN
        self._manual_return = 'intro'
        self._updating_drive_picker = False
        self._closed = False

        settings = store.get()
        self._install_styles()

        self._nav = Adw.NavigationView()
        root_toolbar = Adw.ToolbarView()
        self._header = Adw.HeaderBar()
        self._header.set_show_title(False)
        self._skip_btn = Gtk.Button(label=_('Skip'))
        self._skip_btn.add_css_class('flat')
        self._skip_btn.connect('clicked', self._on_skip)
        self._header.pack_start(self._skip_btn)
        root_toolbar.add_top_bar(self._header)

        self._stack = Gtk.Stack(vexpand=True, hexpand=True)
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.add_named(self._scrolled(self._build_intro(settings)), 'intro')
        self._stack.add_named(self._scrolled(self._build_progress()), 'progress')
        self._stack.add_named(self._scrolled(self._build_confirmed()), 'confirmed')
        self._stack.add_named(self._scrolled(self._build_provisional()), 'provisional')
        self._stack.add_named(self._scrolled(self._build_result()), 'result')
        root_toolbar.set_content(self._stack)
        self._root_page = Adw.NavigationPage(
            child=root_toolbar,
            title=_('Detect Sample Offset'),
            tag='root',
        )
        self._nav.add(self._root_page)

        manual_toolbar = Adw.ToolbarView()
        manual_header = Adw.HeaderBar()
        manual_header.set_title_widget(Adw.WindowTitle(title=_('Sample Offset')))
        manual_toolbar.add_top_bar(manual_header)
        manual_toolbar.set_content(self._scrolled(self._build_manual(settings)))
        self._manual_page = Adw.NavigationPage(
            child=manual_toolbar,
            title=_('Sample Offset'),
            tag='manual',
        )
        self._manual_offset.connect('map', self._bind_manual_activate)
        self._nav.connect('notify::visible-page', self._on_nav_page)
        self.set_child(self._nav)
        self._refresh_drive_picker()
        self._show_page('intro')
        self.connect('closed', self._on_closed)
        self.connect('map', lambda *_: self._apply_default_widget())

    def visible_page(self) -> str:
        visible = self._nav.get_visible_page()
        if visible is not None and visible.get_tag() == 'manual':
            return 'manual'
        return self._stack.get_visible_child_name() or ''

    def apply_tray_status(self, state: DriveTrayState | str) -> None:
        """Update intro tray copy and Detect sensitivity (tests and poll)."""
        if isinstance(state, str):
            try:
                state = DriveTrayState(state)
            except ValueError:
                state = DriveTrayState.UNKNOWN
        self._tray_state = state
        subtitle = tray_subtitle(state)
        self._drive_row.set_subtitle(subtitle)
        self._drive_combo.set_subtitle(subtitle)
        ready = detect_ready(state) and bool(self._device())
        self._detect_btn.set_sensitive(ready and not self._busy)
        self._ready_icon.set_visible(ready and self._drive_row.get_visible())
        self._combo_ready_icon.set_visible(ready and self._drive_combo.get_visible())
        self._intro_hint.set_visible(True)
        self._intro_hint.set_label(_(INSERT_DISC_HINT))

    def _install_styles(self) -> None:
        global _setup_css_provider
        display = self.get_display()
        if display is None:
            from gi.repository import Gdk

            display = Gdk.Display.get_default()
        if display is None or _setup_css_provider is not None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(_SETUP_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        _setup_css_provider = provider

    def _build_intro(self, settings) -> Gtk.Box:
        intro = self._page()
        intro.append(self._status_icon('media-optical-cd-audio-symbolic'))
        intro.append(self._heading(_('Detect Sample Offset')))

        self._intro_hint = self._body(_(INSERT_DISC_HINT))
        intro.append(self._intro_hint)

        device_group = Adw.PreferencesGroup()
        drive_name = _friendly_label(settings)
        self._drive_row = Adw.ActionRow(title=drive_name)
        self._drive_row.set_subtitle(_('No disc inserted'))
        self._ready_icon = self._ready_suffix()
        self._drive_row.add_suffix(self._ready_icon)
        self._drive_combo = Adw.ComboRow(title=_('Disc Drive'))
        self._drive_combo.set_subtitle(_('No disc inserted'))
        self._combo_ready_icon = self._ready_suffix()
        self._drive_combo.add_suffix(self._combo_ready_icon)
        self._drive_combo.connect('notify::selected', self._on_drive_selected)
        device_group.add(self._drive_row)
        device_group.add(self._drive_combo)
        intro.append(device_group)

        self._detect_btn = Gtk.Button(label=_('Detect'))
        self._detect_btn.add_css_class('pill')
        self._detect_btn.add_css_class('suggested-action')
        self._detect_btn.set_halign(Gtk.Align.CENTER)
        self._detect_btn.set_sensitive(False)
        self._detect_btn.set_receives_default(True)
        self._detect_btn.connect('clicked', self._on_start)

        manual_btn = Gtk.Button(label=_('Enter Offset Manually'))
        manual_btn.add_css_class('flat')
        manual_btn.set_halign(Gtk.Align.CENTER)
        manual_btn.connect('clicked', self._on_manual)
        intro.append(self._action_stack(self._detect_btn, manual_btn))
        return intro

    def _build_progress(self) -> Gtk.Box:
        progress = self._page()
        self._spinner = loading_spinner()
        self._spinner.set_halign(Gtk.Align.CENTER)
        self._spinner.set_size_request(32, 32)
        self._spinner.set_margin_bottom(4)
        progress.append(self._spinner)

        self._prog_title = self._heading(_('Detecting…'))
        progress.append(self._prog_title)

        self._prog_status = Gtk.Label(label=_('Starting'))
        self._prog_status.add_css_class('body')
        self._prog_status.add_css_class('dimmed')
        self._prog_status.set_halign(Gtk.Align.CENTER)
        self._prog_status.set_justify(Gtk.Justification.CENTER)
        self._prog_status.set_wrap(True)
        self._prog_status.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._prog_status.set_max_width_chars(36)
        progress.append(self._prog_status)

        self._progress = Gtk.ProgressBar()
        self._progress.set_size_request(280, -1)
        self._progress.set_halign(Gtk.Align.CENTER)
        self._progress.set_margin_top(12)
        self._progress.set_fraction(0.0)
        progress.append(self._progress)

        self._cancel_btn = Gtk.Button(label=C_('button', 'Cancel'))
        self._cancel_btn.add_css_class('pill')
        self._cancel_btn.set_halign(Gtk.Align.CENTER)
        self._cancel_btn.set_receives_default(True)
        self._cancel_btn.connect('clicked', self._on_cancel)
        progress.append(self._action_stack(self._cancel_btn))
        return progress

    def _build_confirmed(self) -> Gtk.Box:
        page = self._page()
        self._confirmed_icon = self._status_icon('emblem-ok-symbolic', 'success')
        page.append(self._confirmed_icon)
        self._confirmed_title = self._heading(_('Drive Ready'))
        page.append(self._confirmed_title)
        self._confirmed_desc = self._body(_('Sample offset: +0'))
        page.append(self._confirmed_desc)
        self._done_btn = Gtk.Button(label=_('Done'))
        self._done_btn.add_css_class('pill')
        self._done_btn.add_css_class('suggested-action')
        self._done_btn.set_halign(Gtk.Align.CENTER)
        self._done_btn.set_receives_default(True)
        self._done_btn.connect('clicked', lambda *_: self.close())
        page.append(self._action_stack(self._done_btn))
        return page

    def _build_provisional(self) -> Gtk.Box:
        page = self._page()
        page.append(self._status_icon('dialog-information-symbolic'))
        self._provisional_title = self._heading(_('Almost Done'))
        page.append(self._provisional_title)
        self._provisional_desc = self._body('')
        page.append(self._provisional_desc)

        self._second_btn = Gtk.Button(label=_('Check Second CD'))
        self._second_btn.add_css_class('pill')
        self._second_btn.add_css_class('suggested-action')
        self._second_btn.set_halign(Gtk.Align.CENTER)
        self._second_btn.set_receives_default(True)
        self._second_btn.connect('clicked', self._on_check_second)

        use_btn = Gtk.Button(label=_('Use for Now'))
        use_btn.add_css_class('flat')
        use_btn.set_halign(Gtk.Align.CENTER)
        use_btn.connect('clicked', lambda *_: self.close())
        page.append(self._action_stack(self._second_btn, use_btn))
        return page

    def _build_result(self) -> Gtk.Box:
        page = self._page()
        page.append(self._status_icon('dialog-warning-symbolic', 'warning'))
        self._result_title = self._heading(_('Could Not Detect Offset'))
        page.append(self._result_title)
        self._result_desc = self._body('')
        page.append(self._result_desc)

        self._retry_btn = Gtk.Button(label=_('Try Again'))
        self._retry_btn.add_css_class('pill')
        self._retry_btn.add_css_class('suggested-action')
        self._retry_btn.set_halign(Gtk.Align.CENTER)
        self._retry_btn.set_receives_default(True)
        self._retry_btn.connect('clicked', self._on_retry)

        another_btn = Gtk.Button(label=_('Try Another CD'))
        another_btn.add_css_class('flat')
        another_btn.set_halign(Gtk.Align.CENTER)
        another_btn.connect('clicked', self._on_retry)

        self._listed_btn = Gtk.Button(label=_('Use Listed Offset'))
        self._listed_btn.add_css_class('flat')
        self._listed_btn.set_halign(Gtk.Align.CENTER)
        self._listed_btn.set_visible(False)
        self._listed_btn.connect('clicked', self._on_use_listed)

        self._result_manual_btn = Gtk.Button(label=_('Enter Offset Manually'))
        self._result_manual_btn.add_css_class('flat')
        self._result_manual_btn.set_halign(Gtk.Align.CENTER)
        self._result_manual_btn.connect('clicked', self._on_manual)
        page.append(
            self._action_stack(
                self._retry_btn,
                another_btn,
                self._listed_btn,
                self._result_manual_btn,
            )
        )
        return page

    def _build_manual(self, settings) -> Gtk.Box:
        manual = self._page()
        manual.append(
            self._body(_('Enter the sample offset for this drive if you already know it.'))
        )
        offset_group = Adw.PreferencesGroup()
        self._manual_offset = Adw.SpinRow(
            title=_('Sample Offset'),
            adjustment=Gtk.Adjustment(
                value=settings.drive_sample_offset,
                lower=-2940,
                upper=2940,
                step_increment=1,
                page_increment=10,
            ),
            digits=0,
        )
        offset_group.add(self._manual_offset)
        manual.append(offset_group)

        self._save_manual_btn = Gtk.Button(label=_('Save'))
        self._save_manual_btn.add_css_class('pill')
        self._save_manual_btn.add_css_class('suggested-action')
        self._save_manual_btn.set_halign(Gtk.Align.CENTER)
        self._save_manual_btn.set_receives_default(True)
        self._save_manual_btn.connect('clicked', self._on_save_manual)
        manual.append(self._action_stack(self._save_manual_btn))
        return manual

    @staticmethod
    def _scrolled(child: Gtk.Widget) -> Gtk.ScrolledWindow:
        clamp = Adw.Clamp(maximum_size=360)
        clamp.set_margin_start(24)
        clamp.set_margin_end(24)
        clamp.set_child(child)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(False)
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)
        child.set_vexpand(True)
        scroll.set_child(clamp)
        return scroll

    @staticmethod
    def _action_stack(*buttons: Gtk.Button) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(24)
        box.set_halign(Gtk.Align.CENTER)
        for button in buttons:
            box.append(button)
        return box

    @staticmethod
    def _ready_suffix() -> Gtk.Image:
        icon = Gtk.Image.new_from_icon_name('emblem-ok-symbolic')
        icon.add_css_class('success')
        icon.set_pixel_size(16)
        icon.set_visible(False)
        icon.set_valign(Gtk.Align.CENTER)
        return icon

    @staticmethod
    def _page() -> Gtk.Box:
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=10,
            valign=Gtk.Align.CENTER,
            hexpand=True,
            vexpand=True,
        )
        box.add_css_class('ready2rip-setup-page')
        return box

    def _status_icon(self, name: str, css_class: str | None = None) -> Gtk.Image:
        icon = Gtk.Image()
        apply_icon(icon, name, display=self.get_display())
        icon.set_pixel_size(64)
        icon.set_halign(Gtk.Align.CENTER)
        icon.add_css_class('ready2rip-setup-icon')
        if css_class:
            icon.add_css_class(css_class)
        return icon

    @staticmethod
    def _heading(text: str) -> Gtk.Label:
        label = Gtk.Label(label=text)
        label.add_css_class('title-2')
        label.set_halign(Gtk.Align.CENTER)
        label.set_wrap(True)
        label.set_justify(Gtk.Justification.CENTER)
        label.set_max_width_chars(32)
        return label

    @staticmethod
    def _body(text: str) -> Gtk.Label:
        label = Gtk.Label(
            label=text,
            wrap=True,
            justify=Gtk.Justification.CENTER,
            max_width_chars=36,
        )
        label.add_css_class('body')
        label.add_css_class('dimmed')
        label.set_halign(Gtk.Align.CENTER)
        return label

    def _device(self) -> str:
        return self._store.get().device or ''

    def _show_page(self, name: str) -> None:
        if name == 'manual':
            if self.visible_page() != 'manual':
                self._nav.push(self._manual_page)
            self._stop_intro_poll()
            self._sync_root_chrome()
            self._apply_default_widget()
            return
        if self.visible_page() == 'manual':
            self._nav.pop()
        self._stack.set_visible_child_name(name)
        if name == 'intro' and not self._closed:
            self._start_intro_poll()
        else:
            self._stop_intro_poll()
        self._sync_root_chrome()
        self._apply_default_widget()

    def _on_nav_page(self, *_args) -> None:
        if self._closed:
            return
        if self.visible_page() == 'intro':
            self._start_intro_poll()
        else:
            self._stop_intro_poll()
        self._sync_root_chrome()
        self._apply_default_widget()

    def _sync_root_chrome(self) -> None:
        """Skip replaces the close button on Intro; other pages keep Close."""
        intro = self.visible_page() == 'intro'
        self._skip_btn.set_visible(intro)
        self._header.set_show_end_title_buttons(not intro)
        self._header.set_show_title(False)

    def _apply_default_widget(self) -> None:
        button = {
            'intro': getattr(self, '_detect_btn', None),
            'progress': getattr(self, '_cancel_btn', None),
            'confirmed': getattr(self, '_done_btn', None),
            'manual': getattr(self, '_save_manual_btn', None),
            'provisional': getattr(self, '_second_btn', None),
            'result': getattr(self, '_retry_btn', None),
        }.get(self.visible_page())
        if button is not None:
            self.set_default_widget(button)

    def _bind_manual_activate(self, *_args) -> None:
        if getattr(self, '_manual_activate_bound', False):
            return
        spin = self._spin_button(self._manual_offset)
        if spin is None:
            return
        spin.connect('activate', self._on_save_manual)
        self._manual_activate_bound = True

    @staticmethod
    def _spin_button(widget: Gtk.Widget) -> Gtk.Widget | None:
        if isinstance(widget, Gtk.SpinButton):
            return widget
        child = widget.get_first_child()
        while child is not None:
            found = DriveSetupDialog._spin_button(child)
            if found is not None:
                return found
            child = child.get_next_sibling()
        return None

    def _refresh_drive_picker(self) -> None:
        try:
            drives = enumerate_optical_drives(allow_sgio=False)
        except Exception as exc:
            log.debug('Drive enumeration in setup dialog failed: %s', exc)
            drives = []
        self._drives = drives
        self._drive_keys = [drive.key or drive.friendly_name for drive in drives]
        settings = self._store.get()
        selected = 0
        for index, drive in enumerate(drives):
            if drive.device == settings.device:
                selected = index
                break

        many = len(drives) >= 2
        self._drive_row.set_visible(not many)
        self._drive_combo.set_visible(many)
        if not drives:
            self._drive_row.set_title(_('Disc Drive'))
            self._drive_row.set_subtitle(_('No disc drive connected'))
            self._drive_combo.set_visible(False)
            self._drive_row.set_visible(True)
            self._ready_icon.set_visible(False)
            self._combo_ready_icon.set_visible(False)
            return
        if many:
            model = Gtk.StringList.new([drive.friendly_name for drive in drives])
            self._updating_drive_picker = True
            self._drive_combo.set_model(model)
            self._drive_combo.set_selected(selected)
            self._updating_drive_picker = False
        else:
            self._drive_row.set_title(drives[0].friendly_name)
        self.apply_tray_status(self._tray_state)

    def _on_drive_selected(self, *_args) -> None:
        if self._updating_drive_picker or not self._drive_combo.get_visible():
            return
        index = int(self._drive_combo.get_selected())
        if index < 0 or index >= len(self._drives):
            return
        drive = self._drives[index]
        data = parse_drive_profiles(self._store.get().drive_profiles or '')
        ensure_profile_for_drive(data, drive)
        data['selected'] = profile_key_for_drive(data, drive)
        self._store.update(device=drive.device, drive_profiles=dump_drive_profiles(data))
        self._poll_tray()

    def _start_intro_poll(self) -> None:
        self._stop_intro_poll()
        if self._closed:
            return
        self._refresh_drive_picker()
        self._poll_tray()
        self._poll_id = GLib.timeout_add(_INTRO_POLL_MS, self._on_intro_poll)

    def _stop_intro_poll(self) -> None:
        if self._poll_id is not None:
            GLib.source_remove(self._poll_id)
            self._poll_id = None
        self._poll_generation += 1
        self._poll_in_flight = False

    def _on_intro_poll(self) -> bool:
        self._poll_id = None
        if self._closed or self.visible_page() != 'intro':
            return GLib.SOURCE_REMOVE
        self._poll_tray()
        self._poll_id = GLib.timeout_add(_INTRO_POLL_MS, self._on_intro_poll)
        return GLib.SOURCE_REMOVE

    def _poll_tray(self) -> None:
        if self._closed or self._poll_in_flight or self.visible_page() != 'intro':
            return
        device = self._device()
        self._poll_generation += 1
        generation = self._poll_generation
        self._poll_in_flight = True

        def work():
            if not device:
                return DriveTrayState.MISSING
            try:
                return query_drive_status(device).state
            except Exception as exc:
                log.debug('Setup tray poll failed: %s', exc)
                return DriveTrayState.UNKNOWN

        def on_done(state) -> None:
            if generation != self._poll_generation or self._closed:
                return
            self._poll_in_flight = False
            if self.visible_page() != 'intro':
                return
            self.apply_tray_status(state)

        run_in_background(work, on_done, name='ready2rip-setup-tray')

    def _on_closed(self, *_args) -> None:
        self._closed = True
        self._cancel.set()
        cancel_active_calibration()
        self._cancel_leave_progress()
        self._stop_elapsed()
        self._stop_intro_poll()

    def _cancel_leave_progress(self) -> None:
        if self._leave_progress_id is not None:
            GLib.source_remove(self._leave_progress_id)
            self._leave_progress_id = None

    def _leave_progress(self, page: str) -> None:
        self._cancel_leave_progress()
        self._show_page(page)

    def _on_back(self, *_args) -> None:
        if self.visible_page() != 'manual':
            return
        self._show_page(self._manual_return or 'intro')

    def _on_skip(self, *_args) -> None:
        skip_drive_setup_this_session()
        self.close()

    def _on_cancel(self, *_args) -> None:
        if not self._busy:
            self._show_page('intro')
            return
        self._cancel.set()
        cancel_active_calibration()
        self._prog_title.set_label(_('Cancelling…'))
        self._prog_status.set_label(_('Stopping detection'))

    def _on_retry(self, *_args) -> None:
        self._show_page('intro')

    def _on_check_second(self, *_args) -> None:
        self._show_page('intro')

    def _on_start(self, *_args) -> None:
        if self._busy or not detect_ready(self._tray_state):
            return
        device = self._device()
        if not device:
            return
        self._busy = True
        self._cancel.clear()
        self._cancel_leave_progress()
        self._prog_title.set_label(_('Reading disc'))
        self._prog_status.set_label('')
        self._progress.set_fraction(0.0)
        self._step_text = _('Reading disc')
        self._step_started = time.monotonic()
        self._start_elapsed()
        self._detect_btn.set_sensitive(False)
        self._cancel_btn.set_sensitive(True)
        if hasattr(self._spinner, 'set_spinning'):
            self._spinner.set_spinning(True)
        self._show_page('progress')

        def work():
            def on_prog(msg: str, frac: float) -> None:
                GLib.idle_add(self._update_progress, msg, frac)

            try:
                result = calibrate_drive_offset(
                    device,
                    on_progress=on_prog,
                    should_cancel=self._cancel.is_set,
                )
            except Exception as exc:
                log.exception('Offset detection failed')
                return CalibrationResult(
                    success=False, message=str(exc) or type(exc).__name__
                ), None
            # Persist on this worker, before the GTK thread sees the result.
            if self._closed or self._cancel.is_set():
                return CalibrationResult(success=False, message='Detection cancelled.'), None
            saved = None

            def stopped() -> bool:
                return self._closed or self._cancel.is_set()

            if result.contradiction or (
                result.needs_another_disc and result.offset is None and result.success
            ):
                saved = save_calibration(
                    self._store,
                    device=device,
                    offset=result.offset,
                    disc_id=result.disc_id,
                    matches=result.matches or [],
                    should_cancel=stopped,
                )
            elif result.success and (result.offset is not None or result.matches):
                GLib.idle_add(self._update_progress, 'Saving', 0.98)
                saved = save_calibration(
                    self._store,
                    device=device,
                    offset=result.offset,
                    disc_id=result.disc_id,
                    matches=result.matches
                    if result.matches is not None
                    else ([result.offset] if result.offset is not None else []),
                    should_cancel=stopped,
                )
            if self._closed or self._cancel.is_set():
                return CalibrationResult(success=False, message='Detection cancelled.'), None
            return result, saved

        def on_done(payload) -> None:
            if self._closed:
                return
            self._busy = False
            self._stop_elapsed()
            if hasattr(self._spinner, 'set_spinning'):
                self._spinner.set_spinning(False)
            result, saved = payload
            if self._cancel.is_set() and not result.success:
                self._show_page('intro')
            else:
                self._show_result(device, result, saved)

        run_in_background(work, on_done, name='ready2rip-drive-setup')

    def _update_progress(self, msg: str, frac: float = 0.0) -> bool:
        if self._closed:
            return GLib.SOURCE_REMOVE
        lower = (msg or '').casefold()
        if 'cancel' in lower:
            self._prog_title.set_label(_('Cancelling…'))
            self._prog_status.set_label(_('Stopping detection'))
            return GLib.SOURCE_REMOVE
        step = _progress_step(msg)
        if step != self._step_text:
            self._step_text = step
            self._step_started = time.monotonic()
        self._prog_title.set_label(step)
        self._progress.set_fraction(max(0.0, min(1.0, float(frac))))
        self._refresh_elapsed()
        return GLib.SOURCE_REMOVE

    def _start_elapsed(self) -> None:
        self._stop_elapsed()
        self._elapsed_id = GLib.timeout_add(500, self._on_elapsed_tick)

    def _stop_elapsed(self) -> None:
        if self._elapsed_id is not None:
            GLib.source_remove(self._elapsed_id)
            self._elapsed_id = None

    def _on_elapsed_tick(self) -> bool:
        if self._closed or not self._busy:
            self._elapsed_id = None
            return GLib.SOURCE_REMOVE
        self._refresh_elapsed()
        return GLib.SOURCE_CONTINUE

    def _refresh_elapsed(self) -> None:
        elapsed = time.monotonic() - self._step_started
        if elapsed > 10:
            self._prog_status.set_label(_('{seconds} s').format(seconds=int(elapsed)))
        else:
            self._prog_status.set_label('')

    def show_confirmed(self, offset: int) -> None:
        self._confirmed_title.set_label(_('Drive Ready'))
        # Translators: {offset} is the signed sample-offset number.
        text = _('Sample offset: {offset}').format(offset=f'{int(offset):+d}')
        listed = self._listed_offset_for_drive()
        if listed is not None and int(listed) == int(offset):
            agrees = _('This matches the drive offset list.')
            text = f'{text}\n{agrees}'
        elif listed is not None:
            text = f'{text}\n' + _('The drive offset list says {offset}.').format(
                offset=f'{int(listed):+d}'
            )
        self._confirmed_desc.set_label(text)
        self._leave_progress('confirmed')

    def show_provisional(self, offset: int) -> None:
        self._provisional_title.set_label(_('Almost Done'))
        # Translators: {offset} is the signed sample-offset number.
        self._provisional_desc.set_label(
            _(
                'Found {offset} on this CD. Insert a second store-bought CD '
                'to confirm, or use this for now.'
            ).format(offset=f'{int(offset):+d}')
        )
        self._leave_progress('provisional')

    def show_problem(self, title: str, message: str) -> None:
        self._result_title.set_label(title)
        text = plain_setup_message(message)
        listed = self._listed_offset_for_drive()
        self._listed_offset = listed
        self._listed_btn.set_visible(listed is not None)
        self._result_manual_btn.set_visible(True)
        if listed is not None:
            text = f'{text}\n' + _('This drive is in the offset list as {offset}.').format(
                offset=f'{int(listed):+d}'
            )
        self._result_desc.set_label(text)
        self._leave_progress('result')

    def _listed_offset_for_drive(self) -> int | None:
        from ready2rip.drive_offsets import lookup_listed_offset

        device = self._device()
        try:
            drives = enumerate_optical_drives(allow_sgio=False)
        except Exception:
            drives = []
        drive = next((item for item in drives if item.device == device), None)
        if drive is None and drives:
            drive = drives[0]
        if drive is None:
            return None
        try:
            return lookup_listed_offset(drive.vendor, drive.model, download=False)
        except Exception:
            return None

    def _on_use_listed(self, *_args) -> None:
        if self._listed_offset is None:
            return
        device = self._device()
        saved = save_calibration(
            self._store,
            device=device,
            offset=int(self._listed_offset),
            source='manual',
        )
        if not saved.success:
            self.show_problem(
                _('Could Not Save Offset'),
                saved.message or _('The selected disc drive is no longer connected.'),
            )
            return
        self.show_confirmed(int(self._listed_offset))

    def _show_result(
        self,
        device: str,
        result: CalibrationResult,
        saved: CalibrationResult | None = None,
    ) -> None:
        if self._closed or self._cancel.is_set():
            return
        if result.contradiction or (
            result.needs_another_disc and result.offset is None and result.success
        ):
            saved = saved or result
            self.show_problem(
                _('Try Another CD'),
                saved.message or result.message or _('Try a different store-bought CD.'),
            )
            return

        if result.success and (result.offset is not None or result.matches):
            saved = saved or result
            if saved.contradiction or (saved.needs_another_disc and saved.offset is None):
                self.show_problem(
                    _('Try Another CD'),
                    saved.message or _('Try a different store-bought CD.'),
                )
                return
            offset = saved.offset if saved.offset is not None else result.offset
            if offset is None:
                self.show_problem(_('Try Another CD'), _('Try a different store-bought CD.'))
                return
            if saved is not None and not saved.success:
                self.show_problem(
                    _('Could Not Detect Offset'),
                    saved.message or _('Could not measure this drive with that CD.'),
                )
                return
            if saved.needs_another_disc or saved.state == 'provisional':
                self.show_provisional(int(offset))
                return
            self.show_confirmed(int(offset))
            return

        self.show_problem(
            _('Could Not Detect Offset'),
            result.message or _('Could not measure this drive with that CD.'),
        )

    def _on_manual(self, *_args) -> None:
        current = self.visible_page()
        self._manual_return = current if current != 'manual' else 'intro'
        snap = self._store.get()
        self._manual_offset.set_value(int(snap.drive_sample_offset))
        self._show_page('manual')

    def _on_save_manual(self, *_args) -> None:
        device = self._device()
        offset = int(self._manual_offset.get_value())
        saved = save_calibration(self._store, device=device, offset=offset, source='manual')
        if not saved.success:
            self.show_problem(
                _('Could Not Save Offset'),
                saved.message or _('The selected disc drive is no longer connected.'),
            )
            return
        self.show_confirmed(offset)
