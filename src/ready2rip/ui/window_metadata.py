# SPDX-License-Identifier: GPL-3.0-or-later
"""Metadata and artwork actions for Ready2RipWindow."""

from __future__ import annotations

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

import logging
from typing import TYPE_CHECKING

from gi.repository import (
    Gio,
    GLib,
    Gtk,
)

from ready2rip.artwork.fetch import (
    ArtworkFetcher,
    ArtworkSourceOptions,
    apply_artwork_to_picture,
)
from ready2rip.disc.cdmeta import enrich_album_from_disc
from ready2rip.i18n import _, ngettext
from ready2rip.metadata.album_edit import gap_fill_album
from ready2rip.metadata.lyrics import (
    LYRICS_KIND_LABELS,
    lyrics_kind,
    lyrics_view,
)
from ready2rip.metadata.providers import LookupCancelled
from ready2rip.metadata.release_search import (
    ReleaseSearchClient,
    SearchError,
    disc_match_pool,
    disc_track_lengths_s,
    prefill_text,
)
from ready2rip.paths import track_meta_for
from ready2rip.startup_gate import GateState
from ready2rip.ui.async_util import BackgroundDoneSkipped, run_in_background
from ready2rip.ui.choose_release import ChooseReleaseDialog
from ready2rip.ui.find_release import FindReleaseDialog
from ready2rip.ui.toasts import make_toast
from ready2rip.ui.window_collaborator import WindowCollaborator, host_widget

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ready2rip.artwork.fetch import ArtworkImage
    from ready2rip.disc.probe import DiscInfo
    from ready2rip.metadata.models import AlbumMetadata
    from ready2rip.metadata.release_search import ReleaseCandidate


class MetadataActions(WindowCollaborator):
    def _artwork_source_options(self) -> ArtworkSourceOptions:
        s = self.store.get()
        return ArtworkSourceOptions(
            itunes=s.artwork_source_itunes,
            cover_art_archive=s.artwork_source_caa,
        )

    def _maybe_refetch_artwork(self) -> None:
        """Re-query covers when sources change and download is enabled."""
        if not self.store.get().fetch_artwork:
            return
        if self._album is None:
            return
        if not self._artwork_source_options().any_enabled:
            return
        self._start_artwork_fetch(self._album)

    # —— Find Release / disc lookup ——

    def _on_find_release(self, *_args) -> None:
        """Find Release… (header search button, main menu, Ctrl+F)."""
        if self._ripping or self._disc is None:
            return
        if getattr(self, '_release_picker', None) is not None:
            return  # answer the Choose Release pop-up first
        self._present_find_release()

    def _present_find_release(
        self,
        *,
        candidates: list[ReleaseCandidate] | None = None,
    ) -> None:
        if getattr(self, '_find_release_dialog', None) is not None:
            return
        settings = self.store.get()
        if not settings.use_musicbrainz:
            self._toast(_('Turn on MusicBrainz in Preferences › Metadata'))
            return
        query = prefill_text(self._album)
        if not query and candidates:
            best = candidates[0]
            query = f'{best.artist} – {best.title}' if best.artist else best.title
        dialog = FindReleaseDialog(
            query=query,
            disc=self._disc,
            ids=self._ids,
            disc_candidates=candidates if candidates is not None else self._disc_release_candidates,
            on_chosen=lambda album, cand, disc=self._disc: self._on_release_chosen(
                album, cand, disc
            ),
            on_disc_candidates=self._remember_disc_candidates,
        )
        self._find_release_dialog = dialog

        def on_closed(*_a) -> None:
            self._find_release_dialog = None

        dialog.connect('closed', on_closed)
        dialog.present(host_widget(self))

    def _remember_disc_candidates(self, candidates: list[ReleaseCandidate]) -> None:
        self._disc_release_candidates = list(candidates)

    def _on_release_chosen(
        self, album: AlbumMetadata, candidate: ReleaseCandidate, disc: DiscInfo | None
    ) -> None:
        if self._ripping or self._disc is None or disc is not self._disc:
            return
        self._apply_release_with_undo(album)

    def _multidisc_insert_hint(self) -> str:
        pending = getattr(self, '_multidisc_continue', None)
        if not pending:
            return ''
        title = pending.get('title') or _('this album')
        nxt = int(pending.get('next_position') or 0)
        count = int(pending.get('medium_count') or 0)
        if nxt < 1 or count < 2:
            return ''
        # Translators: {disc} and {count} are disc numbers; {title} is the album title.
        return _('Insert disc {disc} of {count} for “{title}”.').format(
            disc=nxt, count=count, title=title
        )

    def _start_multidisc_continue(self) -> bool:
        """Load the next disc of the release just ripped. False if not continuing."""
        pending = getattr(self, '_multidisc_continue', None)
        if not pending or self._disc is None or self._ids is None or self._ripping:
            return False
        release_id = str(pending.get('release_id') or '')
        next_position = int(pending.get('next_position') or 0)
        if not release_id or next_position < 1:
            self._multidisc_continue = None
            return False
        if self._looking_up:
            return True

        self._lookup_generation += 1
        generation = self._lookup_generation
        self._looking_up = True
        self._set_lookup_controls_sensitive(False)
        self._show_lookup_toast(
            # Translators: {disc} and {count} are disc numbers.
            _('Loading disc {disc} of {count}…').format(
                disc=next_position,
                count=int(pending.get('medium_count') or next_position),
            )
        )
        ids = self._ids
        n = self._disc.track_count
        disc = self._disc
        client = ReleaseSearchClient(rich_credits=True)
        self._lookup_client = client

        def work():
            album = None
            error = None
            try:
                album = client.load_release(
                    release_id,
                    discid=ids.musicbrainz_discid or '',
                    disc_track_count=n,
                    disc_position=next_position,
                )
            except LookupCancelled:
                raise BackgroundDoneSkipped from None
            except SearchError as exc:
                error = str(exc)
            except Exception as exc:
                log.exception('Continuing the multi-disc release failed')
                error = str(exc)
            return album, error

        def on_done(result) -> None:
            album, error = result
            if generation != self._lookup_generation or self._disc is not disc:
                return
            self._looking_up = False
            self._lookup_client = None
            self._dismiss_lookup_toast()
            self._set_lookup_controls_sensitive(self._disc is not None and not self._ripping)
            if (
                album is not None
                and not error
                and int(album.medium_position or 0) == next_position
                and len(album.tracks) == n
            ):
                self._multidisc_continue = None
                self._apply_album(album, announce=False)
                # Translators: {album} is the release title; {disc} and {count} are disc numbers.
                self._toast(
                    _('{album} · Disc {disc} of {count}').format(
                        album=album.display_label,
                        disc=next_position,
                        count=album.medium_count,
                    )
                )
                self._start_disc_meta_enrich(force_ui=False)
                return
            # Different disc: drop the continuation and look this CD up normally.
            self._multidisc_continue = None
            if self.store.get().auto_lookup_metadata:
                self._start_metadata_lookup()
            else:
                self._start_disc_meta_enrich(force_ui=True)

        run_in_background(
            work,
            on_done,
            name='ready2rip-multidisc-continue',
            is_current=lambda: generation == self._lookup_generation,
            owner=self,
        )
        return True

    def _start_metadata_lookup(self) -> None:
        """Automatic lookup when a disc is loaded.

        One result is applied straight away; several open the Choose Release
        pop-up; none falls back to CD-TEXT. Results are the strongest tier
        only (exact Disc ID, else fuzzy TOC, else CD stub), closest first.
        """
        if self._ripping or self._disc is None or self._ids is None or self._looking_up:
            return
        if self.startup_gate.state in (GateState.LOADING_OFFSETS, GateState.SETUP_OPEN):
            self._pending_auto_lookup = True
            return

        settings = self.store.get()
        if not settings.use_musicbrainz:
            return

        self._lookup_generation += 1
        generation = self._lookup_generation
        self._looking_up = True
        self._set_lookup_controls_sensitive(False)
        self._show_lookup_toast(_('Looking up this disc on MusicBrainz…'))

        ids = self._ids
        n = self._disc.track_count
        disc_lengths = disc_track_lengths_s(self._disc)
        # Always fetch full credits/sorts; Tag Detail filters only at write time.
        client = ReleaseSearchClient(rich_credits=True)
        self._lookup_client = client

        def work():
            pool: list[ReleaseCandidate] = []
            album: AlbumMetadata | None = None
            error: str | None = None
            offline = False
            try:
                found = client.lookup_disc(ids, n)
                pool = disc_match_pool(found, disc_track_count=n, disc_lengths=disc_lengths)
                if len(pool) == 1:
                    album = self._load_candidate(client, pool[0], ids, n)
            except LookupCancelled:
                raise BackgroundDoneSkipped from None
            except SearchError as exc:
                error = str(exc)
                offline = exc.offline
            except Exception as exc:
                log.exception('Disc lookup failed')
                error = str(exc)
            return pool, album, error, offline

        def on_done(result) -> None:
            pool, album, error, offline = result
            self._on_lookup_finished(generation, pool, album, error, offline=offline)

        run_in_background(
            work,
            on_done,
            name='ready2rip-disc-lookup',
            is_current=lambda: generation == self._lookup_generation,
            owner=self,
        )

    @staticmethod
    def _load_candidate(client, cand: ReleaseCandidate, ids, disc_track_count: int):
        """Full metadata for one candidate (a CD stub already carries its album)."""
        if cand.is_stub:
            return cand.album
        if not cand.release_id:
            return None
        return client.load_release(
            cand.release_id,
            discid=ids.musicbrainz_discid or '',
            disc_track_count=disc_track_count,
        )

    def _on_lookup_finished(
        self,
        generation: int,
        pool: list[ReleaseCandidate],
        album: AlbumMetadata | None,
        error: str | None,
        *,
        offline: bool = False,
    ) -> None:
        if generation != self._lookup_generation:
            return

        self._looking_up = False
        self._lookup_client = None
        self._dismiss_lookup_toast()
        self._set_lookup_controls_sensitive(self._disc is not None and not self._ripping)

        if self.startup_gate.state is GateState.SETUP_OPEN:
            # Do not present Choose Release over Drive Setup. Look up again
            # after the setup dialog closes.
            self._pending_auto_lookup = True
            return

        if error:
            if offline:
                self._toast(_('Offline · MusicBrainz lookup skipped'), timeout=5)
            else:
                self._toast(_('Lookup failed: {error}').format(error=error), timeout=6)
            self._start_disc_meta_enrich(force_ui=True)
            return

        self._disc_release_candidates = list(pool)
        if not pool:
            # Online miss: keep any CD-TEXT already applied, or try it now.
            self._start_disc_meta_enrich(force_ui=True)
            return

        if album is not None:
            # announce=False: we toast the matched release ourselves, as v0.5.7 did.
            self._apply_album(album, announce=False)
            self._toast(album.display_label)
            self._start_disc_meta_enrich(force_ui=False)
            return

        if len(pool) > 1:
            self._show_picker(pool)
        else:
            self._start_disc_meta_enrich(force_ui=True)

    def _resume_pending_auto_lookup(self) -> None:
        """Start a lookup that waited for offset fetch or Drive Setup."""
        if not getattr(self, '_pending_auto_lookup', False):
            return
        if self.startup_gate.state in (GateState.LOADING_OFFSETS, GateState.SETUP_OPEN):
            return
        self._pending_auto_lookup = False
        self._start_metadata_lookup()

    def _show_picker(self, candidates: list[ReleaseCandidate]) -> None:
        """Several matches: the Choose Release pop-up (v0.5.7 behavior)."""
        if getattr(self, '_release_picker', None) is not None:
            return
        disc = self._disc
        disc_tracks = disc.track_count if disc is not None else 0
        dialog = ChooseReleaseDialog(candidates, disc_track_count=disc_tracks)
        self._release_picker = dialog

        def on_closed(*_a) -> None:
            if self._release_picker is not dialog:
                return  # dismissed because the disc changed
            self._release_picker = None
            chosen = dialog.chosen
            if self._ripping or self._disc is not disc:
                return
            if chosen is not None:
                self._load_chosen_release(chosen)
            else:
                if self._album is None or self._album.source in ('', 'manual'):
                    self._start_disc_meta_enrich(force_ui=True)
                n = len(candidates)
                self._toast(
                    ngettext(
                        '{n} match · none selected',
                        '{n} matches · none selected',
                        n,
                    ).format(n=n)
                )

        dialog.connect('closed', on_closed)
        dialog.present(host_widget(self))

    def _close_release_picker(self) -> None:
        dialog = getattr(self, '_release_picker', None)
        if dialog is None:
            return
        self._release_picker = None
        dialog.close()

    def _load_chosen_release(self, cand: ReleaseCandidate) -> None:
        """Load and apply the release picked in the pop-up."""
        if self._disc is None or self._ids is None:
            return
        if cand.is_stub and cand.album is not None:
            self._apply_picked_album(cand.album)
            return
        self._lookup_generation += 1
        generation = self._lookup_generation
        self._looking_up = True
        self._set_lookup_controls_sensitive(False)
        self._show_lookup_toast(_('Loading release…'))
        ids = self._ids
        n = self._disc.track_count
        client = ReleaseSearchClient(rich_credits=True)
        self._lookup_client = client

        def work():
            album: AlbumMetadata | None = None
            error: str | None = None
            try:
                album = self._load_candidate(client, cand, ids, n)
            except LookupCancelled:
                raise BackgroundDoneSkipped from None
            except SearchError as exc:
                error = str(exc)
            except Exception as exc:
                log.exception('Loading the chosen release failed')
                error = str(exc)
            return album, error

        def on_done(result) -> None:
            album, error = result
            self._looking_up = False
            self._lookup_client = None
            self._dismiss_lookup_toast()
            self._set_lookup_controls_sensitive(self._disc is not None and not self._ripping)
            if album is None:
                self._toast(
                    _('Lookup failed: {error}').format(error=error or _('release not found')),
                    timeout=6,
                )
                self._start_disc_meta_enrich(force_ui=True)
            else:
                self._apply_picked_album(album)

        run_in_background(
            work,
            on_done,
            name='ready2rip-load-release',
            is_current=lambda: generation == self._lookup_generation,
            owner=self,
        )

    def _apply_picked_album(self, album: AlbumMetadata) -> None:
        disc_tracks = self._disc.track_count if self._disc is not None else 0
        self._apply_album(album, announce=False)
        n = len(album.tracks) if album.tracks else 0
        if disc_tracks > 0 and n and n != disc_tracks:
            # Translators: {title} is the release; {n} and {disc} are track counts.
            self._toast(
                _('Using MusicBrainz: {title} ({n} tracks on this medium; disc has {disc})').format(
                    title=album.title, n=n, disc=disc_tracks
                )
            )
        else:
            self._toast(_('Using MusicBrainz: {title}').format(title=album.title))
        self._start_disc_meta_enrich(force_ui=False)

    def _cancel_metadata_lookup(self) -> None:
        """Stop an in-flight disc lookup and close the pop-up (disc changed or ejected)."""
        self._close_release_picker()
        client = getattr(self, '_lookup_client', None)
        if client is None:
            return
        client.cancel()
        self._lookup_client = None
        self._lookup_generation += 1
        self._looking_up = False
        self._dismiss_lookup_toast()

    # —— Applying metadata, with undo ——

    def _metadata_snapshot(self) -> dict:
        import copy

        return {
            'album': copy.deepcopy(self._album),
            'artwork': self._artwork,
            'embed': self._artwork_embed,
            'embed_lossless': self._artwork_embed_lossless,
            'selected': {n: c.get_active() for n, c in self._track_checks.items()},
            'disc': self._disc,
        }

    def _apply_release_with_undo(self, album: AlbumMetadata) -> None:
        """Apply a chosen release and offer Undo in a toast (HIG: Toasts)."""
        snapshot = self._metadata_snapshot()
        self._apply_album(album, announce=False)
        title = album.title or _('release')
        # Adw.Toast has no mnemonic / use-underline API (libadwaita 1.x).
        toast = make_toast(
            _('Applied “{title}”').format(title=title),
            timeout=6,
            button=_('Undo'),
            on_button=lambda: self._restore_metadata_snapshot(snapshot),
            high_priority=True,
        )
        self.toast_overlay.add_toast(toast)

    def _restore_metadata_snapshot(self, snapshot: dict) -> None:
        if self._ripping or snapshot.get('disc') is not self._disc:
            return
        # Drop the artwork / lyrics fetches the undone apply started.
        self._lyrics_generation += 1
        artwork = snapshot.get('artwork')
        if artwork is not None:
            self._art_generation += 1
            self._artwork = artwork
            self._artwork_embed = snapshot.get('embed')
            self._artwork_embed_lossless = snapshot.get('embed_lossless')
            self._show_artwork(artwork)
        else:
            self._clear_artwork()
        album = snapshot.get('album')
        self._album = album
        if album is not None and self._disc is not None:
            self._ensure_album_tracks()
        self._render_album(selected=snapshot.get('selected'))
        self._save_metadata_cache()
        self._toast(_('Previous metadata restored'))

    def _start_disc_meta_enrich(
        self,
        *,
        force_ui: bool,
        toast_if_cdtext: bool = False,
    ) -> None:
        """Background CD-TEXT / MCN / ISRC read; gap-fills ``self._album``."""
        disc = self._disc
        device = self._device
        if disc is None or not device:
            return
        track_numbers = [t.number for t in disc.tracks]
        album_snapshot = self._album

        def work():
            try:
                return enrich_album_from_disc(
                    album_snapshot,
                    device=device,
                    track_numbers=track_numbers,
                )
            except Exception:
                log.debug('Disc metadata enrich failed', exc_info=True)
                return None

        def on_done(enriched) -> None:
            if self._disc is not disc or enriched is None:
                return
            current = self._album
            if current is None or current is album_snapshot:
                self._album = enriched
            else:
                # Online lookup won the race — copy only empty gaps.
                merged = gap_fill_album(current, enriched)
                if merged is current:
                    return
                self._album = merged
            self._fill_album_edit_fields(self._album)
            self._update_album_header(self._disc, self._album)
            if self._track_checks:
                self._refresh_track_fields_from_album()
            self._save_metadata_cache()
            src = (self._album.source if self._album else '') or ''
            if (force_ui or toast_if_cdtext) and src.startswith('cd-text'):
                self._toast(self._format_metadata_origin(src))

        run_in_background(
            work,
            on_done,
            name='ready2rip-cdmeta',
            is_current=lambda: self._disc is disc,
            owner=self,
        )

    def _apply_album(self, album: AlbumMetadata, *, announce: bool = True) -> None:
        # Keep disc track count aligned if lookup omitted some.
        self._album = album
        if self._disc is not None:
            self._ensure_album_tracks()
        # Keep current cover in memory/disk until a new fetch replaces it.
        # Clearing here used to wipe the cache on every MusicBrainz apply.
        self._render_album()
        if announce:
            origin = self._format_metadata_origin(album.source)
            if origin != _('No metadata'):
                self._toast(origin)
        self._save_metadata_cache()
        if self.store.get().fetch_artwork and self._artwork_source_options().any_enabled:
            self._start_artwork_fetch(self._album)
        if self.store.get().fetch_lyrics:
            self._start_lyrics_fetch(self._album)

    def _render_album(self, *, selected: dict[int, bool] | None = None) -> None:
        """Push ``self._album`` into the Album fields, header and track rows."""
        self._fill_album_edit_fields(self._album)
        self._update_album_header(self._disc, self._album)
        # Rebuild when Complete Tag Detail credit chevrons need to appear or disappear.
        from ready2rip.settings import normalize_tag_detail

        want_credits = normalize_tag_detail(self.store.get().tag_detail) == 'complete'
        same_rows = (
            self._disc is not None
            and self._track_checks
            and len(self._track_checks) == self._disc.track_count
            and want_credits == bool(getattr(self, '_show_track_credits', False))
        )
        if same_rows:
            self._refresh_track_fields_from_album()
        else:
            if selected is None:
                selected = {num: check.get_active() for num, check in self._track_checks.items()}
            self._rebuild_track_list(self._disc)
        if selected:
            for num, was in selected.items():
                if num in self._track_checks:
                    self._track_checks[num].set_active(was)
        self._refresh_lyrics_indicators()
        self._sync_rip_button()

    def _start_lyrics_fetch(self, album: AlbumMetadata) -> None:
        """Background LRCLIB lookup for tracks missing lyrics."""
        if album is None or not self.store.get().fetch_lyrics:
            return
        self._lyrics_generation += 1
        generation = self._lyrics_generation
        disc = self._disc
        self._toast(_('Fetching lyrics…'))

        def checked(track, _changed: bool) -> None:
            number = track.number

            def on_main() -> bool:
                self._on_lyrics_track_checked(generation, album, number)
                return GLib.SOURCE_REMOVE

            GLib.idle_add(on_main)

        def work():
            from ready2rip.metadata.lyrics import LrclibClient

            count = 0
            error: str | None = None
            try:
                count = LrclibClient().fetch_album(album, disc, only_missing=True, on_track=checked)
            except Exception as exc:
                error = str(exc)
            return count, error

        def on_done(result) -> None:
            count, error = result
            self._on_lyrics_finished(generation, album, count, error)

        run_in_background(
            work,
            on_done,
            name='ready2rip-lyrics',
            is_current=lambda: generation == self._lyrics_generation,
            owner=self,
        )

    def _on_lyrics_finished(
        self,
        generation: int,
        album: AlbumMetadata,
        count: int,
        error: str | None,
    ) -> None:
        if generation != self._lyrics_generation:
            return
        if self._album is not album:
            return
        self._refresh_lyrics_indicators()
        if error:
            self._toast(_('Lyrics fetch failed: {error}').format(error=error))
            return
        self._save_metadata_cache()
        if count:
            self._toast(
                ngettext(
                    'Lyrics found for {count} track',
                    'Lyrics found for {count} tracks',
                    count,
                ).format(count=count)
            )
        else:
            self._toast(_('No lyrics found'))

    def _on_lyrics_track_checked(
        self,
        generation: int,
        album: AlbumMetadata,
        _number: int,
    ) -> None:
        """One track was looked at: show its icon as soon as lyrics arrive."""
        if generation != self._lyrics_generation or self._album is not album:
            return
        self._refresh_lyrics_indicators()

    def _refresh_lyrics_indicators(self) -> None:
        """Show a lyrics button on each track that has lyrics, and only there.

        The icon column is only reserved while Fetch Lyrics is on or some track
        has lyrics, so it never leaves a blank gap when the feature is unused.
        """
        album = self._album
        enabled = bool(self.store.get().fetch_lyrics)
        any_lyrics = False
        for number, button in self._track_lyrics_buttons.items():
            kind = lyrics_kind(track_meta_for(album, number))
            label = LYRICS_KIND_LABELS.get(kind or '', '')
            any_lyrics = any_lyrics or kind is not None
            shown = _(label) if label else ''
            button.set_tooltip_text(shown or None)
            accessible = (
                _('{kind} for track {n}').format(kind=shown, n=f'{int(number):02d}')
                if shown
                else _('Lyrics for track {n}').format(n=f'{int(number):02d}')
            )
            button.update_property([Gtk.AccessibleProperty.LABEL], [accessible])
            button.ready2rip_accessible_label = accessible
            if kind is None and button.get_visible():
                button.popdown()
            button.set_visible(kind is not None)
        # At the minimum width the row button is hidden and the extras panel
        # carries a Lyrics button instead.
        tight = bool(self._track_tight)
        show_column = (enabled or any_lyrics) and not tight
        for button in self._track_lyrics_buttons.values():
            slot = button.get_parent()
            if slot is not None:
                slot.set_visible(show_column)
        header = self._track_lyrics_header
        if header is not None:
            header.set_visible(show_column)
        for number, button in self._track_lyrics_extras_buttons.items():
            has = lyrics_kind(track_meta_for(album, number)) is not None
            accessible = _('Lyrics for track {n}').format(n=f'{int(number):02d}')
            button.update_property([Gtk.AccessibleProperty.LABEL], [accessible])
            button.ready2rip_accessible_label = accessible
            if not has and button.get_visible():
                button.popdown()
            button.set_visible(has and tight)

    def _make_lyrics_popover(self, button: Gtk.MenuButton, number: int) -> None:
        """Build the popover for *number* from the current album (lazily)."""
        from ready2rip.ui.lyrics_popover import build_lyrics_popover

        view = lyrics_view(
            track_meta_for(self._album, number),
            fallback_title=_('Track {n}').format(n=f'{number:02d}'),
        )
        button.set_popover(build_lyrics_popover(view, number))

    def _choose_local_artwork(self) -> None:
        dialog = Gtk.FileDialog(title=_('Choose Album Artwork'))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        images = Gtk.FileFilter()
        images.set_name(_('Images'))
        for mime in (
            'image/jpeg',
            'image/png',
            'image/webp',
            'image/gif',
            'image/*',
        ):
            images.add_mime_type(mime)
        filters.append(images)
        all_files = Gtk.FileFilter()
        all_files.set_name(_('All Files'))
        all_files.add_pattern('*')
        filters.append(all_files)
        dialog.set_filters(filters)
        dialog.set_default_filter(images)

        def on_done(dlg: Gtk.FileDialog, result) -> None:
            try:
                file = dlg.open_finish(result)
            except GLib.Error:
                return
            if file is None:
                return
            path = file.get_path()
            if not path:
                self._toast(_('Could not read that file path'))
                return
            self._apply_local_artwork_path(path)

        dialog.open(host_widget(self), None, on_done)

    def _artwork_snapshot(self):
        """Cover state that Undo can restore."""
        cover_url = ''
        if self._album is not None:
            cover_url = self._album.cover_url or ''
        return (
            self._artwork,
            self._artwork_embed,
            self._artwork_embed_lossless,
            cover_url,
        )

    def _restore_artwork_snapshot(self, snap) -> None:
        """Put back the cover art, embeds, and cover URL from *snap*."""
        artwork, embed, embed_lossless, cover_url = snap
        self._art_generation += 1
        self._artwork = artwork
        self._artwork_embed = embed
        self._artwork_embed_lossless = embed_lossless
        if self._album is not None:
            self._album.cover_url = cover_url
        if artwork is None:
            self._show_placeholder_cover()
            self._sync_cover_action_sensitivity()
        else:
            self._show_artwork(artwork)
        self._schedule_cache_save()

    def _toast_artwork_undo(self, title: str, snap) -> None:
        toast = make_toast(
            title,
            timeout=5,
            button=_('Undo'),
            on_button=lambda: self._restore_artwork_snapshot(snap),
        )
        self.toast_overlay.add_toast(toast)

    def _apply_local_artwork_path(self, path: str) -> bool:
        """Replace the cover with a local image and offer Undo."""
        image = ArtworkFetcher().load_from_file(path)
        if image is None:
            self._toast(_('Could not load that image'))
            return False
        snap = self._artwork_snapshot()
        # Cancel any in-flight download so it does not overwrite local art.
        self._art_generation += 1
        self._artwork = image
        self._prepare_embed_artwork()
        self._show_artwork(image)
        album = self._ensure_album_tracks()
        album.cover_url = path
        self._schedule_cache_save()
        self._toast_artwork_undo(_('Artwork updated'), snap)
        return True

    def _clear_artwork(self) -> None:
        """Clear cover art from the UI."""
        from ready2rip.artwork.fetch import clear_cover_caches

        self._art_generation += 1
        clear_cover_caches()
        self._artwork = None
        self._artwork_embed = None
        self._artwork_embed_lossless = None
        self._show_placeholder_cover()
        self._sync_cover_action_sensitivity()

    def _start_artwork_fetch(self, album: AlbumMetadata) -> None:
        settings = self.store.get()
        if not settings.fetch_artwork:
            return
        sources = self._artwork_source_options()
        if not sources.any_enabled:
            return
        self._art_generation += 1
        generation = self._art_generation

        def work():
            try:
                image = ArtworkFetcher().fetch_best(album, sources=sources)
                error = None
            except Exception as exc:
                image = None
                error = str(exc)
            return image, error

        def on_done(result) -> None:
            image, error = result
            self._on_artwork_finished(generation, image, error)

        run_in_background(
            work,
            on_done,
            name='ready2rip-artwork',
            is_current=lambda: generation == self._art_generation,
            owner=self,
        )

    def _on_artwork_finished(
        self,
        generation: int,
        image: ArtworkImage | None,
        error: str | None,
    ) -> None:
        if generation != self._art_generation:
            return

        if error:
            self._toast(_('Artwork failed: {error}').format(error=error))
            return

        if image is None:
            self._toast(_('No artwork found'))
            return

        self._artwork = image
        self._prepare_embed_artwork()
        self._show_artwork(image, announce=True)
        self._schedule_cache_save()

    def _prepare_embed_artwork(self) -> None:
        if self._artwork is None:
            self._artwork_embed = None
            self._artwork_embed_lossless = None
            return
        settings = self.store.get()
        fetcher = ArtworkFetcher()
        # Preview-sized embeds for the UI; rip prepare_artwork re-encodes from
        # the full-res folder source so tags always get fresh JPEG Q90.
        try:
            self._artwork_embed = fetcher.resize(self._artwork, settings.artwork_max_size)
        except ValueError:
            self._artwork_embed = None
        try:
            self._artwork_embed_lossless = fetcher.resize(
                self._artwork, settings.artwork_max_size_lossless
            )
        except ValueError:
            self._artwork_embed_lossless = None

    def _show_artwork(self, image: ArtworkImage, *, announce: bool = False) -> None:
        """Show *image* in a cover frame that matches its aspect ratio."""
        size = getattr(self, '_cover_display_size', self._COVER_SIZE)
        self._apply_cover_display_size(size)

        generation = self._art_generation
        if not apply_artwork_to_picture(
            self.cover_picture,
            image,
            edge=size,
            is_current=lambda: (
                self._artwork is image
                and self._art_generation == generation
                and getattr(self, '_cover_display_size', None) == size
            ),
            on_applied=self._sync_cover_widgets_to_paintable,
        ):
            self._show_placeholder_cover()
            self._sync_cover_action_sensitivity()
            return

        self.cover_placeholder.set_visible(False)
        self._set_cover_frame_empty(False)
        self._update_cover_size_label()
        self._sync_cover_action_sensitivity()
        if announce:
            self._toast(self._format_art_origin(image.source))

    def _show_lookup_toast(self, title: str) -> None:
        """Bottom toast while metadata lookup is in flight (no auto-dismiss)."""
        self._dismiss_lookup_toast()
        toast = make_toast(title, timeout=0, high_priority=True)
        self._lookup_toast = toast
        self.toast_overlay.add_toast(toast)

    def _dismiss_lookup_toast(self) -> None:
        toast = self._lookup_toast
        self._lookup_toast = None
        if toast is not None:
            toast.dismiss()
