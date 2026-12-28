# SPDX-License-Identifier: GPL-3.0-or-later
"""Drive monitor and disc probing for Ready2RipWindow."""

from __future__ import annotations

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

import logging
from typing import TYPE_CHECKING

from gi.repository import GLib

from ready2rip.disc.discid_util import identifiers_from_disc
from ready2rip.disc.drive_status import (
    DriveTrayState,
    empty_tray_copy,
    query_drive_status,
)
from ready2rip.disc.probe import probe_disc
from ready2rip.drive_setup import drive_offset_is_applied, needs_drive_setup
from ready2rip.i18n import _, ngettext
from ready2rip.icons import apply_icon
from ready2rip.setup_dialog import DriveSetupDialog
from ready2rip.startup_gate import RipKind
from ready2rip.ui.async_util import run_in_background
from ready2rip.ui.window_collaborator import WindowCollaborator, host_widget

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ready2rip.disc.discid_util import DiscIdentifiers
    from ready2rip.disc.drive_status import DriveStatus
    from ready2rip.disc.probe import DiscInfo


class DriveMonitor(WindowCollaborator):
    def _start_async_probe(
        self,
        device: str,
        *,
        reason: str = 'refresh',
        from_monitor: bool = False,
    ) -> None:
        """Probe tray + TOC + drive info off the GTK thread, then update UI."""
        self._probe_generation += 1
        generation = self._probe_generation
        self._probe_in_flight = True
        # Keep the empty-state page honest while the worker reads the drive.
        if self.stack.get_visible_child_name() == 'empty':
            self.status_page.set_title(_('Reading Disc'))
            self.status_page.set_description(
                _('Reading the disc…\nThis can take a few seconds after you insert a CD.')
            )

        def work():
            status: DriveStatus | None = None
            info: DiscInfo | None = None
            ids: DiscIdentifiers | None = None
            err: str | None = None
            try:
                status = query_drive_status(device)
                if status.state not in (
                    DriveTrayState.TRAY_OPEN,
                    DriveTrayState.NO_DISC,
                    DriveTrayState.MISSING,
                ):
                    info = probe_disc(device)
                    if info is not None and info.tracks:
                        # TOC-only IDs — never re-open the device here.
                        ids = identifiers_from_disc(info)
            except Exception as exc:
                log.exception('Background disc probe failed (%s)', reason)
                err = str(exc)
            return status, info, ids, err

        def on_done(result) -> None:
            # Always clear the in-flight flag, even for superseded generations.
            self._probe_in_flight = False
            if generation != self._probe_generation:
                return
            status, info, ids, err = result
            try:
                if err is not None or status is None:
                    self.status_page.set_title(_('Drive Probe Failed'))
                    self.status_page.set_description(
                        _('{error}\nConnect a disc drive and try again.').format(
                            error=err or _('Unknown error')
                        )
                    )
                else:
                    self._apply_probe_result(
                        device,
                        status,
                        info,
                        ids,
                        from_monitor=from_monitor,
                    )
                if reason == 'startup':
                    self._start_drive_monitor()
            except Exception:
                log.exception('Disc probe UI update failed (%s)', reason)
                if reason == 'startup':
                    self._start_drive_monitor()

        run_in_background(work, on_done, name=f'ready2rip-probe-{reason}', owner=self)

    def _drive_poll_interval_ms(self) -> int:
        """Poll faster while waiting for a disc; back off when stable."""
        if self.stack.get_visible_child_name() == 'empty':
            return 750
        state = self._last_tray_state
        if state in (
            DriveTrayState.NOT_READY,
            DriveTrayState.TRAY_OPEN,
            DriveTrayState.NO_DISC,
        ):
            return 750
        return 2000

    def _start_drive_monitor(self) -> None:
        """Poll tray/media state so we notice open trays and new discs."""
        if self._poll_id is not None:
            return
        self._poll_drive(force_refresh=False)
        self._schedule_drive_poll()

    def _schedule_drive_poll(self) -> None:
        if self._poll_id is not None:
            GLib.source_remove(self._poll_id)
            self._poll_id = None
        self._poll_id = GLib.timeout_add(self._drive_poll_interval_ms(), self._on_drive_poll)

    def _on_drive_poll(self) -> bool:
        self._poll_id = None
        self._poll_drive(force_refresh=False)
        self._schedule_drive_poll()
        return GLib.SOURCE_REMOVE

    def _poll_drive(self, *, force_refresh: bool) -> None:
        """Schedule a non-blocking tray check (never ioctl/cdparanoia on GTK thread)."""
        if (
            self._ripping
            or getattr(self, '_rip_art_pending', False)
            or self._probe_in_flight
            or self._poll_in_flight
            or self.startup_gate.setup_dialog_open
        ):
            return
        device = self._current_device()
        self._device = device
        self._poll_generation += 1
        generation = self._poll_generation
        self._poll_in_flight = True
        selected = device

        def work():
            from ready2rip.disc.enumerate import enumerate_optical_drives, pick_active_drive

            try:
                drives = enumerate_optical_drives(allow_sgio=False)
            except Exception as exc:
                log.debug('Drive enumeration failed: %s', exc)
                drives = []
            states: dict[str, str] = {}
            statuses = {}
            for drive in drives:
                try:
                    st = query_drive_status(drive.device)
                except Exception as exc:
                    log.debug('Drive poll failed on %s: %s', drive.device, exc)
                    continue
                statuses[drive.device] = st
                states[drive.device] = st.state.value
            chosen = pick_active_drive(
                drives,
                selected_device=selected,
                tray_states=states,
            )
            if chosen is None:
                return None, {}, selected
            status = statuses.get(chosen.device)
            if status is None:
                try:
                    status = query_drive_status(chosen.device)
                except Exception as exc:
                    log.debug('Drive poll failed: %s', exc)
                    return None, states, chosen.device
            return status, states, chosen.device

        def on_done(payload) -> None:
            self._poll_in_flight = False
            if generation != self._poll_generation:
                return
            if payload is None or self._ripping or self._probe_in_flight:
                return
            status, states, chosen = payload
            prev_device = self._device
            if chosen:
                self._sync_connected_drives(states)
            else:
                self._sync_connected_drives(states)
            if status is None:
                if not states:
                    from ready2rip.disc.drive_status import DriveStatus, DriveTrayState

                    missing = DriveStatus(
                        device='',
                        state=DriveTrayState.MISSING,
                        message=_('No disc drive connected'),
                    )
                    self._handle_drive_poll_result('', missing, force_refresh=True)
                return
            switched = bool(chosen and prev_device and chosen != prev_device)
            self._handle_drive_poll_result(
                chosen or self._current_device(),
                status,
                force_refresh=force_refresh or switched,
            )

        run_in_background(work, on_done, name='ready2rip-drive-poll', owner=self)

    def _handle_drive_poll_result(
        self,
        device: str,
        status: DriveStatus,
        *,
        force_refresh: bool,
    ) -> None:
        """Apply tray poll results on the main thread (no device I/O)."""
        prev = self._last_tray_state
        self._drive_status = status
        state = status.state

        if prev != state or force_refresh:
            self._last_tray_state = state

        empty = empty_tray_copy(state)
        if empty is not None:
            if prev is not state:
                if state is DriveTrayState.TRAY_OPEN or state is DriveTrayState.NO_DISC:
                    self._auto_rip_disc_key = None
                    self.startup_gate.note_disc_removed()
                title, description = empty
                self._clear_disc_ui_for_empty(
                    title=title,
                    description=description,
                )
            return

        if state is DriveTrayState.NOT_READY:
            if prev is not DriveTrayState.NOT_READY:
                if self.stack.get_visible_child_name() == 'empty':
                    self._set_status_page_icon(None)
                    self.status_page.set_title(_('Drive Not Ready'))
                    self.status_page.set_description(
                        _('Waiting for the drive to finish spinning up…')
                    )
            return

        if state is DriveTrayState.DISC_OK:
            need_load = (
                force_refresh
                or prev is not DriveTrayState.DISC_OK
                or self._disc is None
                or self.stack.get_visible_child_name() != 'disc'
            )
            if need_load and not self._probe_in_flight:
                self._refresh_disc(from_monitor=True)

    def _set_status_page_icon(self, icon_name: str | None) -> None:
        """Show a status-page icon, or hide it when *icon_name* is None."""
        if icon_name:
            apply_icon(self.status_page, icon_name, display=self.get_display())
        else:
            self.status_page.set_icon_name(None)

    def _clear_disc_ui_for_empty(
        self,
        *,
        title: str,
        description: str,
        icon_name: str | None = None,
    ) -> None:
        clear_retry = getattr(self, '_clear_retry_state', None)
        if callable(clear_retry):
            clear_retry()
        self._disc = None
        self._ids = None
        self._album = None
        self._disc_release_candidates = None
        self._cancel_metadata_lookup()
        self._accuraterip_results = []
        self._accuraterip_offset = None
        self._verify_display = {}
        self._track_rip_statuses = {}
        self._clear_artwork()
        self.stack.set_visible_child_name('empty')
        self._set_rip_sensitive(False)
        self._set_lookup_controls_sensitive(False)
        self._set_status_page_icon(icon_name)
        self.status_page.set_title(title)
        hint = self._multidisc_insert_hint()
        self.status_page.set_description(hint or description)
        self._rebuild_track_list(None)
        self._fill_album_edit_fields(None)
        self._update_album_header(None, None)

    def _disc_identity_key(self, info: DiscInfo, ids: DiscIdentifiers | None) -> str:
        if ids is not None:
            if ids.musicbrainz_discid:
                return f'mb:{ids.musicbrainz_discid}'
            if ids.freedb_id:
                return f'cddb:{ids.freedb_id}'
        total = sum(t.length_sectors for t in info.tracks)
        return f'toc:{info.device}:{info.track_count}:{total}'

    def _maybe_schedule_auto_rip(self, disc_key: str) -> None:
        gate = self.startup_gate
        settings = self.store.get()
        if not settings.auto_rip:
            return
        if self._ripping or gate.pending_rip is RipKind.AUTO:
            return
        if disc_key == self._auto_rip_disc_key:
            return
        if not gate.ready:
            gate.request_rip(RipKind.AUTO)
            return
        gate.note_auto_rip_scheduled()
        self._toast(_('Auto-rip starting…'))

        def _start() -> bool:
            if not gate.ready:
                gate.request_rip(RipKind.AUTO)
                return GLib.SOURCE_REMOVE
            gate.clear_auto_rip()
            if self._ripping:
                return GLib.SOURCE_REMOVE
            if self._disc is None or not self._disc.tracks:
                return GLib.SOURCE_REMOVE
            key = self._disc_identity_key(self._disc, self._ids)
            if key != disc_key:
                return GLib.SOURCE_REMOVE
            self._auto_rip_disc_key = disc_key
            self._start_rip()
            return GLib.SOURCE_REMOVE

        # Short grace so lookup can start; don't wait the full lookup.
        delay = 1200 if settings.auto_lookup_metadata else 400
        if getattr(self, '_auto_rip_id', None) is not None:
            GLib.source_remove(self._auto_rip_id)
            self._auto_rip_id = None

        def _start_tracked() -> bool:
            self._auto_rip_id = None
            return _start()

        self._auto_rip_id = GLib.timeout_add(delay, _start_tracked)

    def _refresh_disc(self, *, from_monitor: bool = False) -> None:
        """Kick off a background probe (never blocks the GTK main loop)."""
        device = self._sync_connected_drives() or self._current_device()
        self._device = device
        if not from_monitor and self.stack.get_visible_child_name() == 'empty':
            self.status_page.set_title(_('Looking for a Disc'))
            self.status_page.set_description(_('Looking for an audio CD…'))
        self._start_async_probe(
            device,
            reason='refresh',
            from_monitor=from_monitor,
        )

    def _apply_probe_result(
        self,
        device: str,
        status: DriveStatus,
        info: DiscInfo | None,
        ids: DiscIdentifiers | None,
        *,
        from_monitor: bool = False,
    ) -> None:
        """Update UI from an already-completed drive/disc probe (main thread)."""
        settings = self.store.get()
        self._device = device
        self._drive_status = status
        self._last_tray_state = status.state
        previous_disc_id = ''
        if self._disc is not None:
            previous_disc_id = self._disc_identity_key(self._disc, getattr(self, '_ids', None))

        empty = empty_tray_copy(status.state)
        if empty is not None:
            title, description = empty
            self._clear_disc_ui_for_empty(
                title=title,
                description=description,
            )
            return

        self._disc = info
        self._album = None
        self._ids = None
        self._disc_release_candidates = None
        self._cancel_metadata_lookup()
        self._accuraterip_results = []
        self._accuraterip_offset = None
        self._verify_display = {}
        self._clear_artwork()

        if info is None or not info.tracks:
            clear_retry = getattr(self, '_clear_retry_state', None)
            if callable(clear_retry):
                clear_retry()
            self._track_rip_statuses = {}
            self.stack.set_visible_child_name('empty')
            self._set_rip_sensitive(False)
            self._set_lookup_controls_sensitive(False)
            self._set_status_page_icon(None)
            if status.state is DriveTrayState.NOT_READY:
                self.status_page.set_title(_('Drive Not Ready'))
                self.status_page.set_description(
                    _('Waiting for the drive to finish loading the disc…')
                )
            else:
                from ready2rip.util import find_cdparanoia

                if find_cdparanoia() is None:
                    self.status_page.set_title(_('cd-paranoia Required'))
                    self.status_page.set_description(
                        _(
                            'A disc is in the drive, but libcdio-paranoia was not found.\n'
                            'Install it (Debian/Ubuntu: sudo apt install cd-paranoia; '
                            'Fedora: sudo dnf install libcdio-paranoia), then '
                            're-insert the disc or reopen Ready to Rip.'
                        )
                    )
                else:
                    self.status_page.set_title(_('No Audio CD Detected'))
                    self.status_page.set_description(
                        _(
                            'A disc is in the drive, but no audio tracks were found. '
                            'Insert an audio CD.'
                        )
                    )
            self._album = None
            self._rebuild_track_list(None)
            self._fill_album_edit_fields(None)
            self._update_album_header(None, None)
            return

        self._ids = ids if ids is not None else identifiers_from_disc(info)
        current_disc_id = self._disc_identity_key(info, self._ids)
        if previous_disc_id and current_disc_id and previous_disc_id != current_disc_id:
            clear_retry = getattr(self, '_clear_retry_state', None)
            if callable(clear_retry):
                clear_retry()
        if previous_disc_id != current_disc_id:
            self._track_rip_statuses = {}
        self.stack.set_visible_child_name('disc')
        # Switching to the disc page focuses the first EntryRow otherwise.
        self._defer_clear_window_focus()
        self._set_rip_sensitive(not self._ripping)
        self._set_lookup_controls_sensitive(not self._ripping and not self._looking_up)

        # Restore cached metadata for this disc when available.
        cached = self._meta_cache.load(info, self._ids)
        cached_album = cached.album
        cached_art = cached.artwork
        if cached_album is not None and self._meta_cache.has_useful_metadata(cached_album):
            self._album = cached_album
            restored = True
        else:
            self._album = self._blank_album_for_disc(info)
            restored = False

        self._fill_album_edit_fields(self._album)
        self._rebuild_track_list(info)
        self._update_album_header(info, self._album)
        # Disc page was unmapped at launch — force Artwork to match Album now.
        self._on_art_album_geometry()

        # Restore Verify icons when AR was saved with the same drive offset.
        self._accuraterip_results = []
        self._accuraterip_offset = None
        self._verify_display = {}
        offset_now = int(settings.drive_sample_offset)
        if (
            cached.accuraterip
            and cached.accuraterip_offset is not None
            and int(cached.accuraterip_offset) == offset_now
        ):
            self._accuraterip_results = list(cached.accuraterip)
            self._accuraterip_offset = offset_now
            self._verify_display = {int(r.track_number): r for r in self._accuraterip_results}
            self._apply_verify_results_to_rows(ar_results=self._accuraterip_results)

        if cached_art is not None:
            self._art_generation += 1
            self._artwork = cached_art
            self._prepare_embed_artwork()
            self._show_artwork(cached_art, announce=True)

        pending = getattr(self, '_multidisc_continue', None)
        if restored and pending and self._album is not None:
            rid = (self._album.musicbrainz_release_id or '').strip()
            if rid and rid != str(pending.get('release_id') or ''):
                self._multidisc_continue = None

        if restored:
            origin = self._format_metadata_origin(
                self._album.source if self._album is not None else None
            )
            if origin != _('No metadata'):
                self._toast(origin)
            else:
                self._toast(
                    ngettext(
                        'Restored cached metadata · {n} track',
                        'Restored cached metadata · {n} tracks',
                        info.track_count,
                    ).format(n=info.track_count),
                    timeout=3,
                )
        else:
            n_data = len(info.data_tracks)
            if n_data:
                self._toast(
                    ngettext(
                        'Found {n} audio track · {data} data',
                        'Found {n} audio tracks · {data} data',
                        info.track_count,
                    ).format(n=info.track_count, data=n_data),
                    timeout=3,
                )
            else:
                self._toast(
                    ngettext(
                        'Found {n} audio track',
                        'Found {n} audio tracks',
                        info.track_count,
                    ).format(n=info.track_count),
                    timeout=3,
                )

        # Seed / gap-fill from CD-TEXT, MCN, and ISRC on the disc.
        self._start_disc_meta_enrich(force_ui=not restored)

        # Continue the same multi-disc release when the next disc is inserted.
        if not restored and self._start_multidisc_continue():
            pass
        elif settings.auto_lookup_metadata and not restored:
            self._start_metadata_lookup()

        # Auto-rip when a new disc is detected (especially via monitor).
        disc_key = self._disc_identity_key(info, self._ids)
        if settings.auto_rip:
            self._maybe_schedule_auto_rip(disc_key)

    def present_drive_setup(self, *_args) -> None:
        """Show the sample-offset dialog; defer metadata until it closes."""
        self.set_drive_setup_open(True)
        dialog = DriveSetupDialog(self.store)

        def on_closed(*_a) -> None:
            self.sync_options_from_store()
            pending = self.set_drive_setup_open(False)
            saved = not needs_drive_setup(self.store)
            if pending is RipKind.MANUAL:
                if saved:
                    self._start_rip_after_offset_check()
                else:
                    self._toast(_('Calibrate the sample offset before ripping'))
            elif pending is RipKind.AUTO and saved:
                self._start_rip()

        dialog.connect('closed', on_closed)
        dialog.present(host_widget(self))

    def set_drive_setup_open(self, is_open: bool) -> RipKind | None:
        """Block metadata lookup while the drive-setup popup is showing."""
        was_open = self.startup_gate.setup_dialog_open
        pending = None
        if is_open:
            self.startup_gate.open_setup()
        elif was_open:
            pending = self.startup_gate.close_setup(saved=not needs_drive_setup(self.store))
        if was_open and not is_open:
            resume = getattr(self, '_resume_pending_auto_lookup', None)
            if callable(resume):
                resume()
            elif self._pending_auto_lookup:
                self._pending_auto_lookup = False
                self._start_metadata_lookup()
            if not getattr(self, '_closed', False):
                self._poll_drive(force_refresh=True)
        return pending

    def _note_drive_offset_ready(self) -> None:
        """Return the startup gate to READY when the active drive is configured."""
        if not drive_offset_is_applied(self.store) and needs_drive_setup(self.store):
            return
        if not self.startup_gate.mark_ready():
            return
        kind = self.startup_gate.take_ready_rip()
        if kind is RipKind.MANUAL and not getattr(self, '_closed', False):
            self._start_rip()
            return
        disc = getattr(self, '_disc', None)
        if disc is None or not getattr(disc, 'tracks', None):
            return
        if not self.store.get().auto_rip:
            return
        identity = getattr(self, '_disc_identity_key', None)
        if not callable(identity):
            return
        disc_key = identity(disc, getattr(self, '_ids', None))
        if isinstance(disc_key, str):
            self._maybe_schedule_auto_rip(disc_key)
