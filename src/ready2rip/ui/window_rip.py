# SPDX-License-Identifier: GPL-3.0-or-later
"""Rip lifecycle actions for Ready2RipWindow."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ready2rip.ui._window_shared import (
    AccurateRipConfidence,
    Adw,
    ArtworkFetcher,
    DriveTrayState,
    Gio,
    GLib,
    Gtk,
    RipEngine,
    RipResult,
    RipState,
    eject_drive,
    log,
    make_toast,
    needs_drive_setup,
    normalize_existing_files_policy,
    progress_value_text,
    rip_button_state,
    time,
)
from ready2rip.ui.async_util import run_in_background

if TYPE_CHECKING:
    from ready2rip.rip.engine import RipJob, RipProgress

# NOTE: Composed onto Ready2RipWindow — methods use self and mixin globals.

# Confirm Stop only after the rip has been running this long.
_CANCEL_RIP_CONFIRM_AFTER_S = 3.0

_RIP_STATUS_FALLBACK = {
    RipState.REPLAYGAIN: 'Applying ReplayGain…',
    RipState.ENCODING: 'Encoding…',
    RipState.VERIFYING: 'Verifying…',
    RipState.PREPARING: 'Preparing…',
    RipState.RIPPING: 'Extracting…',
}


class RipActionsMixin:
    def _on_eject_clicked(self, *_args) -> None:
        if self._ripping:
            self._toast('Cannot eject while ripping')
            return
        self._eject_disc()

    def _on_rip_clicked(self, *_args) -> None:
        if self._ripping:
            self._request_cancel_rip()
            return
        self._start_rip()

    def _request_cancel_rip(self) -> None:
        """Stop the rip; confirm once it has been running a few seconds."""
        if not self._ripping:
            return
        elapsed = time.monotonic() - self._rip_started_at
        if elapsed < _CANCEL_RIP_CONFIRM_AFTER_S:
            self._cancel_rip_now()
            return
        if self._cancel_rip_dialog is not None:
            return
        dialog = Adw.AlertDialog(
            heading='Stop ripping?',
            body=(
                'Extraction or encoding is already in progress. '
                'Stopping now may leave incomplete files.'
            ),
        )
        dialog.add_response('keep', 'Keep Ripping')
        dialog.add_response('stop', 'Stop')
        dialog.set_response_appearance('stop', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('keep')
        dialog.set_close_response('keep')

        def on_response(_dlg: Adw.AlertDialog, response: str) -> None:
            self._cancel_rip_dialog = None
            if response == 'stop' and self._ripping:
                self._cancel_rip_now()

        self._cancel_rip_dialog = dialog
        dialog.connect('response', on_response)
        dialog.present(self)

    def _cancel_rip_now(self) -> None:
        """Request cancellation of the active rip (no confirm)."""
        if self._rip_engine is not None:
            self._rip_engine.cancel()
        self.rip_title_label.set_label('Ripping Disc')
        self.rip_status_label.set_label('Stopping extraction…')

    def _selected_track_numbers(self) -> list[int]:
        """Tracks with an active checkbox (empty when none are checked)."""
        return [num for num, check in sorted(self._track_checks.items()) if check.get_active()]

    def _start_rip(self) -> None:
        if self._disc is None or not self._disc.tracks:
            self._toast('No disc to rip')
            return

        # Copy Image rips the whole disc; track checkboxes are dimmed and unused.
        if self.store.get().copy_image:
            track_numbers = [t.number for t in self._disc.tracks]
        else:
            track_numbers = self._selected_track_numbers()
            if not track_numbers:
                self._toast('Select at least one track to rip')
                return

        settings = self.store.get()
        if needs_drive_setup(self.store):
            if settings.verify_accuraterip:
                # Hard gate: AccurateRip verify needs a measured offset.
                self._require_offset_calibration()
                return
            # Verification off — offset 0 is fine for an unverified rip.
            self._start_rip_after_offset_check()
            return

        self._start_rip_after_offset_check()

    def _require_offset_calibration(self) -> None:
        """Block rip until the drive sample offset is calibrated."""
        settings = self.store.get()
        targets: list[str] = []
        if settings.verify_accuraterip:
            targets.append('AccurateRip')
        which = ' and '.join(targets) if targets else 'verification'
        dialog = Adw.AlertDialog(
            heading='Sample Offset Required',
            body=(
                f'{which} is on, so this drive needs a measured sample '
                f'offset before ripping. Detect the offset now, or turn off '
                f'{which} in Preferences.'
            ),
        )
        dialog.add_response('cancel', 'Cancel')
        dialog.add_response('detect', 'Detect…')
        dialog.set_response_appearance('detect', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('detect')
        dialog.set_close_response('cancel')

        def on_response(_dlg: Adw.AlertDialog, response: str) -> None:
            if response == 'detect':
                self._pending_rip_after_setup = True
                self.present_drive_setup()

        dialog.connect('response', on_response)
        dialog.present(self)

    def _start_rip_after_offset_check(self) -> None:
        settings = self.store.get()
        if self._disc is None or not self._disc.tracks:
            self._toast('No disc to rip')
            return
        if settings.copy_image:
            track_numbers = [t.number for t in self._disc.tracks]
        else:
            track_numbers = self._selected_track_numbers()
            if not track_numbers:
                self._toast('Select at least one track to rip')
                return

        # Full-res for folder cover; separate embed sizes for lossy / lossless.
        folder_art = self._artwork
        need_art = settings.wants_embed_artwork() or settings.fetch_artwork
        if need_art and folder_art is None and self._album is not None:
            self._show_progress_panel(title='Ripping Disc')
            self.rip_status_label.set_label('Fetching artwork…')
            self._set_progress_fraction(0.0)
            try:
                full = ArtworkFetcher().fetch_best(
                    self._album,
                    sources=self._artwork_source_options(),
                )
                if full is not None:
                    self._artwork = full
                    self._prepare_embed_artwork()
                    folder_art = full
                    self._show_artwork(full, announce=True)
            except Exception:
                log.warning('Artwork fetch before rip failed', exc_info=True)
        elif folder_art is not None and (
            self._artwork_embed is None or self._artwork_embed_lossless is None
        ):
            self._prepare_embed_artwork()

        try:
            from ready2rip.rip.job_build import job_from_settings
            from ready2rip.rip.plan import conflicting_paths

            job = job_from_settings(
                settings,
                track_numbers=track_numbers,
                device=self._current_device(),
                disc=self._disc,
                album=self._album,
                folder_artwork=folder_art,
                artwork_embed=self._artwork_embed,
                artwork_embed_lossless=self._artwork_embed_lossless,
            )
        except ValueError as exc:
            self._toast(str(exc))
            self._ripping = False
            self._set_ripping_ui(False)
            return

        policy = normalize_existing_files_policy(job.existing_files)
        if policy == 'ask':
            planner = RipEngine()
            conflicts = conflicting_paths(planner.planned_audio_paths(job))
            if conflicts:
                self._confirm_overwrite_then_rip(job, conflicts)
                return

        self._begin_rip_job(job)

    def _confirm_overwrite_then_rip(self, job: RipJob, conflicts: list[Path]) -> None:
        """Ask before replacing existing outputs (Existing Files → Ask)."""
        n = len(conflicts)
        sample = ', '.join(p.name for p in conflicts[:3])
        extra = f' and {n - 3} more' if n > 3 else ''
        dialog = Adw.AlertDialog(
            heading='Replace existing files?',
            body=(
                f'{n} output file{"s" if n != 1 else ""} already exist'
                f'{f" ({sample}{extra})" if sample else ""}. '
                f'Overwrite them, or cancel and change Existing Files in Preferences.'
            ),
        )
        dialog.add_response('cancel', 'Cancel')
        dialog.add_response('overwrite', 'Overwrite')
        dialog.set_response_appearance('overwrite', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')

        def on_response(_dlg: Adw.AlertDialog, response: str) -> None:
            if response != 'overwrite':
                return
            job.existing_files = 'overwrite'
            self._begin_rip_job(job)

        dialog.connect('response', on_response)
        dialog.present(self)

    def _begin_rip_job(self, job: RipJob) -> None:
        self._ripping = True
        self._rip_started_at = time.monotonic()
        self._rip_engine = RipEngine()
        # Clear cached Verify marks so prior rip icons do not lie mid-rip.
        with self._progress_queue_lock:
            self._pending_verify = {}
        self._verify_display = {}
        self._accuraterip_results = []
        self._accuraterip_offset = None
        self._apply_verify_results_to_rows(ar_results=[])
        self._set_ripping_ui(True)
        fmt = (job.encode_format or 'flac').upper()
        n = len(job.track_numbers)
        self.rip_title_label.set_label('Ripping Disc')
        if job.copy_image:
            self.rip_status_label.set_label(f'Starting disc image ({fmt})…')
        else:
            self.rip_status_label.set_label(f'Starting {fmt} · {n} track{"s" if n != 1 else ""}…')
        self._banner_hold = False
        self._set_progress_fraction(0.0)

        engine = self._rip_engine

        def on_progress(progress: RipProgress) -> None:
            self._queue_rip_progress(progress)

        def work():
            try:
                return engine.run(job, on_progress=on_progress)
            except Exception as exc:
                # engine.run catches failures inside its main loop, but setup
                # (path resolve, overread probe, layout detect, disc image)
                # runs before it. Always hand a result back so the UI leaves
                # the ripping state instead of hanging.
                cancelled = bool(getattr(engine, '_cancelled', False))
                if cancelled:
                    log.info('Rip cancelled (%s)', exc)
                else:
                    log.exception('Rip failed before the track loop')
                return RipResult(
                    success=False,
                    cancelled=cancelled,
                    error='Cancelled' if cancelled else str(exc) or type(exc).__name__,
                    secure_ok=False,
                    archival_ok=False,
                )

        run_in_background(work, self._on_rip_finished, name='ready2rip-rip')

    def _cancel_progress_hide(self) -> None:
        if self._progress_hide_id is not None:
            GLib.source_remove(self._progress_hide_id)
            self._progress_hide_id = None
        if getattr(self, '_bottom_bar_hide_id', None) is not None:
            GLib.source_remove(self._bottom_bar_hide_id)
            self._bottom_bar_hide_id = None
        if getattr(self, '_banner_release_id', None) is not None:
            GLib.source_remove(self._banner_release_id)
            self._banner_release_id = None
        if getattr(self, '_banner_reset_id', None) is not None:
            GLib.source_remove(self._banner_reset_id)
            self._banner_reset_id = None

    def _set_progress_fraction(self, fraction: float) -> None:
        self._set_banner_target(max(0.0, min(1.0, fraction)))

    def _show_progress_panel(self, *, title: str | None = None) -> None:
        self._cancel_progress_hide()
        self._banner_hold = False
        self.rip_title_label.set_label(title or 'Ripping Disc')
        # Reveal the ToolbarView bottom bar first so content slides up cleanly
        # without a pre-existing separator line sitting at the window edge.
        self.toolbar_view.set_reveal_bottom_bars(True)
        self.rip_revealer.set_reveal_child(True)

    def _hide_progress_panel(self, delay_ms: int = 0) -> None:
        self._cancel_progress_hide()

        def _hide_now() -> None:
            self.rip_revealer.set_reveal_child(False)
            # Drop the bottom bar after the slide animation so the separator
            # does not linger as a lone hairline.
            if getattr(self, '_bottom_bar_hide_id', None) is not None:
                GLib.source_remove(self._bottom_bar_hide_id)
            self._bottom_bar_hide_id = GLib.timeout_add(240, self._finish_hide_bottom_bar)

        if delay_ms <= 0:
            _hide_now()
            return

        def _hide() -> bool:
            self._progress_hide_id = None
            if not self._ripping and not self._banner_hold:
                _hide_now()
            return GLib.SOURCE_REMOVE

        self._progress_hide_id = GLib.timeout_add(delay_ms, _hide)

    def _finish_hide_bottom_bar(self) -> bool:
        self._bottom_bar_hide_id = None
        if not self._ripping and not self._banner_hold and not self.rip_revealer.get_reveal_child():
            self.toolbar_view.set_reveal_bottom_bars(False)
            self._reset_banner_fill()
        return GLib.SOURCE_REMOVE

    def _set_banner_target(self, fraction: float) -> None:
        self._banner_target = max(0.0, min(1.0, fraction))
        self._ensure_banner_tick()

    def _ensure_banner_tick(self) -> None:
        if not self._animations_enabled():
            # Reduced motion: jump straight to the new value.
            self._banner_shown = self._banner_target
            self._apply_banner_fill()
            return
        if self._banner_tick_id is not None:
            return
        self._banner_last_us = 0
        self._banner_tick_id = self.add_tick_callback(self._on_banner_tick)

    @staticmethod
    def _animations_enabled() -> bool:
        """False when the user turned animations off (reduced motion)."""
        settings = Gtk.Settings.get_default()
        if settings is None:
            return True
        try:
            return bool(settings.get_property('gtk-enable-animations'))
        except TypeError:
            return True

    def _on_banner_tick(self, _widget, clock) -> bool:
        frame = clock.get_frame_time()
        if self._banner_last_us == 0:
            self._banner_last_us = frame
            self._apply_banner_fill()
            return GLib.SOURCE_CONTINUE
        dt = min(0.05, (frame - self._banner_last_us) / 1_000_000)
        self._banner_last_us = frame
        t = min(1.0, dt * 12.0)
        self._banner_shown += (self._banner_target - self._banner_shown) * t
        if abs(self._banner_target - self._banner_shown) < 0.0008:
            self._banner_shown = self._banner_target
            self._apply_banner_fill()
            self._banner_tick_id = None
            return GLib.SOURCE_REMOVE
        self._apply_banner_fill()
        return GLib.SOURCE_CONTINUE

    def _apply_banner_fill(self) -> None:
        """Push the shown fraction to the Gtk.ProgressBar."""
        # 0.1% steps — each finished track is a clear jump on the bar.
        q = round(self._banner_shown * 1000.0) / 1000.0
        if q == getattr(self, '_banner_css_frac', None):
            return
        self._banner_css_frac = q
        # GtkProgressBar exposes role=progressbar and VALUE_NOW itself; add a
        # readable VALUE_TEXT with the current step for screen readers.
        self.rip_progress_bar.set_fraction(q)
        self.rip_progress_bar.update_property(
            [Gtk.AccessibleProperty.VALUE_TEXT],
            [progress_value_text(q, self.rip_status_label.get_label())],
        )

    def _reset_banner_fill(self) -> bool:
        if self._ripping or self._banner_hold:
            return GLib.SOURCE_REMOVE
        self._banner_shown = 0.0
        self._banner_target = 0.0
        self._banner_css_frac = -1.0
        if self._banner_tick_id is not None:
            self.remove_tick_callback(self._banner_tick_id)
            self._banner_tick_id = None
        self._apply_banner_fill()
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _file_count_label(n: int) -> str:
        return '1 file' if n == 1 else f'{n} files'

    def _open_output_folder(self, folder: str) -> None:
        """Open *folder* via the portal-safe FileLauncher (works under Flatpak)."""
        try:
            launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(folder))
            launcher.launch(self, None, None, None)
        except Exception:
            log.exception('Could not open output folder %s', folder)

    def _notify_rip_finished(self, *, title: str, body: str) -> None:
        """Desktop notification when the window is unfocused."""
        if self.is_active():
            return
        app = self.get_application()
        if app is None:
            return
        notification = Gio.Notification.new(title)
        notification.set_body(body)
        app.send_notification('rip-finished', notification)

    def _album_notify_label(self) -> str:
        album = self._album
        if album is None:
            return 'Audio CD'
        artist = (album.artist or '').strip()
        title = (album.title or '').strip()
        if artist and title:
            return f'{artist} · {title}'
        return title or artist or 'Audio CD'

    def _release_banner(self) -> bool:
        self._banner_release_id = None
        if self._ripping:
            self._banner_hold = False
            return GLib.SOURCE_REMOVE
        self._banner_hold = False
        self._hide_progress_panel()
        if getattr(self, '_banner_reset_id', None) is not None:
            GLib.source_remove(self._banner_reset_id)
        self._banner_reset_id = GLib.timeout_add(220, self._tracked_reset_banner_fill)
        return GLib.SOURCE_REMOVE

    def _tracked_reset_banner_fill(self) -> bool:
        self._banner_reset_id = None
        return self._reset_banner_fill()

    def _set_lookup_controls_sensitive(self, sensitive: bool) -> None:
        """Enable/disable Find Release… (header icon, menu, Ctrl+F)."""
        self._set_action_enabled('find-release', bool(sensitive))

    def _set_action_enabled(self, name: str, enabled: bool) -> None:
        action = self.lookup_action(name)
        if action is not None:
            action.set_enabled(enabled)

    def _set_rip_sensitive(self, _sensitive: bool = True) -> None:
        """Kept for callers; the Rip button derives its state in one place."""
        self._sync_rip_button()

    def _sync_rip_button(self) -> None:
        """Rip / Cancel in place, with a tooltip saying why it is unavailable."""
        disc = getattr(self, '_disc', None)
        state = rip_button_state(
            ripping=bool(getattr(self, '_ripping', False)),
            has_disc=disc is not None and bool(disc.tracks),
            selected_tracks=sum(1 for c in self._track_checks.values() if c.get_active()),
            copy_image=bool(self.store.get().copy_image),
        )
        self.rip_button_stack.set_visible_child_name(state.page)
        label = 'Cancel' if state.page == 'cancel' else 'Rip'
        self.rip_button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        if state.destructive:
            self.rip_button.remove_css_class('suggested-action')
            self.rip_button.add_css_class('destructive-action')
        else:
            self.rip_button.remove_css_class('destructive-action')
            self.rip_button.add_css_class('suggested-action')
        self.rip_button.set_tooltip_text(state.tooltip)
        # win.rip drives the button (action-name), so its enabled state is the
        # button's sensitivity; Ctrl+R follows the same rule.
        self._set_action_enabled('rip', state.sensitive)

    def _set_track_select_sensitive(self, sensitive: bool) -> None:
        """Enable/disable left-side track select checkboxes (select-all + per track).

        Copy Image mode always dims the checks — the whole disc is ripped.
        """
        enabled = bool(sensitive) and not bool(self.store.get().copy_image)
        tip = (
            'Not used while Copy Image is on'
            if not enabled and self.store.get().copy_image
            else None
        )
        if self._track_select_all is not None:
            self._track_select_all.set_sensitive(enabled)
            self._track_select_all.set_tooltip_text(tip or 'Select all tracks')
        for number, check in self._track_checks.items():
            check.set_sensitive(enabled)
            check.set_tooltip_text(tip or f'Include track {number:02d}')

    def _sync_copy_image_ui(self) -> None:
        """Dim track selection and Portable Copy when Copy Image is on."""
        copy_on = bool(self.store.get().copy_image)
        self._set_track_select_sensitive(not self._ripping)
        self._sync_rip_button()
        also = getattr(self, '_also_encode_row', None)
        if also is not None:
            from ready2rip.ui.prefs_encoding import (
                PORTABLE_COPY_SUBTITLE,
                PORTABLE_COPY_TOOLTIP,
            )

            also.set_sensitive(not copy_on)
            if copy_on:
                also.set_subtitle('Unavailable while Copy Image is on')
                also.set_tooltip_text('Skipped when Copy Image is on')
            else:
                also.set_subtitle(PORTABLE_COPY_SUBTITLE)
                also.set_tooltip_text(PORTABLE_COPY_TOOLTIP)

    def _set_ripping_ui(self, active: bool) -> None:
        idle = not active
        if active:
            self._show_progress_panel(title='Ripping Disc')
            if self._tracks_editing:
                # Flush while still editing — same path as Done.
                self._leave_tracks_edit_mode()

        self.eject_button.set_sensitive(idle)
        self._set_action_enabled('eject', idle)
        self._set_lookup_controls_sensitive(idle and self._disc is not None)
        # Preferences lives in the primary menu; disable it while ripping.
        self._set_action_enabled('preferences', idle)
        if self._track_edit_button is not None:
            self._track_edit_button.set_sensitive(idle)
        self._set_track_select_sensitive(idle)

        self._set_cover_actions_enabled(idle)
        self._set_album_fields_editable(idle)

        self._sync_rip_button()

    def _queue_rip_progress(self, progress: RipProgress) -> None:
        """Coalesce banner progress; queue every verify_result (never drop)."""
        with self._progress_queue_lock:
            vr = progress.verify_result
            if vr is not None:
                self._pending_verify[int(vr.track_number)] = vr
            self._pending_progress = progress
            if self._progress_idle_id is not None:
                return
            # DEFAULT (not DEFAULT_IDLE) so the banner keeps up under UI load.
            self._progress_idle_id = GLib.idle_add(
                self._flush_rip_progress,
                priority=GLib.PRIORITY_DEFAULT,
            )

    def _flush_rip_progress(self) -> bool:
        with self._progress_queue_lock:
            self._progress_idle_id = None
            progress = self._pending_progress
            self._pending_progress = None
            pending_verify = self._pending_verify
            self._pending_verify = {}
        if pending_verify:
            self._ingest_verify_results(list(pending_verify.values()))
        if progress is not None:
            self._on_rip_progress(progress)
        return GLib.SOURCE_REMOVE

    def _ingest_verify_results(self, results: list) -> None:
        """Upsert mid-rip Verify icons; cache only real AccurateRip rows."""
        if not results:
            return
        from ready2rip.accuraterip import upsert_verify_display

        for vr in results:
            upsert_verify_display(self._verify_display, vr)
            if not vr.local:
                by_tn = {int(r.track_number): r for r in self._accuraterip_results}
                by_tn[int(vr.track_number)] = vr
                self._accuraterip_results = [by_tn[k] for k in sorted(by_tn)]
                self._accuraterip_offset = int(self.store.get().drive_sample_offset)
        self._apply_verify_results_to_rows(ar_results=list(self._verify_display.values()))

    def _on_rip_progress(self, progress: RipProgress) -> None:
        if not self._ripping:
            return
        self.rip_title_label.set_label('Ripping Disc')
        self._set_progress_fraction(progress.fraction)
        if progress.message:
            self.rip_status_label.set_label(progress.message)
            if progress.message.startswith('Overread:'):
                self._update_overread_row()
        elif (fallback := _RIP_STATUS_FALLBACK.get(progress.state)) is not None:
            self.rip_status_label.set_label(fallback)
        # verify_result is applied in _flush_rip_progress via _pending_verify.

    def _sync_verify_after_rip(self, result: RipResult) -> None:
        """Finish/cancel: merge AccurateRip into display; never cache local icons."""
        from ready2rip.accuraterip import non_local_accuraterip, upsert_verify_display

        real_ar = non_local_accuraterip(list(result.accuraterip or []))
        if real_ar:
            self._accuraterip_results = real_ar
            self._accuraterip_offset = int(self.store.get().drive_sample_offset)
            for r in real_ar:
                upsert_verify_display(self._verify_display, r)
        else:
            # Keep mid-rip icons (local or partial AR); never persist local marks.
            self._accuraterip_results = []
            self._accuraterip_offset = None
        self._apply_verify_results_to_rows(ar_results=list(self._verify_display.values()))
        self._schedule_cache_save()

    def _on_rip_finished(self, result: RipResult) -> None:
        # Drain any verify icons still queued behind banner coalescing.
        if self._progress_idle_id is not None:
            GLib.source_remove(self._progress_idle_id)
            self._flush_rip_progress()
        self._ripping = False
        self._rip_engine = None
        self._rip_started_at = 0.0
        if self._cancel_rip_dialog is not None:
            try:
                self._cancel_rip_dialog.force_close()
            except Exception:
                log.debug('Could not force-close cancel-rip dialog', exc_info=True)
            self._cancel_rip_dialog = None
        self._set_ripping_ui(False)

        if result.cancelled:
            self._sync_verify_after_rip(result)
            self.rip_title_label.set_label('Rip Cancelled')
            self.rip_status_label.set_label('Rip cancelled')
            self._set_progress_fraction(0.0)
            self._hide_progress_panel(delay_ms=2500)
            self._toast('Rip cancelled')
            return

        # Per-track AR rows matter most on archival fail; persist for reinsert.
        self._sync_verify_after_rip(result)

        n = len(result.output_files)
        files = self._file_count_label(n)
        if not result.success:
            err = result.error or 'Rip failed'
            if n:
                status = f'{err} · {files} kept'
                # Pass/Secure-check failure only when evaluate_archival finished
                # with a summary; encode/extract/cancel-with-files keep *err*.
                if not result.archival_ok and (result.outcome_summary or '').strip():
                    toast = f'Pass failed · {files} kept'
                else:
                    toast = status
            else:
                status = err
                toast = err
            self.rip_title_label.set_label('Rip Failed')
            self.rip_status_label.set_label(status)
            self._set_progress_fraction(1.0 if n else 0.0)
            self._show_progress_panel(title='Rip Failed')
            self._hide_progress_panel(delay_ms=8000)
            self._toast_rip_finished(toast, result=result, success=False)
            self._notify_rip_finished(
                title='Rip Failed', body=f'{self._album_notify_label()} · {toast}'
            )
            self._schedule_auto_eject_if_enabled()
            return

        dest_dirs = sorted(
            {str(p.parent) for p in result.output_files if p.suffix.lower() != '.cue'}
        )
        if not dest_dirs and result.album_dir is not None:
            dest_dirs = [str(result.album_dir)]
        dest = (
            dest_dirs[0]
            if len(dest_dirs) == 1
            else (f'{len(dest_dirs)} folders' if dest_dirs else 'output folder')
        )
        ar_bits = []
        if result.outcome_summary:
            ar_bits.append(result.outcome_summary)
        elif result.secure_ok:
            ar_bits.append('Secure OK')
        if result.htoa_ripped:
            ar_bits.append('HTOA')
        if any(p.suffix.lower() == '.bin' for p in result.output_files):
            ar_bits.append('data')
        if result.cover_path is not None:
            ar_bits.append('cover saved')
        if result.accuraterip and 'AR ' not in (result.outcome_summary or ''):
            matches = sum(
                1 for r in result.accuraterip if r.confidence == AccurateRipConfidence.MATCH
            )
            ar_bits.append(f'AR {matches}/{len(result.accuraterip)}')
        intentional_burst = bool(self.store.get().burst_mode)
        if result.burst_tracks and intentional_burst:
            n_burst = len(result.burst_tracks)
            if 'Burst mode' not in (result.outcome_summary or ''):
                ar_bits.append(f'burst mode (-Z) · {n_burst} track{"s" if n_burst != 1 else ""}')
        if result.log_path is not None:
            ar_bits.append('log saved')
        detail = f'{files} saved to {dest}'
        if ar_bits:
            detail = f'{detail} · {", ".join(ar_bits)}'
        self.rip_title_label.set_label('Rip Complete')
        self.rip_status_label.set_label(detail)
        self._set_progress_fraction(1.0)
        self._banner_hold = True
        self.toolbar_view.set_reveal_bottom_bars(True)
        self.rip_revealer.set_reveal_child(True)
        if getattr(self, '_banner_release_id', None) is not None:
            GLib.source_remove(self._banner_release_id)
        self._banner_release_id = GLib.timeout_add(560, self._release_banner)
        toast = self._rip_success_toast(result, n=n, intentional_burst=intentional_burst)
        self._toast_rip_finished(toast, result=result, success=True)
        self._notify_rip_finished(
            title='Rip Complete', body=f'{self._album_notify_label()} · {toast}'
        )

        self._schedule_auto_eject_if_enabled()

    def _schedule_auto_eject_if_enabled(self) -> None:
        """Eject after a finished rip when Auto-eject is on (success or fail)."""
        if not self.store.get().auto_eject:
            return
        # Give the kernel a moment to release the optical device after the
        # rip thread finishes; eject_drive also retries on “busy”.
        if getattr(self, '_auto_eject_id', None) is not None:
            GLib.source_remove(self._auto_eject_id)
        self._auto_eject_id = GLib.timeout_add(2000, self._do_auto_eject)

    @staticmethod
    def _rip_success_toast(
        result: RipResult,
        *,
        n: int,
        intentional_burst: bool,
    ) -> str:
        """Toast that distinguishes Secure OK from DB-verified."""
        files = RipActionsMixin._file_count_label(n)
        summary = (result.outcome_summary or '').strip()
        if summary:
            return f'{summary} · {files}'
        if intentional_burst and result.burst_tracks:
            n_burst = len(result.burst_tracks)
            return f'Burst mode · {files} · {n_burst} track{"s" if n_burst != 1 else ""} (-Z)'
        if result.secure_ok and not result.db_verified:
            if result.accuraterip:
                return f'Secure OK · not DB-verified · {files}'
            return f'Secure OK · {files}'
        if result.secure_ok and result.db_verified:
            return f'Secure OK · DB verified · {files}'
        if result.db_verified:
            return f'DB verified · {files}'
        return f'Rip complete · {files}'

    def _toast_rip_finished(
        self,
        title: str,
        *,
        result: RipResult,
        success: bool,
    ) -> None:
        """Completion toast; offer Open Folder when there is an output directory."""
        folder: str | None = None
        if result.album_dir is not None:
            folder = str(result.album_dir)
        else:
            dirs = sorted(
                {str(p.parent) for p in result.output_files if p.suffix.lower() != '.cue'}
            )
            if len(dirs) == 1:
                folder = dirs[0]
        if folder:
            toast = make_toast(
                GLib.markup_escape_text(title),
                timeout=6,
                button='Open Folder',
                on_button=lambda path=folder: self._open_output_folder(path),
                high_priority=True,
            )
            self.toast_overlay.add_toast(toast)
            return
        self._toast(title, timeout=6 if not success else (5 if 'not in' in title else 4))

    def _eject_disc(self) -> None:
        """Open the tray / eject media on the configured optical device."""
        device = self._current_device()
        self.eject_button.set_sensitive(False)

        def work():
            try:
                return eject_drive(device)
            except Exception as exc:
                # Keep on_done reachable so the Eject button is re-enabled.
                log.exception('Eject failed on %s', device)
                return False, str(exc) or type(exc).__name__

        def on_done(result) -> None:
            ok, message = result
            self.eject_button.set_sensitive(not self._ripping)
            if ok:
                self._toast('Disc ejected')
                self._last_tray_state = DriveTrayState.TRAY_OPEN
                self._clear_disc_ui_for_empty(
                    title='Tray Open',
                    description=('Disc ejected. Close the tray or insert another CD.'),
                )
            else:
                self._toast(f'Eject failed: {message}')

        run_in_background(work, on_done, name='ready2rip-eject')

    def _do_auto_eject(self) -> bool:
        self._auto_eject_id = None
        if not self.store.get().auto_eject:
            return GLib.SOURCE_REMOVE
        # Don't fight a brand-new rip / cancel path.
        if self._ripping:
            return GLib.SOURCE_REMOVE
        self._eject_disc()
        return GLib.SOURCE_REMOVE
