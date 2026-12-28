# SPDX-License-Identifier: GPL-3.0-or-later
"""Preferences controller: rows, helpers, and settings bindings.

Owns preference widgets and their handlers (NamingSection-style ``load`` /
``refresh``) instead of scattering ``window._*_row`` mutation across the
window. Simple SwitchRows bind through a ``(row, store_key)`` table.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gio, GLib, Gtk

from ready2rip.i18n import _
from ready2rip.icons import apply_icon
from ready2rip.settings import (
    AAC_QUALITIES,
    ALSO_ENCODERS,
    ALSO_FOLDER_LAYOUTS,
    ARTWORK_SIZES,
    DEFAULT_AAC_QUALITY,
    DEFAULT_ARTWORK_MAX_SIZE,
    DEFAULT_MP3_QUALITY,
    DEFAULT_OPUS_BITRATE,
    DEFAULT_VORBIS_QUALITY,
    ENCODERS,
    FLAC_LEVELS,
    MP3_QUALITIES,
    OPUS_BITRATES,
    VORBIS_QUALITIES,
    WAVPACK_LEVELS,
    also_encode_directory_subtitle,
    default_output_directory,
    display_output_directory,
    normalize_aac_quality,
    normalize_also_encode_format,
    normalize_flac_compression,
    normalize_mp3_quality,
    normalize_opus_bitrate,
    normalize_vorbis_quality,
    normalize_wavpack_level,
    opus_bitrate_label,
    quality_row_title,
    sync_gsettings,
    with_default_marker,
)
from ready2rip.tags.artists import ARTIST_STYLES

if TYPE_CHECKING:
    from ready2rip.window import Ready2RipWindow

_T = TypeVar('_T')


class PreferencesController:
    """Owns preference rows and settings handlers for :class:`Ready2RipWindow`."""

    def __init__(self, window: Ready2RipWindow) -> None:
        self.window = window
        self.store = window.store
        self._switch_keys: dict[int, str] = {}
        self._custom_also_directory = ''
        self._flac_levels = [level for level, _label in FLAC_LEVELS]
        self._wavpack_levels = [level for level, _label in WAVPACK_LEVELS]
        self._mp3_qualities = [qid for qid, _label in MP3_QUALITIES]
        self._aac_qualities = [qid for qid, _label in AAC_QUALITIES]
        self._opus_values = list(OPUS_BITRATES)
        self._vorbis_qualities = [qid for qid, _label in VORBIS_QUALITIES]
        self._also_formats = [fid for fid, _label in ALSO_ENCODERS]
        self._also_folders = [fid for fid, _label in ALSO_FOLDER_LAYOUTS]
        self._quality_kind: str | None = None
        self._also_quality_kind: str | None = None

    # —— lifecycle ——

    def build(self) -> None:
        """Build Ripping / Output / Metadata preference rows."""
        from ready2rip.ui.prefs_drive import build_drive_settings
        from ready2rip.ui.prefs_encoding import build_encoding_settings
        from ready2rip.ui.prefs_files import build_files_naming_settings
        from ready2rip.ui.prefs_metadata import build_metadata_rows
        from ready2rip.ui.prefs_ripping import build_ripping_settings

        settings = self.store.get()
        ids = [e[0] for e in ENCODERS]
        build_drive_settings(self, settings)
        build_encoding_settings(self, settings, ids)
        build_files_naming_settings(self, settings)
        build_ripping_settings(self, settings)
        build_metadata_rows(self, settings)

    def load(self, settings: Any | None = None) -> None:
        """Refresh every preference row from *settings* (no store writes)."""
        from ready2rip.ui.prefs_sync import sync_options_from_store

        sync_options_from_store(self.window, settings=settings)

    def refresh(self) -> None:
        """Recompute derived preference UI (encoding visibility, previews)."""
        self._sync_encoding_ui()
        self._refresh_output_row()
        self._refresh_also_directory_row()
        section = getattr(self.window, 'naming_section', None)
        if section is not None:
            section.refresh()

    def build_calibration_row(self) -> None:
        """Detect row on Ripping › Device; Sample offset nests inside the expander."""
        settings = self.store.get()
        self._setup_row = Adw.ExpanderRow(title=_('Detect Sample Offset'))
        self._setup_row.set_tooltip_text(_('Measure how this drive reads a CD'))

        # Status checkmark when calibrated (GNOME: symbolic + success).
        self._setup_ok_icon = Gtk.Image()
        apply_icon(self._setup_ok_icon, 'emblem-ok-symbolic', display=self.window.get_display())
        self._setup_ok_icon.set_valign(Gtk.Align.CENTER)
        self._setup_ok_icon.add_css_class('success')
        self._setup_ok_icon.set_visible(False)
        self._setup_row.add_suffix(self._setup_ok_icon)

        # Action: text button, or compact grey optical icon when complete.
        self._setup_btn = Gtk.Button(label=_('Detect…'))
        self._setup_btn.set_valign(Gtk.Align.CENTER)
        self._setup_btn.connect('clicked', self.window.present_drive_setup)
        self._setup_row.add_suffix(self._setup_btn)

        status = (
            # Translators: {drive} is the drive name the offset was measured on.
            _('Configured for {drive}').format(
                drive=settings.drive_offset_device or _('this drive')
            )
            if settings.drive_offset_configured
            else _('Not calibrated yet')
        )
        self._offset_row = Adw.SpinRow(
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
        self._offset_row.set_tooltip_text(status)
        self._syncing_offset = False
        self._offset_row.connect('changed', self._on_offset_changed)
        self._setup_row.add_row(self._offset_row)

        self.window.device_group.add(self._setup_row)
        self.update_calibration_row()

    def update_calibration_row(self) -> None:
        """Refresh detect expander: title, check, and detect button style."""
        from ready2rip.drive_profiles import (
            STATE_CONFIRMED,
            STATE_PROVISIONAL,
            calibration_subtitle,
            parse_drive_profiles,
            resolved_offset,
        )

        settings = self.store.get()
        data = parse_drive_profiles(settings.drive_profiles)
        profile = (data.get('profiles') or {}).get(data.get('selected') or '')
        subtitle = calibration_subtitle(profile)
        _off, _src, state = resolved_offset(profile)
        done = state == STATE_CONFIRMED
        btn = self._setup_btn
        row = self._setup_row

        for cls in ('suggested-action', 'flat', 'circular', 'ready2rip-setup-icon'):
            btn.remove_css_class(cls)

        row.set_title(_('Detect Sample Offset'))
        row.set_subtitle(subtitle)
        if done:
            self._setup_ok_icon.set_visible(True)
            apply_icon(btn, 'media-optical-symbolic', display=self.window.get_display())
            btn.add_css_class('flat')
            btn.add_css_class('circular')
            btn.add_css_class('ready2rip-setup-icon')
            btn.set_tooltip_text(_('Detect the sample offset again'))
        else:
            self._setup_ok_icon.set_visible(state == STATE_PROVISIONAL)
            btn.set_icon_name('')
            btn.set_label(_('Detect…'))
            btn.add_css_class('suggested-action')
            btn.set_tooltip_text(_('Detect the sample offset for this drive'))
        self._offset_row.set_tooltip_text(subtitle)
        self._sync_offset_row(settings.drive_sample_offset)

    def _sync_offset_row(self, offset: int) -> None:
        """Show *offset* on the Sample Offset row without saving a manual value."""
        row = getattr(self, '_offset_row', None)
        if row is None:
            return
        value = int(offset)
        if int(row.get_value()) == value:
            return
        self._syncing_offset = True
        try:
            row.set_value(value)
        finally:
            self._syncing_offset = False

    def refresh_drive_picker(self) -> None:
        """Rebuild the Disc Drive row for 0 / 1 / 2+ connected drives."""
        from ready2rip.disc.enumerate import enumerate_optical_drives, tray_state_subtitle
        from ready2rip.ui.prefs_drive import drive_picker_kind

        window = self.window
        drives = enumerate_optical_drives(allow_sgio=False)
        kind = drive_picker_kind(len(drives))
        settings = self.store.get()
        selected = None
        for drive in drives:
            if drive.device == settings.device:
                selected = drive
                break
        if selected is None and drives:
            selected = drives[0]

        old = getattr(self, '_device_row', None)
        old_kind = getattr(self, '_drive_picker_kind', None)
        if old is not None and old_kind == kind:
            self._apply_drive_picker_state(drives, selected)
            return

        if old is not None:
            try:
                window.device_group.remove(old)
            except Exception:
                pass

        if kind == 'none':
            row = Adw.ActionRow(title=_('Disc Drive'))
            row.set_subtitle(_('No disc drive connected'))
        elif kind == 'one':
            drive = drives[0]
            row = Adw.ActionRow(title=drive.friendly_name)
            row.set_subtitle(self._drive_live_subtitle(drive.device, tray_state_subtitle))
        else:
            row = Adw.ComboRow(title=_('Disc Drive'))
            labels = [d.label or d.friendly_name for d in drives]
            row.set_model(Gtk.StringList.new(labels))
            if selected is not None:
                try:
                    row.set_selected(drives.index(selected))
                except ValueError:
                    row.set_selected(0)
            handler = row.connect('notify::selected', self._on_drive_combo_changed)
            self._drive_combo_handler = handler
            self._drive_combo_devices = [d.device for d in drives]
            if selected is not None:
                row.set_subtitle(self._drive_live_subtitle(selected.device, tray_state_subtitle))

        self._device_row = row
        self._drive_picker_kind = kind
        self._drive_picker_devices = [d.device for d in drives]
        # Keep the picker above Detect / Overread.
        window.device_group.add(row)
        setup = getattr(self, '_setup_row', None)
        overread = getattr(self, '_overread_row', None)
        if setup is not None:
            try:
                window.device_group.remove(setup)
                window.device_group.add(setup)
            except Exception:
                pass
        if overread is not None:
            try:
                window.device_group.remove(overread)
                window.device_group.add(overread)
            except Exception:
                pass

    def _drive_live_subtitle(self, device: str, tray_state_subtitle) -> str:
        status = getattr(self.window, '_drive_status', None)
        if status is not None and getattr(status, 'device', None) == device:
            return tray_state_subtitle(status.state.value)
        last = getattr(self.window, '_last_tray_state', None)
        if last is not None and getattr(self.window, '_device', None) == device:
            return tray_state_subtitle(last.value)
        return _('Checking…')

    def _apply_drive_picker_state(self, drives, selected) -> None:
        from ready2rip.disc.enumerate import tray_state_subtitle

        row = self._device_row
        if row is None:
            return
        kind = getattr(self, '_drive_picker_kind', 'none')
        if kind == 'none':
            row.set_title(_('Disc Drive'))
            row.set_subtitle(_('No disc drive connected'))
            return
        if kind == 'one' and drives:
            drive = drives[0]
            row.set_title(drive.friendly_name)
            row.set_subtitle(self._drive_live_subtitle(drive.device, tray_state_subtitle))
            return
        if kind == 'many':
            labels = [d.label or d.friendly_name for d in drives]
            devices = [d.device for d in drives]
            if devices != getattr(self, '_drive_picker_devices', None):
                row.set_model(Gtk.StringList.new(labels))
                self._drive_picker_devices = devices
                self._drive_combo_devices = devices
            if selected is not None and selected.device in devices:
                idx = devices.index(selected.device)
                if int(row.get_selected()) != idx:
                    handler = getattr(self, '_drive_combo_handler', None)
                    if handler is not None:
                        row.handler_block(handler)
                    row.set_selected(idx)
                    if handler is not None:
                        row.handler_unblock(handler)
            if selected is not None:
                row.set_subtitle(self._drive_live_subtitle(selected.device, tray_state_subtitle))

    def _on_drive_combo_changed(self, row: Adw.ComboRow, *_args) -> None:
        devices = getattr(self, '_drive_combo_devices', [])
        idx = int(row.get_selected())
        if not (0 <= idx < len(devices)):
            return
        device = devices[idx]
        self.store.update(device=device)
        self.window.set_device(device)
        self.window.refresh_disc(from_monitor=False)
        self.update_calibration_row()
        self.window.update_overread_row()
        note_ready = getattr(self.window, '_note_drive_offset_ready', None)
        if callable(note_ready):
            note_ready()

    # —— row helpers ——

    @staticmethod
    def add_pref(group: Adw.PreferencesGroup, row: Gtk.Widget) -> None:
        group.add(row)

    @staticmethod
    def set_feature_expander(row: Adw.ExpanderRow, enabled: bool) -> None:
        """Keep enable-switch expanders in lockstep (no orphan open bodies)."""
        enabled = bool(enabled)
        row.set_enable_expansion(enabled)
        row.set_expanded(enabled)

    @staticmethod
    def select_combo(row: Adw.ComboRow, values: Sequence[_T], value: _T) -> None:
        try:
            row.set_selected(values.index(value))
        except ValueError:
            row.set_selected(0)

    def folder_browse_button(self, on_clicked) -> Gtk.Button:
        btn = Gtk.Button()
        apply_icon(btn, 'folder-open-symbolic', display=self.window.get_display())
        btn.add_css_class('flat')
        btn.set_valign(Gtk.Align.CENTER)
        btn.set_tooltip_text(_('Choose Folder'))
        btn.connect('clicked', on_clicked)
        return btn

    def make_switch_row(
        self,
        *,
        title: str,
        active: bool,
        handler=None,
        store_key: str | None = None,
        tooltip: str = '',
    ) -> Adw.SwitchRow:
        row = Adw.SwitchRow(title=title, active=active)
        if tooltip:
            row.set_tooltip_text(tooltip)
        if store_key is not None:
            self._switch_keys[id(row)] = store_key
            row.connect('notify::active', self._on_bound_switch_toggled)
        elif handler is not None:
            row.connect('notify::active', handler)
        return row

    def make_feature_expander(
        self,
        *,
        title: str,
        enabled: bool,
        handler,
        tooltip: str = '',
        subtitle: str = '',
    ) -> Adw.ExpanderRow:
        row = Adw.ExpanderRow(title=title)
        if subtitle:
            row.set_subtitle(subtitle)
        if tooltip:
            row.set_tooltip_text(tooltip)
        row.set_show_enable_switch(True)
        self.set_feature_expander(row, enabled)
        row.connect('notify::enable-expansion', handler)
        return row

    def apply_feature_enable(
        self,
        row: Adw.ExpanderRow,
        store_key: str,
        *,
        after: Callable[[bool], None] | None = None,
    ) -> bool:
        """Persist an enable-switch expander and keep expand state matched."""
        enabled = bool(row.get_enable_expansion())
        self.store.update(**{store_key: enabled})
        if row.get_expanded() != enabled:
            row.set_expanded(enabled)
        if after is not None:
            after(enabled)
        return enabled

    def _on_bound_switch_toggled(self, row: Adw.SwitchRow, *_args) -> None:
        key = self._switch_keys.get(id(row))
        if not key:
            return
        self.store.update(**{key: row.get_active()})
        if key == 'write_cue_file' and row.get_active():
            self.window.toast(_('Write CUE on — sheet saved with the rip'))

    # —— quality combos ——

    def _primary_encode_format(self) -> str:
        idx = self._encoder_row.get_selected()
        if 0 <= idx < len(ENCODERS):
            return ENCODERS[idx][0]
        return (self.store.get().encode_format or 'flac').strip().lower()

    def _quality_model_for(self, fmt: str) -> tuple[list[str], int]:
        """Return (labels, selected_index) for a codec quality combo."""
        settings = self.store.get()
        if fmt == 'flac':
            labels = [_(label) for _level, label in FLAC_LEVELS]
            selected = self._flac_levels.index(
                normalize_flac_compression(settings.flac_compression)
            )
            return labels, selected
        if fmt == 'wavpack':
            labels = [_(label) for _level, label in WAVPACK_LEVELS]
            try:
                selected = self._wavpack_levels.index(
                    normalize_wavpack_level(settings.wavpack_compression)
                )
            except ValueError:
                selected = (
                    self._wavpack_levels.index('high') if 'high' in self._wavpack_levels else 0
                )
            return labels, selected
        if fmt == 'mp3':
            labels = [
                with_default_marker(_(label), qid == DEFAULT_MP3_QUALITY)
                for qid, label in MP3_QUALITIES
            ]
            selected = self._mp3_qualities.index(normalize_mp3_quality(settings.mp3_quality))
            return labels, selected
        if fmt == 'aac':
            labels = [
                with_default_marker(_(label), qid == DEFAULT_AAC_QUALITY)
                for qid, label in AAC_QUALITIES
            ]
            selected = self._aac_qualities.index(normalize_aac_quality(settings.aac_quality))
            return labels, selected
        if fmt == 'opus':
            labels = [
                with_default_marker(opus_bitrate_label(r), r == DEFAULT_OPUS_BITRATE)
                for r in self._opus_values
            ]
            bitrate = normalize_opus_bitrate(settings.opus_bitrate)
            selected = self._opus_values.index(bitrate) if bitrate in self._opus_values else 0
            return labels, selected
        if fmt == 'vorbis':
            labels = [
                with_default_marker(_(label), qid == DEFAULT_VORBIS_QUALITY)
                for qid, label in VORBIS_QUALITIES
            ]
            selected = self._vorbis_qualities.index(
                normalize_vorbis_quality(settings.vorbis_quality)
            )
            return labels, selected
        return [], 0

    def _fill_quality_combo(
        self,
        row: Adw.ComboRow,
        fmt: str,
        *,
        kind_attr: str,
        handler,
    ) -> None:
        if fmt in ('', 'wav', 'aiff', 'alac'):
            row.set_visible(False)
            row.set_sensitive(False)
            row.set_subtitle('')
            setattr(self, kind_attr, None)
            return
        row.set_visible(True)
        row.set_sensitive(True)
        row.set_title(quality_row_title(fmt))
        row.set_subtitle('')
        current_kind = getattr(self, kind_attr)
        labels, selected = self._quality_model_for(fmt)
        row.handler_block_by_func(handler)
        try:
            if current_kind != fmt:
                row.set_model(Gtk.StringList.new(labels))
                setattr(self, kind_attr, fmt)
            row.set_selected(selected)
        finally:
            row.handler_unblock_by_func(handler)

    def _also_encode_format(self) -> str:
        idx = self._also_format_row.get_selected()
        if 0 <= idx < len(self._also_formats):
            return self._also_formats[idx]
        return normalize_also_encode_format(self.store.get().also_encode_format)

    def _sync_encoding_ui(self) -> None:
        self._fill_quality_combo(
            self._quality_row,
            self._primary_encode_format(),
            kind_attr='_quality_kind',
            handler=self._on_quality_changed,
        )
        also_on = bool(self._also_encode_row.get_enable_expansion())
        also_fmt = self._also_encode_format()
        folder_idx = self._also_folder_row.get_selected()
        folder_id = (
            self._also_folders[folder_idx]
            if 0 <= folder_idx < len(self._also_folders)
            else 'format_subdir'
        )
        show_also_dir = also_on and folder_id == 'custom_folder'
        self._also_directory_row.set_visible(show_also_dir)
        self._also_directory_row.set_sensitive(show_also_dir)
        if also_on:
            self._fill_quality_combo(
                self._also_quality_row,
                also_fmt,
                kind_attr='_also_quality_kind',
                handler=self._on_also_quality_changed,
            )
            self._also_format_row.set_sensitive(True)
            self._also_quality_row.set_sensitive(True)
            self._also_folder_row.set_sensitive(True)
        self._also_format_row.set_subtitle('')
        self.window.sync_copy_image_ui()

    def _apply_quality_selection(self, fmt: str, index: int) -> None:
        if fmt == 'flac' and 0 <= index < len(self._flac_levels):
            self.store.update(flac_compression=self._flac_levels[index])
        elif fmt == 'wavpack' and 0 <= index < len(self._wavpack_levels):
            self.store.update(wavpack_compression=self._wavpack_levels[index])
        elif fmt == 'mp3' and 0 <= index < len(self._mp3_qualities):
            self.store.update(mp3_quality=self._mp3_qualities[index])
        elif fmt == 'aac' and 0 <= index < len(self._aac_qualities):
            self.store.update(aac_quality=self._aac_qualities[index])
        elif fmt == 'opus' and 0 <= index < len(self._opus_values):
            self.store.update(opus_bitrate=self._opus_values[index])
        elif fmt == 'vorbis' and 0 <= index < len(self._vorbis_qualities):
            self.store.update(vorbis_quality=self._vorbis_qualities[index])

    def _choose_folder(
        self,
        title: str,
        current: str,
        on_path: Callable[[str], None],
    ) -> None:
        dialog = Gtk.FileDialog(title=title)
        if hasattr(dialog, 'set_initial_folder'):
            try:
                dialog.set_initial_folder(Gio.File.new_for_path(current))
            except GLib.Error:
                pass

        def on_done(dlg: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
            try:
                folder = dlg.select_folder_finish(result)
            except GLib.Error:
                return
            if folder is None:
                return
            path = folder.get_path()
            if not path:
                return
            on_path(path)

        dialog.select_folder(self.window, None, on_done)

    def _refresh_output_row(self) -> None:
        row = getattr(self, '_output_row', None)
        if row is None:
            return
        settings = self.store.get()
        path = str(settings.resolved_output_directory())
        is_default = self.store.output_directory_is_default()
        label = display_output_directory(path)
        if is_default:
            row.set_subtitle(
                _('Music folder · {path}').format(path=label) if label else _('Music folder')
            )
        else:
            row.set_subtitle(label)
        row.set_tooltip_text(path)
        reset = getattr(self, '_output_reset_button', None)
        if reset is not None:
            reset.set_visible(not is_default)

    def _on_reset_output_folder(self, *_args) -> None:
        self.store.update(output_directory='')
        self._refresh_output_row()
        self._refresh_also_directory_row()

    def _on_choose_output_folder(self, *_args) -> None:
        current = str(self.store.get().resolved_output_directory())

        def on_path(path: str) -> None:
            value = '' if path.rstrip('/') == default_output_directory().rstrip('/') else path
            self.store.update(output_directory=value)
            self._refresh_output_row()
            self._refresh_also_directory_row()

        self._choose_folder(_('Output Folder'), current, on_path)

    def _refresh_naming_preview(self) -> None:
        section = getattr(self.window, 'naming_section', None)
        if section is not None:
            section.refresh()

    def _on_artist_style_changed(self, row: Adw.ComboRow, *_args) -> None:
        idx = row.get_selected()
        styles = getattr(self, '_artist_styles', [sid for sid, _ in ARTIST_STYLES])
        if 0 <= idx < len(styles):
            self.store.update(artist_style=styles[idx])
            self._refresh_naming_preview()

    def _on_existing_files_changed(self, row: Adw.ComboRow, *_args) -> None:
        idx = row.get_selected()
        if 0 <= idx < len(self._existing_files):
            self.store.update(existing_files=self._existing_files[idx])

    def _on_encoder_changed(self, row: Adw.ComboRow, *_args) -> None:
        idx = row.get_selected()
        if 0 <= idx < len(ENCODERS):
            fmt = ENCODERS[idx][0]
            self.store.update(encode_format=fmt)
            self._sync_encoding_ui()
            self._refresh_naming_preview()

    def _on_quality_changed(self, row: Adw.ComboRow, *_args) -> None:
        fmt = self._quality_kind or self._primary_encode_format()
        self._apply_quality_selection(fmt, row.get_selected())

    def _on_also_encode_toggled(self, row: Adw.ExpanderRow, *_args) -> None:
        self.apply_feature_enable(row, 'also_encode', after=lambda _on: self._sync_encoding_ui())

    def _on_also_format_changed(self, row: Adw.ComboRow, *_args) -> None:
        idx = row.get_selected()
        if 0 <= idx < len(self._also_formats):
            self.store.update(also_encode_format=self._also_formats[idx])
            self._also_quality_kind = None
            self._sync_encoding_ui()

    def _on_also_quality_changed(self, row: Adw.ComboRow, *_args) -> None:
        fmt = self._also_quality_kind or self._also_encode_format()
        self._apply_quality_selection(fmt, row.get_selected())

    def _on_also_folder_changed(self, row: Adw.ComboRow, *_args) -> None:
        idx = row.get_selected()
        if not (0 <= idx < len(self._also_folders)):
            return
        folder_id = self._also_folders[idx]
        self.store.update(also_encode_folder=folder_id)
        if folder_id == 'custom_folder':
            remembered = (self._custom_also_directory or '').strip()
            if remembered:
                self.store.update(also_encode_directory=remembered)
            self._refresh_also_directory_row()
        self._sync_encoding_ui()

    def _refresh_also_directory_row(self) -> None:
        row = getattr(self, '_also_directory_row', None)
        if row is None:
            return
        settings = self.store.get()
        raw = (self._custom_also_directory or settings.also_encode_directory or '').strip()
        output = str(settings.resolved_output_directory())
        subtitle, pinned = also_encode_directory_subtitle(raw, output)
        row.set_subtitle(subtitle)
        row.set_tooltip_text(str(Path(raw).expanduser()) if pinned else output)
        reset = getattr(self, '_also_directory_reset_button', None)
        if reset is not None:
            reset.set_visible(pinned)

    def _on_reset_also_directory(self, *_args) -> None:
        self._custom_also_directory = ''
        self.store.update(also_encode_directory='')
        self._refresh_also_directory_row()

    def _on_choose_also_directory(self, *_args) -> None:
        current = str(self.store.get().resolved_also_encode_directory())

        def on_path(path: str) -> None:
            output = str(self.store.get().resolved_output_directory())
            value = '' if path.rstrip('/') == output.rstrip('/') else path
            self._custom_also_directory = value
            self.store.update(also_encode_directory=value)
            self._refresh_also_directory_row()

        self._choose_folder(_('Portable Copy Folder'), current, on_path)

    def _on_offset_changed(self, row: Adw.SpinRow) -> None:
        if getattr(self, '_syncing_offset', False):
            return
        device = self.window.current_device
        self.store.update(
            drive_sample_offset=int(row.get_value()),
            drive_offset_configured=True,
            drive_offset_device=device,
        )
        sync_gsettings()
        self.update_calibration_row()
        self.window.update_overread_row()
        if not bool(self.store.get().drive_overread_probed):
            self.window.schedule_overread_probe()
        note_ready = getattr(self.window, '_note_drive_offset_ready', None)
        if callable(note_ready):
            note_ready()

    def _on_mb_toggled(self, row: Adw.ExpanderRow, *_args) -> None:
        self.apply_feature_enable(row, 'use_musicbrainz')

    def _on_tag_detail_changed(self, row: Adw.ComboRow, *_args) -> None:
        from ready2rip.settings import normalize_tag_detail

        idx = int(row.get_selected())
        details = getattr(self, '_tag_details', ['standard', 'complete'])
        detail = normalize_tag_detail(details[idx] if 0 <= idx < len(details) else 'standard')
        self.store.update(tag_detail=detail)
        self.window.rebuild_tracks_preserving_selection()

    def _on_rip_mode_changed(self, row: Adw.ComboRow, *_args) -> None:
        from ready2rip.settings_defs import normalize_rip_mode

        idx = int(row.get_selected())
        modes = getattr(self, '_rip_modes', ['archival', 'recovery', 'burst'])
        mode = normalize_rip_mode(modes[idx] if 0 <= idx < len(modes) else 'archival')
        self.store.update(rip_mode=mode)
        self._sync_rip_mode_sensitivity(mode)

    def _on_copy_image_toggled(self, row: Adw.SwitchRow, *_args) -> None:
        self.store.update(copy_image=row.get_active())
        self.window.sync_copy_image_ui()
        if row.get_active():
            self.window.toast(_('Copy Image is on — the rip writes one continuous disc image'))

    def _on_fetch_lyrics_toggled(self, row: Adw.ExpanderRow, *_args) -> None:
        enabled = self.apply_feature_enable(row, 'fetch_lyrics')
        self.window.refresh_lyrics_indicators()
        if not enabled:
            return
        self.store.update(embed_lyrics=True)
        self.window.start_lyrics_fetch_if_ready()

    def _on_lyrics_mode_changed(self, row: Adw.ComboRow, *_args) -> None:
        idx = row.get_selected()
        if 0 <= idx < len(self._lyrics_save_modes):
            self.store.update(lyrics_save_mode=self._lyrics_save_modes[idx])

    def _on_ar_toggled(self, row: Adw.SwitchRow, *_args) -> None:
        from ready2rip.settings_defs import normalize_rip_mode

        self.store.update(verify_accuraterip=bool(row.get_active()))
        self._sync_rip_mode_sensitivity(normalize_rip_mode(self.store.get().rip_mode))

    def _on_recovery_timeout_changed(self, row: Adw.ComboRow, *_args) -> None:
        from ready2rip.settings_defs import normalize_recovery_timeout_minutes

        values = getattr(self, '_recovery_timeout_values', [10, 20, 30, 0])
        idx = int(row.get_selected())
        minutes = values[idx] if 0 <= idx < len(values) else 20
        self.store.update(
            recovery_track_timeout_minutes=normalize_recovery_timeout_minutes(minutes)
        )

    def _sync_rip_mode_sensitivity(self, rip_mode: str) -> None:
        secure = rip_mode == 'archival'
        recovery = rip_mode == 'recovery'
        for attr, shown in (
            ('_always_test_and_copy_row', secure),
            ('_stop_on_failed_track_row', secure),
            ('_recovery_timeout_row', recovery),
        ):
            row = getattr(self, attr, None)
            if row is None:
                continue
            row.set_visible(shown)
            row.set_sensitive(shown)

    def _on_auto_rip_toggled(self, row: Adw.SwitchRow, *_args) -> None:
        self.store.update(auto_rip=row.get_active())
        if row.get_active():
            self.window.toast(_('Auto-rip on — insert a disc to start'))
        else:
            self.window.clear_auto_rip_pending()

    def _after_embed_toggle(self, _enabled: bool) -> None:
        win = self.window
        if self.store.get().wants_embed_artwork() and win.artwork is not None:
            win.prepare_embed_artwork()
        win.update_cover_size_label()

    def _on_embed_lossy_toggled(self, row: Adw.ExpanderRow, *_args) -> None:
        self.apply_feature_enable(row, 'embed_artwork', after=self._after_embed_toggle)

    def _on_embed_lossless_toggled(self, row: Adw.ExpanderRow, *_args) -> None:
        self.apply_feature_enable(row, 'embed_artwork_lossless', after=self._after_embed_toggle)

    def _select_art_size_row(
        self,
        row: Adw.ComboRow,
        size: int,
        *,
        values: list[int] | None = None,
    ) -> None:
        opts = (
            values
            or getattr(self, '_art_size_values_lossy', None)
            or [px for px, _label in ARTWORK_SIZES]
        )
        try:
            row.set_selected(opts.index(int(size)))
        except ValueError:
            try:
                row.set_selected(opts.index(DEFAULT_ARTWORK_MAX_SIZE))
            except ValueError:
                row.set_selected(max(0, len(opts) - 1))

    def _on_fetch_art_toggled(self, row: Adw.ExpanderRow, *_args) -> None:
        def after(enabled: bool) -> None:
            if enabled:
                self.window.start_artwork_fetch_if_missing()

        self.apply_feature_enable(row, 'fetch_artwork', after=after)

    def _on_art_itunes_toggled(self, row: Adw.SwitchRow, *_args) -> None:
        self.store.update(artwork_source_itunes=row.get_active())
        self.window.maybe_refetch_artwork()

    def _on_art_caa_toggled(self, row: Adw.SwitchRow, *_args) -> None:
        self.store.update(artwork_source_caa=row.get_active())
        self.window.maybe_refetch_artwork()

    def _on_art_size_lossy_changed(self, row: Adw.ComboRow, *_args) -> None:
        idx = row.get_selected()
        values = self._art_size_values_lossy
        if 0 <= idx < len(values):
            self.store.update(artwork_max_size=values[idx])
            self._refresh_embed_after_size_change(kind='lossy')

    def _on_art_size_lossless_changed(self, row: Adw.ComboRow, *_args) -> None:
        idx = row.get_selected()
        values = self._art_size_values_lossless
        if 0 <= idx < len(values):
            self.store.update(artwork_max_size_lossless=values[idx])
            self._refresh_embed_after_size_change(kind='lossless')

    def _refresh_embed_after_size_change(self, *, kind: str) -> None:
        win = self.window
        if win.artwork is None:
            return
        win.prepare_embed_artwork()
        win.update_cover_size_label()
        emb = win.artwork_embed if kind == 'lossy' else win.artwork_embed_lossless
        if emb is not None and win.artwork is not None:
            # Translators: {kind} is Portable or Archive; sizes are pixels.
            kind_label = _('Portable') if kind == 'lossy' else _('Archive')
            win.toast(
                _(
                    '{kind} embed size set to {width}×{height} '
                    '(from {src_width}×{src_height} source)'
                ).format(
                    kind=kind_label,
                    width=emb.width,
                    height=emb.height,
                    src_width=win.artwork.width,
                    src_height=win.artwork.height,
                )
            )
