# SPDX-License-Identifier: GPL-3.0-or-later
"""Rip lifecycle actions for Ready2RipWindow."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, cast

from ready2rip.disc.overread import is_overread_progress_message
from ready2rip.i18n import C_, N_, _, ngettext
from ready2rip.rip.finish import (
    album_notify_title,
    classify_rip_outcome,
    issue_track_numbers,
    notification_copy,
    ripped_track_count,
    should_show_post_rip_summary,
)
from ready2rip.startup_gate import RipKind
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
from ready2rip.ui.background_status import BackgroundStatus
from ready2rip.ui.launcher_progress import LauncherProgress
from ready2rip.ui.rip_summary import present_rip_summary
from ready2rip.window_styles import rip_progress_caption

if TYPE_CHECKING:
    from ready2rip.rip.engine import RipJob, RipProgress

# NOTE: Composed onto Ready2RipWindow — methods use self and mixin globals.

# Confirm Stop only after the rip has been running this long.
_CANCEL_RIP_CONFIRM_AFTER_S = 3.0


def inhibit_suspend(window) -> int:
    """Ask the session to stay awake while a rip is running. Returns the cookie."""
    app = window.get_application()
    if app is None:
        return 0
    try:
        cookie = app.inhibit(
            window,
            Gtk.ApplicationInhibitFlags.SUSPEND,
            _('Ripping audio CD'),
        )
    except Exception:
        log.debug('Could not inhibit suspend', exc_info=True)
        return 0
    return int(cookie or 0)


def uninhibit_suspend(window, cookie: int) -> int:
    """Release a suspend inhibit cookie. Safe to call with ``0``."""
    if not cookie:
        return 0
    app = window.get_application()
    if app is None:
        return 0
    try:
        app.uninhibit(int(cookie))
    except Exception:
        log.debug('Could not release suspend inhibit', exc_info=True)
    return 0


_RIP_STATUS_FALLBACK = {
    RipState.REPLAYGAIN: N_('Applying ReplayGain…'),
    RipState.ENCODING: N_('Encoding…'),
    RipState.VERIFYING: N_('Verifying…'),
    RipState.PREPARING: N_('Preparing…'),
    RipState.RIPPING: N_('Extracting…'),
}


class RipActionsMixin:
    def _on_eject_clicked(self, *_args) -> None:
        if self._ripping:
            self._toast(_('Cannot eject while ripping'))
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
            heading=_('Stop Ripping?'),
            body=_(
                'Extraction or encoding is already in progress. '
                'Stopping now may leave incomplete files.'
            ),
        )
        dialog.add_response('keep', _('Keep Ripping'))
        dialog.add_response('stop', _('Stop'))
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
        self.rip_title_label.set_label(_('Ripping Disc'))
        self.rip_status_label.set_label(_('Stopping extraction…'))

    def _selected_track_numbers(self) -> list[int]:
        """Tracks with an active checkbox (empty when none are checked)."""
        return [num for num, check in sorted(self._track_checks.items()) if check.get_active()]

    def _start_rip(self) -> None:
        if self._disc is None or not self._disc.tracks:
            self._toast(_('No disc to rip'))
            return

        # Copy Image rips the whole disc; track checkboxes are dimmed and unused.
        if self.store.get().copy_image:
            track_numbers = [t.number for t in self._disc.tracks]
        else:
            track_numbers = self._selected_track_numbers()
            if not track_numbers:
                self._toast(_('Select at least one track to rip'))
                return

        pending = getattr(self, '_drive_offsets_fetch_pending', None)
        if callable(pending) and pending():
            # A listed drive looks unknown until DriveOffsets.bin is cached.
            # Wait for that fetch, then re-check on the GTK main loop.
            gate = getattr(self, 'startup_gate', None)
            if gate is not None:
                if gate.pending_rip is RipKind.MANUAL and not gate.ready:
                    return
                gate.begin_loading_offsets()
                if not gate.request_rip(RipKind.MANUAL):
                    start_fetch = getattr(self, '_download_drive_offsets', None)
                    if callable(start_fetch):
                        start_fetch()
                    return
            else:
                start_fetch = getattr(self, '_download_drive_offsets', None)
                if callable(start_fetch):
                    start_fetch()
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
        # Translators: joins feature names such as AccurateRip.
        which = _(' and ').join(targets) if targets else _('verification')
        dialog = Adw.AlertDialog(
            heading=_('Sample Offset Required'),
            # Translators: {feature} is AccurateRip, or the word verification.
            body=_(
                '{feature} is on, so this drive needs a measured sample '
                'offset before ripping. Detect the offset now, or turn off '
                '{feature} in Preferences.'
            ).format(feature=which),
        )
        dialog.add_response('cancel', C_('button', 'Cancel'))
        dialog.add_response('detect', _('Detect…'))
        dialog.set_response_appearance('detect', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('detect')
        dialog.set_close_response('cancel')

        def on_response(_dlg: Adw.AlertDialog, response: str) -> None:
            if response == 'detect':
                gate = getattr(self, 'startup_gate', None)
                if gate is not None:
                    gate.request_rip(RipKind.MANUAL)
                self.present_drive_setup()

        dialog.connect('response', on_response)
        dialog.present(self)

    def _start_rip_after_offset_check(self) -> None:
        settings = self.store.get()
        if self._disc is None or not self._disc.tracks:
            self._toast(_('No disc to rip'))
            return
        if settings.copy_image:
            track_numbers = [t.number for t in self._disc.tracks]
        else:
            track_numbers = self._selected_track_numbers()
            if not track_numbers:
                self._toast(_('Select at least one track to rip'))
                return

        if getattr(self, '_rip_art_pending', False):
            return

        # Full-res for folder cover; separate embed sizes for lossy / lossless.
        folder_art = self._artwork
        need_art = settings.wants_embed_artwork() or settings.fetch_artwork
        if need_art and folder_art is None and self._album is not None:
            self._rip_art_pending = True
            self._show_progress_panel(title=_('Ripping Disc'))
            self.rip_status_label.set_label(_('Fetching artwork…'))
            self._set_progress_fraction(0.0)
            album = self._album
            sources = self._artwork_source_options()
            disc_key = None
            identity = getattr(self, '_disc_identity_key', None)
            if callable(identity) and self._disc is not None:
                disc_key = identity(self._disc, getattr(self, '_ids', None))
            device = self._current_device()

            def work():
                try:
                    return ArtworkFetcher().fetch_best(album, sources=sources)
                except Exception:
                    log.warning('Artwork fetch before rip failed', exc_info=True)
                    return None

            def on_done(full) -> None:
                self._rip_art_pending = False
                if getattr(self, '_closed', False):
                    return
                if disc_key is not None:
                    current = None
                    if self._disc is not None and callable(identity):
                        current = identity(self._disc, getattr(self, '_ids', None))
                    if current != disc_key or self._current_device() != device:
                        self._toast(_('The disc changed before ripping started'))
                        return
                if full is not None:
                    self._artwork = full
                    self._prepare_embed_artwork()
                    self._show_artwork(full, announce=True)
                self._continue_rip_after_artwork(settings, track_numbers)

            run_in_background(work, on_done, name='ready2rip-rip-artwork', owner=self)
            return

        self._continue_rip_after_artwork(settings, track_numbers)

    def _continue_rip_after_artwork(self, settings, track_numbers: list[int]) -> None:
        """Build the rip job after any pre-rip artwork fetch has finished."""
        if self._disc is None or not self._disc.tracks:
            self._toast(_('No disc to rip'))
            return
        folder_art = self._artwork
        if folder_art is not None and (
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
            self._apply_track_layout()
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
        extra = ''
        if n > 3:
            # Translators: {n} is how many extra conflicting files are not named.
            extra = _(' and {n} more').format(n=n - 3)
        detail = f' ({sample}{extra})' if sample else ''
        body = ngettext(
            '{n} output file already exist{detail}. '
            'Overwrite them, or cancel and change Existing Files in Preferences.',
            '{n} output files already exist{detail}. '
            'Overwrite them, or cancel and change Existing Files in Preferences.',
            n,
        ).format(n=n, detail=detail)
        dialog = Adw.AlertDialog(
            heading=_('Replace Existing Files?'),
            body=body,
        )
        dialog.add_response('cancel', C_('button', 'Cancel'))
        dialog.add_response('overwrite', _('Overwrite'))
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
        self._apply_track_layout()
        self._rip_started_at = time.monotonic()
        self._release_suspend_inhibit()
        self._suspend_inhibit_cookie = inhibit_suspend(self)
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
        self.rip_title_label.set_label(_('Ripping Disc'))
        if job.copy_image:
            # Translators: {format} is the encode format, such as FLAC.
            self.rip_status_label.set_label(_('Starting disc image ({format})…').format(format=fmt))
        else:
            # Translators: {format} is the encode format; {n} is the track count.
            self.rip_status_label.set_label(
                ngettext(
                    'Starting {format} · {n} track…',
                    'Starting {format} · {n} tracks…',
                    n,
                ).format(format=fmt, n=n)
            )
        self._banner_hold = False
        self._rip_progress_track = 0
        self._rip_progress_total = n
        self._rip_progress_disc_wide = True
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
                    error=_('Cancelled') if cancelled else str(exc) or type(exc).__name__,
                    secure_ok=False,
                    archival_ok=False,
                )

        self._rip_thread = run_in_background(
            work, self._on_rip_finished, name='ready2rip-rip', owner=self
        )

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

    def _launcher_progress(self) -> LauncherProgress:
        helper = getattr(self, '_launcher_progress_helper', None)
        if helper is None:
            helper = LauncherProgress()
            self._launcher_progress_helper = helper
        return helper

    def _clear_launcher_progress(self) -> None:
        helper = getattr(self, '_launcher_progress_helper', None)
        if helper is not None:
            helper.clear()
        self._clear_background_status()

    def _background_status(self) -> BackgroundStatus:
        helper = getattr(self, '_background_status_helper', None)
        if helper is None:
            helper = BackgroundStatus()
            self._background_status_helper = helper
        return helper

    def _clear_background_status(self) -> None:
        helper = getattr(self, '_background_status_helper', None)
        if helper is not None:
            helper.clear()

    def _set_progress_fraction(self, fraction: float) -> None:
        value = max(0.0, min(1.0, fraction))
        self._set_banner_target(value)
        if getattr(self, '_ripping', False):
            self._launcher_progress().update(value)
            self._background_status().update(
                int(getattr(self, '_rip_progress_track', 0) or 0),
                int(getattr(self, '_rip_progress_total', 0) or 0),
                value,
            )

    def _show_progress_panel(self, *, title: str | None = None) -> None:
        self._cancel_progress_hide()
        self._banner_hold = False
        self.rip_title_label.set_label(title or _('Ripping Disc'))
        # Reveal the ToolbarView bottom bar first so content slides up cleanly
        # without a pre-existing separator line sitting at the window edge.
        self._set_rip_bottom_bars(True)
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
            self._set_rip_bottom_bars(False)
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
        caption = rip_progress_caption(
            q,
            track_number=int(getattr(self, '_rip_progress_track', 0) or 0),
            track_count=int(getattr(self, '_rip_progress_total', 0) or 0),
            disc_wide=bool(getattr(self, '_rip_progress_disc_wide', True)),
        )
        label = getattr(self, 'rip_progress_label', None)
        if label is not None and label.get_label() != caption:
            label.set_label(caption)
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
        return ngettext('{n} file', '{n} files', n).format(n=n)

    def _open_output_folder(self, folder: str) -> None:
        """Open *folder* via the portal-safe FileLauncher (works under Flatpak)."""
        try:
            launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(folder))
            launcher.launch(self, None, None, None)
        except Exception:
            log.exception('Could not open output folder %s', folder)

    def _notify_rip_finished(self, *, title: str, body: str, folder: str | None = None) -> None:
        """Desktop notification when the window is unfocused."""
        if self.is_active():
            return
        app = self.get_application()
        if app is None:
            return
        notification = Gio.Notification.new(title)
        notification.set_body(body)
        notification.set_default_action('app.present')
        if folder:
            notification.add_button(_('Open Folder'), 'app.open-last-rip')
        app.send_notification('rip-finished', notification)

    def _release_suspend_inhibit(self) -> None:
        cookie = int(getattr(self, '_suspend_inhibit_cookie', 0) or 0)
        self._suspend_inhibit_cookie = uninhibit_suspend(self, cookie)

    def _rip_outcome_bits(self, result: RipResult) -> tuple[str, int, list[int]]:
        settings = self.store.get()
        intentional = bool(settings.burst_mode)
        issues = issue_track_numbers(result, intentional_burst=intentional)
        outcome = classify_rip_outcome(
            result,
            verify_on=bool(settings.verify_accuraterip),
            intentional_burst=intentional,
        )
        return outcome, ripped_track_count(result), issues

    def _notify_rip_outcome(self, result: RipResult) -> None:
        outcome, n, issues = self._rip_outcome_bits(result)
        title, body = notification_copy(
            outcome,
            self._album,
            track_count=n,
            issue_count=len(issues),
        )
        folder = self._rip_output_folder(result)
        app = self.get_application()
        remember = getattr(app, 'remember_rip_folder', None)
        if callable(remember):
            remember(folder)
        self._notify_rip_finished(title=title, body=body, folder=folder)

    def _rip_output_folder(self, result: RipResult) -> str | None:
        if result.album_dir is not None:
            return str(result.album_dir)
        dirs = sorted({str(p.parent) for p in result.output_files if p.suffix.lower() != '.cue'})
        if len(dirs) == 1:
            return dirs[0]
        return None

    def _remember_multidisc_continue(self) -> None:
        """Keep the chosen release so the next disc of a set continues cleanly."""
        album = self._album
        if album is None:
            self._multidisc_continue = None
            return
        try:
            position = max(1, int(album.medium_position or 1))
            count = max(1, int(album.medium_count or 1))
        except (TypeError, ValueError):
            self._multidisc_continue = None
            return
        release_id = (album.musicbrainz_release_id or '').strip()
        if count <= 1 or position >= count or not release_id:
            self._multidisc_continue = None
            return
        self._multidisc_continue = {
            'release_id': release_id,
            'title': (album.title or '').strip(),
            'artist': (album.artist or '').strip(),
            'medium_count': count,
            'next_position': position + 1,
        }

    def _maybe_show_rip_summary(self, result: RipResult, *, elapsed_s: float) -> None:
        if not should_show_post_rip_summary(self.store.get().show_post_rip_summary, result):
            return
        outcome, n, issues = self._rip_outcome_bits(result)
        if outcome == 'failed':
            return
        present_rip_summary(
            cast(Gtk.Window, self),
            outcome=outcome,
            album_title=album_notify_title(self._album),
            track_count=n,
            issue_tracks=issues,
            elapsed_s=elapsed_s,
            album=self._album,
            folder=self._rip_output_folder(result),
            open_folder=self._open_output_folder,
        )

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
        enabled = bool(sensitive)
        self._set_action_enabled('find-release', enabled)
        self.find_release_button.set_sensitive(enabled)

    def _set_eject_sensitive(self, sensitive: bool) -> None:
        """Enable/disable Eject Disc (header icon, menu, Ctrl+E)."""
        enabled = bool(sensitive)
        self._set_action_enabled('eject', enabled)
        self.eject_button.set_sensitive(enabled)

    def _set_action_enabled(self, name: str, enabled: bool) -> None:
        action = self.lookup_action(name)
        if action is not None:
            action.set_enabled(enabled)

    def _set_rip_sensitive(self, _sensitive: bool = True) -> None:
        """Kept for callers; the Rip button derives its state in one place."""
        self._sync_rip_button()

    def _sync_rip_button(self) -> None:
        """Rip / Stop in place, with a tooltip saying why it is unavailable."""
        disc = getattr(self, '_disc', None)
        state = rip_button_state(
            ripping=bool(getattr(self, '_ripping', False)),
            has_disc=disc is not None and bool(disc.tracks),
            selected_tracks=sum(1 for c in self._track_checks.values() if c.get_active()),
            copy_image=bool(self.store.get().copy_image),
        )
        self.rip_button_stack.set_visible_child_name(state.page)
        # Translators: header button that starts or stops a rip.
        label = C_('button', 'Stop') if state.page == 'stop' else C_('button', 'Rip')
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
            _('Not used while Copy Image is on')
            if not enabled and self.store.get().copy_image
            else None
        )
        from ready2rip.ui.album_edit import set_accessible_label, track_include_label

        if self._track_select_all is not None:
            self._track_select_all.set_sensitive(enabled)
            select_label = tip or _('Select all tracks')
            self._track_select_all.set_tooltip_text(select_label)
            set_accessible_label(self._track_select_all, select_label)
        for number, check in self._track_checks.items():
            check.set_sensitive(enabled)
            title_label = self._track_title_labels.get(number)
            title = title_label.get_label() if title_label is not None else ''
            include = tip or track_include_label(number, title)
            check.set_tooltip_text(include)
            set_accessible_label(check, include)

    def _sync_copy_image_ui(self) -> None:
        """Dim track selection and Portable Copy when Copy Image is on."""
        copy_on = bool(self.store.get().copy_image)
        self._set_track_select_sensitive(not self._ripping)
        self._sync_rip_button()
        also = getattr(self, '_also_encode_row', None)
        if also is not None:
            from ready2rip.ui.prefs_encoding import PORTABLE_COPY_SUBTITLE

            also.set_sensitive(not copy_on)
            if copy_on:
                also.set_subtitle(_('Unavailable while Copy Image is on'))
                also.set_tooltip_text(_('Skipped when Copy Image is on'))
            else:
                also.set_subtitle(PORTABLE_COPY_SUBTITLE)
                also.set_tooltip_text('')

    def _set_ripping_ui(self, active: bool) -> None:
        idle = not active
        if active:
            self._show_progress_panel(title=_('Ripping Disc'))
            if self._tracks_editing:
                # Flush while still editing — same path as Done.
                self._leave_tracks_edit_mode()

        self._set_eject_sensitive(idle)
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
            # idle_add already uses PRIORITY_DEFAULT, ahead of DEFAULT_IDLE.
            self._progress_idle_id = GLib.idle_add(self._flush_rip_progress)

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

    def _note_rip_progress(self, progress: RipProgress) -> None:
        """Remember whether the caption shows a track index or a disc-wide percent."""
        state = progress.state
        disc_wide = state in {RipState.PREPARING, RipState.REPLAYGAIN, RipState.DONE}
        track = int(progress.track_number or 0)
        disc = getattr(self, '_disc', None)
        total = len(disc.tracks) if disc is not None and disc.tracks else 0
        if track <= 0:
            disc_wide = True
        self._rip_progress_track = track
        self._rip_progress_total = total
        self._rip_progress_disc_wide = disc_wide

    def _on_rip_progress(self, progress: RipProgress) -> None:
        if not self._ripping:
            return
        self.rip_title_label.set_label(_('Ripping Disc'))
        self._note_rip_progress(progress)
        self._set_progress_fraction(progress.fraction)
        if progress.message:
            self.rip_status_label.set_label(progress.message)
            if is_overread_progress_message(progress.message):
                self._update_overread_row()
        elif (fallback := _RIP_STATUS_FALLBACK.get(progress.state)) is not None:
            self.rip_status_label.set_label(_(fallback))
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
        self._rip_thread = None
        self._clear_launcher_progress()
        self._clear_background_status()
        self._apply_track_layout()
        self._rip_engine = None
        elapsed_s = 0.0
        if self._rip_started_at:
            elapsed_s = max(0.0, time.monotonic() - self._rip_started_at)
        self._rip_started_at = 0.0
        self._release_suspend_inhibit()
        if self._cancel_rip_dialog is not None:
            try:
                self._cancel_rip_dialog.force_close()
            except Exception:
                log.debug('Could not force-close cancel-rip dialog', exc_info=True)
            self._cancel_rip_dialog = None
        self._set_ripping_ui(False)

        if result.cancelled:
            self._sync_verify_after_rip(result)
            self.rip_title_label.set_label(_('Rip Cancelled'))
            self.rip_status_label.set_label(_('Rip cancelled'))
            self._set_progress_fraction(0.0)
            self._hide_progress_panel(delay_ms=2500)
            self._toast(_('Rip cancelled'))
            self._notify_rip_outcome(result)
            return

        # Per-track AR rows matter most on archival fail; persist for reinsert.
        self._sync_verify_after_rip(result)

        n = len(result.output_files)
        files = self._file_count_label(n)
        if not result.success:
            err = result.error or _('Rip failed')
            if n:
                # Translators: {error} is the failure message; {files} is a file count phrase.
                status = _('{error} · {files} kept').format(error=err, files=files)
                # Pass/Secure-check failure only when evaluate_archival finished
                # with a summary; encode/extract/cancel-with-files keep *err*.
                if not result.archival_ok and (result.outcome_summary or '').strip():
                    toast = _('Pass failed · {files} kept').format(files=files)
                else:
                    toast = status
            else:
                status = err
                toast = err
            self.rip_title_label.set_label(_('Rip Failed'))
            self.rip_status_label.set_label(status)
            self._set_progress_fraction(1.0 if n else 0.0)
            self._show_progress_panel(title=_('Rip Failed'))
            self._hide_progress_panel(delay_ms=8000)
            self._toast_rip_finished(toast, result=result, success=False)
            self._notify_rip_outcome(result)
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
            else (
                ngettext('{n} folder', '{n} folders', len(dest_dirs)).format(n=len(dest_dirs))
                if dest_dirs
                else _('output folder')
            )
        )
        ar_bits = []
        if result.outcome_summary:
            ar_bits.append(result.outcome_summary)
        elif result.secure_ok:
            ar_bits.append(_('Secure OK'))
        if result.htoa_ripped:
            ar_bits.append('HTOA')  # acronym, left untranslated
        if any(p.suffix.lower() == '.bin' for p in result.output_files):
            ar_bits.append(_('data'))
        if result.cover_path is not None:
            ar_bits.append(_('cover saved'))
        if result.accuraterip and 'AR ' not in (result.outcome_summary or ''):
            matches = sum(
                1 for r in result.accuraterip if r.confidence == AccurateRipConfidence.MATCH
            )
            # Translators: {matches} of {total} tracks matched AccurateRip.
            ar_bits.append(
                _('AR {matches}/{total}').format(matches=matches, total=len(result.accuraterip))
            )
        intentional_burst = bool(self.store.get().burst_mode)
        if result.burst_tracks and intentional_burst:
            n_burst = len(result.burst_tracks)
            if 'Burst mode' not in (result.outcome_summary or ''):
                ar_bits.append(
                    ngettext(
                        'burst mode (-Z) · {n} track',
                        'burst mode (-Z) · {n} tracks',
                        n_burst,
                    ).format(n=n_burst)
                )
        if result.log_path is not None:
            ar_bits.append(_('log saved'))
        # Translators: {files} is a file count phrase; {dest} is a folder name.
        detail = _('{files} saved to {dest}').format(files=files, dest=dest)
        if ar_bits:
            detail = f'{detail} · {", ".join(ar_bits)}'
        self.rip_title_label.set_label(_('Rip Complete'))
        self.rip_status_label.set_label(detail)
        self._set_progress_fraction(1.0)
        self._banner_hold = True
        self._set_rip_bottom_bars(True)
        self.rip_revealer.set_reveal_child(True)
        if getattr(self, '_banner_release_id', None) is not None:
            GLib.source_remove(self._banner_release_id)
        self._banner_release_id = GLib.timeout_add(560, self._release_banner)
        toast = self._rip_success_toast(result, n=n, intentional_burst=intentional_burst)
        self._toast_rip_finished(toast, result=result, success=True)
        self._notify_rip_outcome(result)
        self._maybe_show_rip_summary(result, elapsed_s=elapsed_s)
        self._remember_multidisc_continue()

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
            return _('{summary} · {files}').format(summary=summary, files=files)
        if intentional_burst and result.burst_tracks:
            n_burst = len(result.burst_tracks)
            return ngettext(
                'Burst mode · {files} · {n} track (-Z)',
                'Burst mode · {files} · {n} tracks (-Z)',
                n_burst,
            ).format(files=files, n=n_burst)
        if result.secure_ok and not result.db_verified:
            if result.accuraterip:
                return _('Secure OK · not DB-verified · {files}').format(files=files)
            return _('Secure OK · {files}').format(files=files)
        if result.secure_ok and result.db_verified:
            return _('Secure OK · DB verified · {files}').format(files=files)
        if result.db_verified:
            return _('DB verified · {files}').format(files=files)
        return _('Rip complete · {files}').format(files=files)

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
                button=_('Open Folder'),
                on_button=lambda path=folder: self._open_output_folder(path),
                high_priority=True,
            )
            self.toast_overlay.add_toast(toast)
            return
        longer = 'not in' in title
        self._toast(title, timeout=6 if not success else (5 if longer else 4))

    def _eject_disc(self) -> None:
        """Open the tray / eject media on the configured optical device."""
        device = self._current_device()
        self._set_eject_sensitive(False)

        def work():
            try:
                return eject_drive(device)
            except Exception as exc:
                # Keep on_done reachable so the Eject button is re-enabled.
                log.exception('Eject failed on %s', device)
                return False, str(exc) or type(exc).__name__

        def on_done(result) -> None:
            ok, message = result
            self._set_eject_sensitive(not self._ripping)
            if ok:
                self._toast(_('Disc ejected'))
                self._last_tray_state = DriveTrayState.TRAY_OPEN
                self._clear_disc_ui_for_empty(
                    title=_('Tray Open'),
                    description=_('Disc ejected. Close the tray or insert another CD.'),
                )
            else:
                self._toast(_('Eject failed: {message}').format(message=message))

        run_in_background(work, on_done, name='ready2rip-eject', owner=self)

    def _do_auto_eject(self) -> bool:
        self._auto_eject_id = None
        if not self.store.get().auto_eject:
            return GLib.SOURCE_REMOVE
        # Don't fight a brand-new rip / cancel path.
        if self._ripping:
            return GLib.SOURCE_REMOVE
        self._eject_disc()
        return GLib.SOURCE_REMOVE
