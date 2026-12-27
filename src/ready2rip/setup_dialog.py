# SPDX-License-Identifier: GPL-3.0-or-later
"""First-run / re-run drive offset detection dialog."""

from __future__ import annotations

import logging
import threading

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
INSERT_DISC_HINT = N_('Insert a regular store-bought CD.')
NOT_IN_DATABASE = N_(
    "This CD wasn't found in the reference database. Try a different store-bought CD."
)

_SETUP_CSS = """
.ready2rip-setup-page {
    padding: 8px 20px 16px 20px;
}
.ready2rip-setup-icon {
    margin-bottom: 4px;
}
"""

_setup_css_provider: Gtk.CssProvider | None = None


def tray_subtitle(state: DriveTrayState | str | None) -> str:
    """User-facing tray state; never a device path."""
    value = state.value if isinstance(state, DriveTrayState) else str(state or '')
    if value == DriveTrayState.DISC_OK.value or value == DriveTrayState.NOT_READY.value:
        return _('Disc inserted')
    if value == DriveTrayState.TRAY_OPEN.value:
        return _('Tray open')
    if value == DriveTrayState.MISSING.value:
        return _('No disc drive connected')
    return _('No disc')


def detect_ready(state: DriveTrayState | str | None) -> bool:
    """Detect is available only when a disc is loaded and the tray is closed."""
    value = state.value if isinstance(state, DriveTrayState) else str(state or '')
    return value == DriveTrayState.DISC_OK.value


def plain_setup_message(message: str) -> str:
    """Turn calibration errors into short, jargon-free dialog copy."""
    text = (message or '').strip()
    lower = text.casefold()
    if not text:
        return _('Could not measure this drive with that CD. Try a different store-bought CD.')
    if 'not in the database' in lower or "wasn't found" in lower or 'not found in' in lower:
        return _(NOT_IN_DATABASE)
    if 'confirm read failed' in lower:
        return text
    if 'accurate rip' in lower or 'accuraterip' in lower:
        if 'lookup failed' in lower or 'network' in lower:
            return _('Could not look up this CD. Check the network and try again.')
        return _(NOT_IN_DATABASE)
    if 'no audio cd' in lower or 'no disc' in lower:
        return _('No audio CD found. Insert a regular store-bought CD.')
    if 'timed out' in lower or 'without a match' in lower:
        return _('Detection took too long. Try a different store-bought CD.')
    if 'could not read' in lower:
        return _('Could not read audio from this CD. Check the disc and try again.')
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

        toolbar = Adw.ToolbarView()
        self._header = Adw.HeaderBar()
        self._header.set_show_title(False)
        self._back_btn = Gtk.Button(icon_name='go-previous-symbolic')
        self._back_btn.set_tooltip_text(_('Back'))
        self._back_btn.add_css_class('flat')
        self._back_btn.connect('clicked', self._on_back)
        self._back_btn.set_visible(False)
        self._header.pack_start(self._back_btn)
        toolbar.add_top_bar(self._header)

        self._stack = Gtk.Stack(vexpand=True, hexpand=True)
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.add_named(self._build_intro(settings), 'intro')
        self._stack.add_named(self._build_progress(), 'progress')
        self._stack.add_named(self._build_confirmed(), 'confirmed')
        self._stack.add_named(self._build_provisional(), 'provisional')
        self._stack.add_named(self._build_result(), 'result')
        self._stack.add_named(self._build_manual(settings), 'manual')

        toolbar.set_content(self._stack)
        self.set_child(toolbar)
        self._refresh_drive_picker()
        self._show_page('intro')
        self.connect('closed', self._on_closed)

    def visible_page(self) -> str:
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
        if self._drive_combo.get_visible():
            self._drive_combo.set_subtitle(subtitle)
        else:
            self._drive_row.set_subtitle(subtitle)
        ready = detect_ready(state) and bool(self._device())
        self._detect_btn.set_sensitive(ready and not self._busy)
        self._intro_hint.set_visible(not ready)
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

        device_group = Adw.PreferencesGroup()
        drive_name = _friendly_label(settings)
        self._drive_row = Adw.ActionRow(title=drive_name)
        self._drive_row.set_subtitle(_('No disc'))
        self._drive_combo = Adw.ComboRow(title=_('Disc Drive'))
        self._drive_combo.set_subtitle(_('No disc'))
        self._drive_combo.connect('notify::selected', self._on_drive_selected)
        device_group.add(self._drive_row)
        device_group.add(self._drive_combo)
        intro.append(device_group)

        self._intro_hint = self._body(_(INSERT_DISC_HINT))
        intro.append(self._intro_hint)

        self._detect_btn = Gtk.Button(label=_('Detect'))
        self._detect_btn.add_css_class('pill')
        self._detect_btn.add_css_class('suggested-action')
        self._detect_btn.set_halign(Gtk.Align.CENTER)
        self._detect_btn.set_margin_top(8)
        self._detect_btn.set_sensitive(False)
        self._detect_btn.connect('clicked', self._on_start)
        intro.append(self._detect_btn)

        manual_btn = Gtk.Button(label=_('Enter Offset Manually'))
        manual_btn.add_css_class('flat')
        manual_btn.set_halign(Gtk.Align.CENTER)
        manual_btn.connect('clicked', self._on_manual)
        intro.append(manual_btn)

        skip_btn = Gtk.Button(label=_('Skip for Now'))
        skip_btn.add_css_class('flat')
        skip_btn.set_halign(Gtk.Align.CENTER)
        skip_btn.connect('clicked', self._on_skip)
        intro.append(skip_btn)
        return intro

    def _build_progress(self) -> Gtk.Box:
        progress = self._page()
        self._spinner = loading_spinner()
        self._spinner.set_halign(Gtk.Align.CENTER)
        self._spinner.set_size_request(32, 32)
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

        self._cancel_btn = Gtk.Button(label=C_('button', 'Cancel'))
        self._cancel_btn.add_css_class('pill')
        self._cancel_btn.set_halign(Gtk.Align.CENTER)
        self._cancel_btn.set_margin_top(12)
        self._cancel_btn.connect('clicked', self._on_cancel)
        progress.append(self._cancel_btn)
        return progress

    def _build_confirmed(self) -> Gtk.Box:
        page = self._page()
        self._confirmed_icon = self._status_icon('emblem-ok-symbolic', 'success')
        page.append(self._confirmed_icon)
        self._confirmed_title = self._heading(_('Drive Ready'))
        page.append(self._confirmed_title)
        self._confirmed_desc = self._body(_('Sample offset: +0'))
        page.append(self._confirmed_desc)
        done_btn = Gtk.Button(label=_('Done'))
        done_btn.add_css_class('pill')
        done_btn.add_css_class('suggested-action')
        done_btn.set_halign(Gtk.Align.CENTER)
        done_btn.set_margin_top(8)
        done_btn.connect('clicked', lambda *_: self.close())
        page.append(done_btn)
        return page

    def _build_provisional(self) -> Gtk.Box:
        page = self._page()
        page.append(self._status_icon('dialog-information-symbolic'))
        self._provisional_title = self._heading(_('Almost Done'))
        page.append(self._provisional_title)
        self._provisional_desc = self._body('')
        page.append(self._provisional_desc)

        second_btn = Gtk.Button(label=_('Check Second CD'))
        second_btn.add_css_class('pill')
        second_btn.add_css_class('suggested-action')
        second_btn.set_halign(Gtk.Align.CENTER)
        second_btn.set_margin_top(8)
        second_btn.connect('clicked', self._on_check_second)
        page.append(second_btn)

        use_btn = Gtk.Button(label=_('Use for Now'))
        use_btn.add_css_class('flat')
        use_btn.set_halign(Gtk.Align.CENTER)
        use_btn.connect('clicked', lambda *_: self.close())
        page.append(use_btn)
        return page

    def _build_result(self) -> Gtk.Box:
        page = self._page()
        page.append(self._status_icon('dialog-warning-symbolic', 'warning'))
        self._result_title = self._heading(_('Could Not Detect Offset'))
        page.append(self._result_title)
        self._result_desc = self._body('')
        page.append(self._result_desc)

        self._retry_btn = Gtk.Button(label=_('Try Another CD'))
        self._retry_btn.add_css_class('pill')
        self._retry_btn.add_css_class('suggested-action')
        self._retry_btn.set_halign(Gtk.Align.CENTER)
        self._retry_btn.set_margin_top(8)
        self._retry_btn.connect('clicked', self._on_retry)
        page.append(self._retry_btn)

        manual_btn = Gtk.Button(label=_('Enter Offset Manually'))
        manual_btn.add_css_class('flat')
        manual_btn.set_halign(Gtk.Align.CENTER)
        manual_btn.connect('clicked', self._on_manual)
        page.append(manual_btn)
        return page

    def _build_manual(self, settings) -> Gtk.Box:
        manual = self._page()
        manual.append(self._heading(_('Sample Offset')))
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

        save_manual = Gtk.Button(label=_('Save'))
        save_manual.add_css_class('pill')
        save_manual.add_css_class('suggested-action')
        save_manual.set_halign(Gtk.Align.CENTER)
        save_manual.set_margin_top(4)
        save_manual.connect('clicked', self._on_save_manual)
        manual.append(save_manual)
        return manual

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
        self._stack.set_visible_child_name(name)
        manual = name == 'manual'
        self._back_btn.set_visible(manual)
        self._header.set_show_title(manual)
        if manual:
            self._header.set_title_widget(Gtk.Label(label=_('Sample Offset')))
        if name == 'intro' and not self._closed:
            self._start_intro_poll()
        else:
            self._stop_intro_poll()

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
            return
        if many:
            model = Gtk.StringList.new([drive.friendly_name for drive in drives])
            self._updating_drive_picker = True
            self._drive_combo.set_model(model)
            self._drive_combo.set_selected(selected)
            self._updating_drive_picker = False
        else:
            self._drive_row.set_title(drives[0].friendly_name)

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
        self._stop_intro_poll()

    def _cancel_leave_progress(self) -> None:
        if self._leave_progress_id is not None:
            GLib.source_remove(self._leave_progress_id)
            self._leave_progress_id = None

    def _leave_progress(self, page: str) -> None:
        self._cancel_leave_progress()
        self._show_page(page)

    def _on_back(self, *_args) -> None:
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
        self._prog_title.set_label(_('Detecting…'))
        self._prog_status.set_label(_('Starting'))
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
            if hasattr(self._spinner, 'set_spinning'):
                self._spinner.set_spinning(False)
            result, saved = payload
            if self._cancel.is_set() and not result.success:
                self._show_page('intro')
            else:
                self._show_result(device, result, saved)

        run_in_background(work, on_done, name='ready2rip-drive-setup')

    def _update_progress(self, msg: str, _frac: float = 0.0) -> bool:
        if self._closed:
            return GLib.SOURCE_REMOVE
        plain = plain_setup_message(msg) if msg else _('Working…')
        lower = (msg or '').casefold()
        if 'cancel' in lower:
            self._prog_title.set_label(_('Cancelling…'))
            self._prog_status.set_label(_('Stopping detection'))
            return GLib.SOURCE_REMOVE
        if 'extract' in lower or 'reading track' in lower:
            self._prog_title.set_label(_('Reading Track'))
            self._prog_status.set_label(_('Reading audio from the CD'))
        elif 'offset' in lower or 'scanning' in lower or 'checking' in lower:
            self._prog_title.set_label(_('Matching Offsets'))
            self._prog_status.set_label(_('Checking how this drive reads the CD'))
        elif 'database' in lower or 'looking up' in lower:
            self._prog_title.set_label(_('Looking Up Disc'))
            self._prog_status.set_label(_('Looking up this CD'))
        elif 'table of contents' in lower or 'reading disc' in lower:
            self._prog_title.set_label(_('Reading Disc'))
            self._prog_status.set_label(_('Reading the CD'))
        elif 'loading audio' in lower:
            self._prog_title.set_label(_('Reading Track'))
            self._prog_status.set_label(_('Reading audio from the CD'))
        elif 'match found' in lower:
            self._prog_title.set_label(_('Sample Offset Detected'))
            self._prog_status.set_label(_('Match found'))
        else:
            self._prog_title.set_label(_('Detecting…'))
            self._prog_status.set_label(plain if '/dev/' not in plain else _('Working…'))
        return GLib.SOURCE_REMOVE

    def show_confirmed(self, offset: int) -> None:
        self._confirmed_title.set_label(_('Drive Ready'))
        # Translators: {offset} is the signed sample-offset number.
        self._confirmed_desc.set_label(
            _('Sample offset: {offset}').format(offset=f'{int(offset):+d}')
        )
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
        self._result_desc.set_label(plain_setup_message(message))
        self._leave_progress('result')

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
