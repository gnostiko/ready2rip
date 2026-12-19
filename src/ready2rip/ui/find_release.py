# SPDX-License-Identifier: GPL-3.0-or-later
"""Find Release dialog: search MusicBrainz and choose the release for this disc.

Opened only by the user: the header search button, the main menu or Ctrl+F (or
the "Change…" action of the matched-release toast). The search entry is
prefilled from the Album fields; the disc's own matches (Disc ID / fuzzy TOC)
are listed above the text search results. The automatic lookup on disc insert
never opens it; it applies the closest match by itself.

Typing is debounced (Gtk.SearchEntry ``search-delay``); IDs, links and barcodes
run at once on Enter or paste. Each search cancels the previous one. All
MusicBrainz traffic goes through ReleaseSearchClient (User-Agent, 1 req/s).
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gio, GLib, Gtk

from ready2rip.metadata.models import AlbumMetadata
from ready2rip.metadata.providers import LookupCancelled
from ready2rip.metadata.release_search import (
    MIN_TEXT_QUERY_CHARS,
    MatchLevel,
    ParsedQuery,
    QueryKind,
    ReleaseCandidate,
    ReleaseSearchClient,
    SearchError,
    disc_track_lengths_s,
    friendly_error,
    match_badge,
    match_tooltip,
    parse_query,
    rank_candidates,
    submission_url,
)
from ready2rip.ui.async_util import BackgroundDoneSkipped, run_in_background
from ready2rip.ui.widgets import loading_spinner

log = logging.getLogger(__name__)

THUMB_SIZE = 48
SEARCH_DELAY_MS = 500
# Thumbnails are fetched from the Cover Art Archive (not MusicBrainz); keep a
# small in-process cache so reopening the dialog does not refetch them.
_THUMB_CACHE: dict[str, bytes | None] = {}
_THUMB_LOCK = threading.Lock()

ChosenCallback = Callable[[AlbumMetadata, ReleaseCandidate], None]


def _esc(text: str) -> str:
    return GLib.markup_escape_text(text or '')


class FindReleaseDialog(Adw.Dialog):
    """Search MusicBrainz releases and apply one to the current disc."""

    def __init__(
        self,
        *,
        query: str = '',
        disc=None,
        ids=None,
        rich_credits: bool = True,
        disc_candidates: list[ReleaseCandidate] | None = None,
        on_chosen: ChosenCallback | None = None,
        on_disc_candidates: Callable[[list[ReleaseCandidate]], None] | None = None,
    ) -> None:
        super().__init__()
        self._disc = disc
        self._ids = ids
        # Lookups always request full credits; Tag Detail filters at write time.
        del rich_credits
        self._rich_credits = True
        self._on_chosen = on_chosen
        self._on_disc_candidates = on_disc_candidates
        self._disc_track_count = disc.track_count if disc is not None else 0
        self._disc_lengths = disc_track_lengths_s(disc)
        self._disc_candidates: list[ReleaseCandidate] | None = (
            list(disc_candidates) if disc_candidates is not None else None
        )
        self._search_candidates: list[ReleaseCandidate] = []
        self._search_total = 0
        self._last_query = parse_query('')
        self._searched_query: ParsedQuery | None = None
        self._client: ReleaseSearchClient | None = None
        self._generation = 0
        self._busy_loading_release = False
        self._closed = False
        self._rows: dict[int, tuple[Adw.ActionRow, ReleaseCandidate]] = {}
        self._thumb_queue: deque[tuple[str, Gtk.Widget]] = deque()
        self._thumb_thread: threading.Thread | None = None

        self.set_title('Find Release')
        self.set_content_width(640)
        self.set_content_height(640)

        self._toasts = Adw.ToastOverlay()
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        self._entry = Gtk.SearchEntry(
            hexpand=True,
            placeholder_text='Artist – album, barcode, catalog number or MusicBrainz link',
        )
        self._entry.set_search_delay(SEARCH_DELAY_MS)
        self._entry.update_property([Gtk.AccessibleProperty.LABEL], ['Search MusicBrainz releases'])
        clamp = Adw.Clamp(maximum_size=600, child=self._entry)
        self._search_bar = Gtk.SearchBar(search_mode_enabled=True, show_close_button=False)
        self._search_bar.set_child(clamp)
        self._search_bar.connect_entry(self._entry)
        toolbar.add_top_bar(self._search_bar)

        self._stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self._stack.add_named(self._build_results_page(), 'results')
        self._stack.add_named(self._build_loading_page(), 'loading')
        self._start_page = Adw.StatusPage(
            icon_name='system-search-symbolic',
            title='Find a Release',
            description=(
                'Search by artist and album, barcode or catalog number, '
                'or paste a MusicBrainz release link'
            ),
        )
        self._stack.add_named(self._start_page, 'start')
        self._stack.add_named(self._build_empty_page(), 'empty')
        self._stack.add_named(self._build_error_page(), 'error')
        self._offline_page = Adw.StatusPage(
            icon_name='network-offline-symbolic',
            title='No Internet Connection',
            description='Connect to the internet to search MusicBrainz. '
            'The search runs again when you are back online.',
        )
        self._stack.add_named(self._offline_page, 'offline')
        toolbar.set_content(self._stack)
        self._toasts.set_child(toolbar)
        self.set_child(self._toasts)

        self._monitor = Gio.NetworkMonitor.get_default()
        self._net_handler = self._monitor.connect('network-changed', self._on_network_changed)
        self._entry.connect('search-changed', self._on_search_changed)
        self._entry.connect('activate', self._on_entry_activate)
        self.connect('closed', self._on_closed)

        self._entry.set_text(query or '')
        self._entry.set_position(-1)
        self.set_focus(self._entry)
        GLib.idle_add(self._initial_load)

    # —— Pages ——

    def _build_results_page(self) -> Gtk.Widget:
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=24,
            margin_top=18,
            margin_bottom=18,
            margin_start=12,
            margin_end=12,
        )
        self._disc_group = Adw.PreferencesGroup(title='Matches for This Disc')
        self._disc_list = self._new_list()
        self._disc_group.add(self._disc_list)
        box.append(self._disc_group)

        self._search_group = Adw.PreferencesGroup(title='Search Results')
        self._search_spinner = loading_spinner(visible=False, valign=Gtk.Align.CENTER)
        self._search_group.set_header_suffix(self._search_spinner)
        self._search_list = self._new_list()
        self._search_group.add(self._search_list)
        self._search_empty = Gtk.Label(
            label='No other releases found',
            css_classes=['dimmed'],
            margin_top=12,
            margin_bottom=12,
            visible=False,
        )
        self._search_group.add(self._search_empty)
        box.append(self._search_group)

        self._more_button = Gtk.Button(
            label='Show More Results',
            halign=Gtk.Align.CENTER,
            css_classes=['pill'],
            visible=False,
        )
        self._more_button.connect('clicked', self._on_more_clicked)
        box.append(self._more_button)

        clamp = Adw.Clamp(maximum_size=600, child=box)
        return Gtk.ScrolledWindow(child=clamp, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)

    @staticmethod
    def _new_list() -> Gtk.ListBox:
        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listbox.add_css_class('boxed-list')
        return listbox

    def _build_loading_page(self) -> Gtk.Widget:
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            valign=Gtk.Align.CENTER,
            halign=Gtk.Align.CENTER,
        )
        spinner = loading_spinner(width_request=32, height_request=32)
        box.append(spinner)
        self._loading_label = Gtk.Label(label='Searching MusicBrainz…', css_classes=['dimmed'])
        box.append(self._loading_label)
        box.update_property([Gtk.AccessibleProperty.LABEL], ['Searching MusicBrainz'])
        return box

    def _build_empty_page(self) -> Gtk.Widget:
        self._empty_page = Adw.StatusPage(
            icon_name='system-search-symbolic',
            title='No Releases Found',
            description='Try a different spelling, or search by barcode or catalog number',
        )
        url = submission_url(self._ids)
        if url:
            button = Gtk.Button(
                label='Add Disc to MusicBrainz',
                halign=Gtk.Align.CENTER,
                css_classes=['pill'],
                tooltip_text='Open MusicBrainz to attach this disc to a release or add a new one',
            )
            button.connect(
                'clicked',
                lambda *_: Gtk.UriLauncher.new(url).launch(self._root_window(), None, None, None),
            )
            self._empty_page.set_child(button)
        return self._empty_page

    def _build_error_page(self) -> Gtk.Widget:
        self._error_page = Adw.StatusPage(
            icon_name='dialog-warning-symbolic',
            title='Could Not Reach MusicBrainz',
        )
        retry = Gtk.Button(
            label='Try Again',
            halign=Gtk.Align.CENTER,
            css_classes=['pill', 'suggested-action'],
        )
        retry.connect('clicked', lambda *_: self._run(self._last_query, force=True))
        self._error_page.set_child(retry)
        return self._error_page

    def _root_window(self) -> Gtk.Window | None:
        root = self.get_root()
        return root if isinstance(root, Gtk.Window) else None

    # —— Flow ——

    def _initial_load(self) -> bool:
        if self._closed:
            return GLib.SOURCE_REMOVE
        query = parse_query(self._entry.get_text())
        self._run(query, force=True)
        return GLib.SOURCE_REMOVE

    def _on_search_changed(self, _entry) -> None:
        self._run(parse_query(self._entry.get_text()))

    def _on_entry_activate(self, _entry) -> None:
        self._run(parse_query(self._entry.get_text()), force=True)

    def _on_more_clicked(self, *_args) -> None:
        self._run(self._last_query, force=True, offset=len(self._search_candidates))

    def _on_network_changed(self, _monitor, available: bool) -> None:
        if available and self._stack.get_visible_child_name() == 'offline':
            self._run(self._last_query, force=True)

    def _needs_disc_lookup(self) -> bool:
        return self._disc_candidates is None and self._ids is not None and self._disc is not None

    def _run(self, query, *, force: bool = False, offset: int = 0) -> None:
        if self._closed or self._busy_loading_release:
            return
        if query.kind is QueryKind.TEXT and len(query.value) < MIN_TEXT_QUERY_CHARS and not force:
            return
        if not force and offset == 0 and query == self._last_query:
            return
        self._last_query = query
        if self._client is not None:
            self._client.cancel()
        self._generation += 1
        generation = self._generation
        want_disc = self._needs_disc_lookup()
        want_search = query.kind is not QueryKind.EMPTY
        if not want_disc and not want_search:
            self._search_candidates = []
            self._search_total = 0
            self._show_results()
            return
        if not self._monitor.get_network_available():
            self._stack.set_visible_child_name('offline')
            return
        client = ReleaseSearchClient(rich_credits=self._rich_credits)
        self._client = client
        if offset == 0:
            self._search_candidates = []
            self._search_total = 0
        self._set_loading(True, offset=offset)
        disc = self._disc
        ids = self._ids
        n = self._disc_track_count

        def work() -> None:
            try:
                if want_disc:
                    found = client.lookup_disc(ids, n)
                    GLib.idle_add(self._deliver_disc, generation, found)
                results: list[ReleaseCandidate] = []
                total = 0
                if want_search:
                    if query.kind is QueryKind.RELEASE_ID:
                        results = [client.lookup_release_id(query.value, disc_track_count=n)]
                        total = 1
                    else:
                        results, total = client.search(query, offset=offset)
                GLib.idle_add(self._deliver_search, generation, results, total, offset)
                if results and disc is not None:
                    self._hydrate_lengths(client, generation, results)
            except LookupCancelled:
                raise BackgroundDoneSkipped from None
            except SearchError as exc:
                GLib.idle_add(self._deliver_error, generation, str(exc), exc.offline)
            except Exception as exc:  # unexpected parse error etc.
                log.exception('Find Release failed')
                GLib.idle_add(self._deliver_error, generation, str(exc), False)

        # Intermediate idle_add deliveries stay inside work; on_done is a no-op.
        run_in_background(
            work,
            lambda _result: None,
            name='ready2rip-find-release',
            is_current=lambda: generation == self._generation and not self._closed,
        )

    def _hydrate_lengths(self, client: ReleaseSearchClient, generation: int, results) -> None:
        """Fetch track lengths for the best few same-count hits (badge upgrade)."""
        ranked = rank_candidates(
            list(results), disc_track_count=self._disc_track_count, disc_lengths=self._disc_lengths
        )
        todo = [c for c in ranked if c.match is MatchLevel.TRACKS and c.release_id][:3]
        for cand in todo:
            album = client.load_tracklist(cand.release_id, disc_track_count=self._disc_track_count)
            if album is not None:
                GLib.idle_add(self._deliver_tracklist, generation, cand, album)

    def _deliver_disc(self, generation: int, found: list[ReleaseCandidate]) -> bool:
        if generation != self._generation or self._closed:
            return GLib.SOURCE_REMOVE
        self._disc_candidates = found
        if self._on_disc_candidates is not None:
            self._on_disc_candidates(found)
        self._show_results(searching=self._last_query.kind is not QueryKind.EMPTY)
        return GLib.SOURCE_REMOVE

    def _deliver_search(self, generation, results, total, offset) -> bool:
        if generation != self._generation or self._closed:
            return GLib.SOURCE_REMOVE
        known = {c.release_id for c in self._disc_candidates or [] if c.release_id}
        fresh = [c for c in results if not (c.release_id and c.release_id in known)]
        self._search_candidates = (self._search_candidates if offset else []) + fresh
        self._search_total = total
        self._searched_query = self._last_query
        self._set_loading(False)
        self._show_results()
        return GLib.SOURCE_REMOVE

    def _deliver_tracklist(self, generation, cand: ReleaseCandidate, album: AlbumMetadata) -> bool:
        if generation != self._generation or self._closed:
            return GLib.SOURCE_REMOVE
        cand.album = album
        rank_candidates(
            [cand], disc_track_count=self._disc_track_count, disc_lengths=self._disc_lengths
        )
        for row, row_cand in self._rows.values():
            if row_cand is cand:
                self._set_row_badge(row, cand)
        return GLib.SOURCE_REMOVE

    def _deliver_error(self, generation: int, message: str, offline: bool) -> bool:
        if generation != self._generation or self._closed:
            return GLib.SOURCE_REMOVE
        self._set_loading(False)
        if offline:
            self._stack.set_visible_child_name('offline')
            return GLib.SOURCE_REMOVE
        if self._disc_candidates or self._search_candidates:
            self._show_results()
            self._toast(friendly_error(message))
            return GLib.SOURCE_REMOVE
        self._error_page.set_description(friendly_error(message))
        self._stack.set_visible_child_name('error')
        return GLib.SOURCE_REMOVE

    def _set_loading(self, loading: bool, *, offset: int = 0) -> None:
        self._search_spinner.set_visible(loading)
        self._more_button.set_sensitive(not loading)
        has_rows = bool(self._disc_candidates) or (offset > 0 and self._search_candidates)
        if loading and not has_rows:
            label = (
                'Looking up this disc…' if self._needs_disc_lookup() else 'Searching MusicBrainz…'
            )
            self._loading_label.set_label(label)
            self._stack.set_visible_child_name('loading')

    # —— Rendering ——

    def _show_results(self, *, searching: bool = False) -> None:
        disc = rank_candidates(
            list(self._disc_candidates or []),
            disc_track_count=self._disc_track_count,
            disc_lengths=self._disc_lengths,
        )
        found = rank_candidates(
            list(self._search_candidates),
            disc_track_count=self._disc_track_count,
            disc_lengths=self._disc_lengths,
        )
        query_empty = self._last_query.kind is QueryKind.EMPTY
        if not disc and not found and not searching:
            self._stack.set_visible_child_name('start' if query_empty else 'empty')
            return
        self._rows.clear()
        self._disc_list.remove_all()
        self._search_list.remove_all()
        self._disc_group.set_visible(bool(disc))
        for cand in disc:
            self._disc_list.append(self._build_row(cand))
        # Chooser mode prefills the entry without searching: only show the group
        # once a search for the current text has run (or is running).
        searched = not query_empty and self._searched_query == self._last_query
        self._search_group.set_visible(bool(found) or searching or searched)
        for cand in found:
            self._search_list.append(self._build_row(cand))
        self._search_list.set_visible(bool(found))
        self._search_empty.set_visible(not found and not searching and searched)
        remaining = self._search_total - len(self._search_candidates)
        self._more_button.set_visible(bool(found) and remaining > 0)
        self._stack.set_visible_child_name('results')

    def _build_row(self, cand: ReleaseCandidate) -> Adw.ActionRow:
        title = _esc(cand.title or 'Unknown Album')
        if cand.disambiguation:
            title += f' <span alpha="60%">({_esc(cand.disambiguation)})</span>'
        row = Adw.ActionRow(title=title, subtitle=_esc(cand.subtitle()), activatable=True)
        row.set_subtitle_lines(0)  # wrap fully at narrow widths; one line when wide
        tips = []
        if cand.barcode:
            tips.append(f'Barcode {cand.barcode}')
        if cand.catalog_numbers:
            tips.append('Catalog ' + ', '.join(cand.catalog_numbers))
        if tips:
            row.set_tooltip_text(' · '.join(tips))

        thumb = Gtk.Image(
            icon_name='media-optical-cd-audio-symbolic',
            pixel_size=24,
            hexpand=True,
            halign=Gtk.Align.CENTER,
        )
        thumb.add_css_class('dimmed')
        # Fixed 48×48 slot so row titles stay aligned; the visible frame
        # inside it shrinks to the image's aspect once the thumb loads.
        slot = Gtk.Box(
            width_request=THUMB_SIZE,
            height_request=THUMB_SIZE,
            hexpand=False,
            valign=Gtk.Align.CENTER,
        )
        frame = Gtk.Box(
            width_request=THUMB_SIZE,
            height_request=THUMB_SIZE,
            hexpand=False,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
            css_classes=['ready2rip-release-thumb'],
        )
        frame.set_overflow(Gtk.Overflow.HIDDEN)
        frame.append(thumb)
        slot.append(frame)
        row.add_prefix(slot)

        suffix = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        badge = Gtk.Label(css_classes=['caption-heading'])
        spinner = loading_spinner(visible=False)
        suffix.append(badge)
        suffix.append(spinner)
        row.add_suffix(suffix)
        row._ready2rip_badge = badge  # type: ignore[attr-defined]
        row._ready2rip_spinner = spinner  # type: ignore[attr-defined]
        self._set_row_badge(row, cand)

        row.connect('activated', self._on_row_activated, cand)
        self._rows[id(row)] = (row, cand)
        if cand.release_id:
            self._queue_thumbnail(cand.release_id, frame)
        return row

    def _set_row_badge(self, row: Adw.ActionRow, cand: ReleaseCandidate) -> None:
        badge: Gtk.Label = row._ready2rip_badge  # type: ignore[attr-defined]
        text, style = match_badge(cand, self._disc_track_count)
        for cls in ('success', 'warning', 'dimmed'):
            badge.remove_css_class(cls)
        badge.add_css_class({'success': 'success', 'warning': 'warning'}.get(style, 'dimmed'))
        badge.set_label(text)
        badge.set_visible(bool(text))
        tip = match_tooltip(cand, self._disc_track_count)
        badge.set_tooltip_text(tip or None)
        row.update_property(
            [Gtk.AccessibleProperty.DESCRIPTION], [f'{text}. {tip}' if text else '']
        )

    # —— Thumbnails ——

    def _queue_thumbnail(self, release_id: str, frame: Gtk.Box) -> None:
        with _THUMB_LOCK:
            cached = _THUMB_CACHE.get(release_id, ...)
        if cached is not ...:
            if cached:
                self._set_thumbnail(frame, cached)
            return
        self._thumb_queue.append((release_id, frame))
        if self._thumb_thread is None or not self._thumb_thread.is_alive():
            self._thumb_thread = threading.Thread(
                target=self._thumb_worker, daemon=True, name='ready2rip-release-thumbs'
            )
            self._thumb_thread.start()

    def _thumb_worker(self) -> None:
        from ready2rip.artwork.fetch import CAA_RELEASE, ArtworkFetcher

        fetcher = ArtworkFetcher()
        fetcher.timeout = 10
        while not self._closed:
            try:
                release_id, frame = self._thumb_queue.popleft()
            except IndexError:
                return
            with _THUMB_LOCK:
                known = release_id in _THUMB_CACHE
                data = _THUMB_CACHE.get(release_id)
            if not known:
                url = (
                    CAA_RELEASE.format(mbid=release_id) + '/front-250'
                )  # CAA sizes: 250, 500, 1200
                image = fetcher._download_image(url, source='coverartarchive')
                data = image.data if image is not None else None
                with _THUMB_LOCK:
                    _THUMB_CACHE[release_id] = data
            if data:
                GLib.idle_add(self._set_thumbnail_idle, frame, data)

    def _set_thumbnail_idle(self, frame: Gtk.Box, data: bytes) -> bool:
        if not self._closed:
            self._set_thumbnail(frame, data)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _set_thumbnail(frame: Gtk.Box, data: bytes) -> None:
        from ready2rip.artwork.fetch import (
            ArtworkImage,
            cover_texture_from_artwork,
            logical_size_from_texture,
            logical_size_paintable,
            widget_scale_factor,
        )

        image = ArtworkImage(data, 'image/jpeg', 0, 0, 'coverartarchive')
        scale = widget_scale_factor(frame)
        texture = cover_texture_from_artwork(image, edge=THUMB_SIZE * scale)
        if texture is None:
            return
        width, height = logical_size_from_texture(texture, scale)
        frame.set_size_request(width, height)
        picture = Gtk.Picture(
            content_fit=Gtk.ContentFit.FILL,
            can_shrink=True,
            hexpand=True,
            vexpand=True,
        )
        picture.set_paintable(logical_size_paintable(texture, width, height))
        picture.update_property([Gtk.AccessibleProperty.LABEL], ['Cover'])
        child = frame.get_first_child()
        if child is not None:
            frame.remove(child)
        frame.append(picture)

    # —— Choosing ——

    def _on_row_activated(self, row: Adw.ActionRow, cand: ReleaseCandidate) -> None:
        if self._busy_loading_release:
            return
        if cand.is_stub or not cand.release_id:
            if cand.album is not None:
                self._finish(cand.album, cand)
            return
        self._busy_loading_release = True
        if self._client is not None:
            self._client.cancel()  # stop searches/hydration; loading wins
        spinner = row._ready2rip_spinner  # type: ignore[attr-defined]
        badge: Gtk.Label = row._ready2rip_badge  # type: ignore[attr-defined]
        badge.set_visible(False)
        spinner.set_visible(True)
        self._set_rows_sensitive(False, keep=row)
        client = ReleaseSearchClient(rich_credits=self._rich_credits)
        self._client = client
        discid = ''
        if cand.match is MatchLevel.DISC_ID and self._ids is not None:
            discid = self._ids.musicbrainz_discid or ''
        n = self._disc_track_count

        def work():
            try:
                album = client.load_release(cand.release_id, discid=discid, disc_track_count=n)
                return ('ok', album, cand)
            except LookupCancelled:
                raise BackgroundDoneSkipped from None
            except Exception as exc:
                return ('err', row, cand, str(exc))

        def on_done(result) -> None:
            if result[0] == 'ok':
                _, album, cand_done = result
                self._finish_idle(album, cand_done)
            else:
                _, row_failed, cand_failed, message = result
                self._load_failed(row_failed, cand_failed, message)

        run_in_background(
            work,
            on_done,
            name='ready2rip-load-release',
            is_current=lambda: not self._closed,
        )

    def _set_rows_sensitive(self, sensitive: bool, *, keep: Gtk.Widget | None = None) -> None:
        for row, _cand in self._rows.values():
            if row is not keep:
                row.set_sensitive(sensitive)
        self._entry.set_sensitive(sensitive)

    def _load_failed(self, row: Adw.ActionRow, cand: ReleaseCandidate, message: str) -> bool:
        if self._closed:
            return GLib.SOURCE_REMOVE
        self._busy_loading_release = False
        row._ready2rip_spinner.set_visible(False)  # type: ignore[attr-defined]
        self._set_row_badge(row, cand)
        self._set_rows_sensitive(True)
        self._toast(f'Could not load release: {message}')
        return GLib.SOURCE_REMOVE

    def _finish_idle(self, album: AlbumMetadata, cand: ReleaseCandidate) -> bool:
        if not self._closed:
            self._finish(album, cand)
        return GLib.SOURCE_REMOVE

    def _finish(self, album: AlbumMetadata, cand: ReleaseCandidate) -> None:
        callback = self._on_chosen
        self._on_chosen = None
        self.close()
        if callback is not None:
            callback(album, cand)

    def _toast(self, text: str) -> None:
        toast = Adw.Toast(title=_esc(text))
        toast.set_timeout(5)
        self._toasts.add_toast(toast)

    def _on_closed(self, *_args) -> None:
        self._closed = True
        self._thumb_queue.clear()
        if self._client is not None:
            self._client.cancel()
        if self._net_handler:
            self._monitor.disconnect(self._net_handler)
            self._net_handler = 0
