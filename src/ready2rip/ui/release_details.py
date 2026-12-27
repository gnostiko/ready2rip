# SPDX-License-Identifier: GPL-3.0-or-later
"""Release Details: a collapsed Adw.ExpanderRow below the Tracks list.

HIG (Boxed Lists, Expander Rows): secondary, less-used fields live in a
collapsible row so the main view stays short. The section reads like the
Album card at rest: "property" rows show the values. An Edit button in the
header (the same Edit / Done pattern as the Tracks list) swaps them for
Adw.EntryRow / Adw.ComboRow / Adw.SwitchRow. Identifiers stay read-only with a
copy button, and Open in MusicBrainz works in both modes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, Gtk

from ready2rip.i18n import _
from ready2rip.metadata.album_edit import mark_album_edited
from ready2rip.metadata.models import AlbumMetadata
from ready2rip.metadata.release_details import (
    NOT_SET,
    REASON_ARTISTS,
    REASON_TYPE,
    REASON_VARIOUS,
    RELEASE_STATUSES,
    RELEASE_TYPES,
    TEXT_FIELDS_ARTIST,
    TEXT_FIELDS_EDITION,
    TEXT_FIELDS_TOP,
    TextField,
    album_artist_ids,
    choice_list,
    compilation_effective,
    compilation_note,
    compilation_reason,
    is_discid,
    is_mbid,
    normalize_country,
    normalize_release_type,
    normalize_status,
    release_url,
)
from ready2rip.ui.album_edit import constrain_column_row

if TYPE_CHECKING:
    from ready2rip.window import Ready2RipWindow


class ReleaseDetails:
    """Owns the Additional Release Tags rows and keeps them in sync with the album."""

    def __init__(self, window: Ready2RipWindow, group: Adw.PreferencesGroup) -> None:
        self._window = window
        self._suppress = False
        self._entries: dict[str, Adw.EntryRow] = {}
        self._views: dict[str, Adw.ActionRow] = {}
        self._editable = True
        self._editing = False

        self.expander = Adw.ExpanderRow(title=_('Additional Release Tags'))
        self._edit_button = Gtk.Button(label=_('Edit'), valign=Gtk.Align.CENTER)
        self._edit_button.add_css_class('flat')
        self._edit_button.connect('clicked', self._on_edit_clicked)
        self.expander.add_suffix(self._edit_button)
        group.add(self.expander)

        self._empty_row = Adw.ActionRow(
            title=_('No Additional Release Tags Yet'),
            subtitle=_('Choose Edit to add a label, catalog number, barcode and more'),
            use_markup=False,
        )
        self._empty_row.add_css_class('dimmed')
        constrain_column_row(self._empty_row)
        self.expander.add_row(self._empty_row)

        for spec in TEXT_FIELDS_TOP:
            self._add_entry(spec)
        self._status_row, self._status_items = self._add_combo(
            _('Release Status'), 'status', RELEASE_STATUSES
        )
        self._type_row, self._type_items = self._add_combo(
            _('Release Type'), 'release_group_primary_type', RELEASE_TYPES
        )
        for spec in TEXT_FIELDS_EDITION + TEXT_FIELDS_ARTIST:
            self._add_entry(spec)

        self._compilation = Adw.SwitchRow(title=_('Compilation'))
        self._compilation.connect('notify::active', self._on_compilation)
        self.expander.add_row(self._compilation)
        self._views['compilation'] = self._add_view(_('Compilation'))

        self._release_id_row = self._add_id_row(_('MusicBrainz Release ID'))
        self._group_id_row = self._add_id_row(_('MusicBrainz Release Group ID'))
        self._artist_id_row = self._add_id_row(_('MusicBrainz Album Artist ID'))
        self._disc_id_row = self._add_id_row(_('MusicBrainz Disc ID'))

        self._open_row = Adw.ActionRow(title=_('Open in MusicBrainz'), activatable=True)
        constrain_column_row(self._open_row)
        self._open_row.add_suffix(
            Gtk.Image(
                icon_name='adw-external-link-symbolic',
                accessible_role=Gtk.AccessibleRole.PRESENTATION,
            )
        )
        self._open_row.connect('activated', self._on_open)
        self.expander.add_row(self._open_row)

        store = window.store
        self.expander.set_expanded(store.load_release_details_expanded())
        self.expander.connect('notify::expanded', self._on_expanded)
        self.fill(None)

    def _on_expanded(self, row: Adw.ExpanderRow, *_args) -> None:
        self._window.store.save_release_details_expanded(row.get_expanded())
        if not row.get_expanded() and self._editing:
            self.set_editing(False)

    # —— Row builders ——

    def _add_view(self, title: str) -> Adw.ActionRow:
        """Read-only "property" row (title above, value below)."""
        row = Adw.ActionRow(title=title, use_markup=False, subtitle_selectable=True)
        row.add_css_class('property')
        constrain_column_row(row)
        self.expander.add_row(row)
        return row

    def _add_entry(self, spec: TextField) -> Adw.EntryRow:
        title = _(spec.title)
        self._views[spec.attr] = self._add_view(title)
        row = Adw.EntryRow(title=title)
        constrain_column_row(row)
        row.connect('map', lambda *_args: constrain_column_row(row))
        row.connect('changed', self._on_entry_changed, spec.attr)
        self.expander.add_row(row)
        self._entries[spec.attr] = row
        return row

    def _add_combo(self, title: str, attr: str, choices: tuple[str, ...]):
        self._views[attr] = self._add_view(title)
        canonical = choice_list(choices, '')
        items = Gtk.StringList.new([self._display_choice(value) for value in canonical])
        row = Adw.ComboRow(title=title, model=items)
        constrain_column_row(row)
        row.connect('notify::selected', self._on_combo_changed, attr)
        self.expander.add_row(row)
        row._ready2rip_choices = canonical  # type: ignore[attr-defined]
        return row, items

    @staticmethod
    def _display_choice(value: str) -> str:
        """Show a translated label; stored MusicBrainz values stay English."""
        if not value:
            return ''
        if value == NOT_SET or value in RELEASE_STATUSES or value in RELEASE_TYPES:
            return _(value)
        return value

    def _add_id_row(self, title: str) -> Adw.ActionRow:
        row = Adw.ActionRow(title=title, subtitle_selectable=True)
        row.add_css_class('property')
        constrain_column_row(row)
        copy = Gtk.Button(
            icon_name='edit-copy-symbolic',
            valign=Gtk.Align.CENTER,
            tooltip_text=_('Copy'),
            css_classes=['flat'],
        )
        # Translators: {field} is the identifier row title.
        copy.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Copy {field}').format(field=title)]
        )
        copy.connect('clicked', lambda *_: self._copy(row.get_subtitle() or ''))
        row.add_suffix(copy)
        self.expander.add_row(row)
        return row

    # —— Album → rows ——

    def fill(self, album: AlbumMetadata | None) -> None:
        if album is None:
            self._editing = False
        self._suppress = True
        try:
            for attr, row in self._entries.items():
                row.set_text(str(getattr(album, attr, '') or '') if album else '')
            self._set_combo(
                self._status_row,
                self._status_items,
                RELEASE_STATUSES,
                normalize_status(album.status) if album else '',
            )
            self._set_combo(
                self._type_row,
                self._type_items,
                RELEASE_TYPES,
                normalize_release_type(album.release_group_primary_type) if album else '',
            )
            rid = album.musicbrainz_release_id if album else ''
            gid = album.musicbrainz_release_group_id if album else ''
            self._release_id_row.set_subtitle(rid if is_mbid(rid) else '')
            self._group_id_row.set_subtitle(gid if is_mbid(gid) else '')
            self._artist_id_row.set_subtitle('; '.join(album_artist_ids(album)))
            disc = (album.discid if album else '') or ''
            self._disc_id_row.set_subtitle(disc.strip() if is_discid(disc) else '')
        finally:
            self._suppress = False
        self.sync()

    def _set_combo(self, row, items: Gtk.StringList, choices, current: str) -> None:
        wanted = choice_list(choices, current)
        shown = [self._display_choice(value) for value in wanted]
        if [items.get_string(i) for i in range(items.get_n_items())] != shown:
            items.splice(0, items.get_n_items(), shown)
        row._ready2rip_choices = wanted  # type: ignore[attr-defined]
        row.set_selected(wanted.index(current) if current else 0)

    def sync(self) -> None:
        """Row visibility and compilation state (no album writes)."""
        window = self._window
        album = window._album
        editing = self._editing
        # Read-only identifiers: hidden when empty (nothing to copy or open).
        for row in self._id_rows():
            row.set_visible(bool(row.get_subtitle()))
        self._open_row.set_visible(bool(release_url(album)))
        active, forced = compilation_effective(album)
        self._suppress = True
        try:
            self._compilation.set_active(active)
        finally:
            self._suppress = False
        note = compilation_note(album)
        self._compilation.set_subtitle(_(note) if note else '')
        self._compilation.set_sensitive(self._editable and not forced)

        # Edit mode shows the editors; otherwise the values, filled ones only.
        shown = 0
        for attr, entry in self._entries.items():
            entry.set_visible(editing)
            value = str(getattr(album, attr, '') or '').strip()
            if attr == 'country':
                value = normalize_country(value)
            shown += self._show_view(attr, value, editing)
        status = normalize_status(album.status) if album else ''
        rtype = normalize_release_type(album.release_group_primary_type) if album else ''
        self._status_row.set_visible(editing)
        self._type_row.set_visible(editing)
        shown += self._show_view('status', self._display_choice(status) if status else '', editing)
        shown += self._show_view(
            'release_group_primary_type',
            self._display_choice(rtype) if rtype else '',
            editing,
        )
        self._compilation.set_visible(editing)
        comp_text = ''
        if active:
            reason = compilation_reason(album)
            comp_text = {
                REASON_VARIOUS: _('Yes · Various Artists'),
                REASON_TYPE: _('Yes · MusicBrainz compilation'),
                REASON_ARTISTS: _('Yes · tracks by different artists'),
            }.get(reason, _('Yes'))
        shown += self._show_view('compilation', comp_text, editing)
        ids = any(row.get_subtitle() for row in self._id_rows())
        self._empty_row.set_visible(not editing and not shown and not ids)
        self._sync_edit_button()

    def _id_rows(self) -> tuple[Adw.ActionRow, ...]:
        return (self._release_id_row, self._group_id_row, self._artist_id_row, self._disc_id_row)

    def _show_view(self, attr: str, value: str, editing: bool) -> int:
        """Fill the read-only row; return 1 when it is shown (has a value)."""
        row = self._views[attr]
        row.set_subtitle(value)
        visible = bool(value) and not editing
        row.set_visible(visible)
        return int(visible)

    def _sync_edit_button(self) -> None:
        button = self._edit_button
        has_album = self._window._album is not None and self._window._disc is not None
        button.set_sensitive(self._editable and has_album)
        button.set_label(_('Done') if self._editing else _('Edit'))
        if self._editing:
            button.remove_css_class('flat')
            button.add_css_class('suggested-action')
        else:
            button.remove_css_class('suggested-action')
            button.add_css_class('flat')

    def _on_edit_clicked(self, *_args) -> None:
        self.set_editing(not self._editing)

    def set_editing(self, editing: bool) -> None:
        """Swap the value rows for editors (and back). Edits apply as typed."""
        editing = bool(editing) and self._editable
        if editing == self._editing:
            return
        self._editing = editing
        if editing:
            self.expander.set_expanded(True)
        self.sync()
        if editing:
            first = next(iter(self._entries.values()))
            first.grab_focus()

    @property
    def editing(self) -> bool:
        return self._editing

    def set_editable(self, editable: bool) -> None:
        """Lock while ripping (leaves edit mode; Edit is unavailable)."""
        self._editable = editable
        if not editable:
            self._editing = False
        for row in self._entries.values():
            row.set_editable(editable)
            if editable:
                row.remove_css_class('ready2rip-album-locked')
            else:
                row.add_css_class('ready2rip-album-locked')
        self._status_row.set_sensitive(editable)
        self._type_row.set_sensitive(editable)
        self.sync()

    # —— Rows → album ——

    def _album_for_edit(self) -> AlbumMetadata | None:
        window = self._window
        if self._suppress or window._suppress_meta_write or window._disc is None:
            return None
        return window._ensure_album_tracks()

    def _commit(self, album: AlbumMetadata) -> None:
        window = self._window
        mark_album_edited(album)
        window._schedule_cache_save()
        self.sync()

    def _on_entry_changed(self, row: Adw.EntryRow, attr: str) -> None:
        album = self._album_for_edit()
        if album is None:
            return
        setattr(album, attr, row.get_text().strip())
        self._commit(album)

    def _on_combo_changed(self, row: Adw.ComboRow, _pspec, attr: str) -> None:
        album = self._album_for_edit()
        if album is None:
            return
        choices = getattr(row, '_ready2rip_choices', None) or []
        idx = int(row.get_selected())
        value = choices[idx] if 0 <= idx < len(choices) else ''
        setattr(album, attr, '' if value == NOT_SET else value)
        self._commit(album)

    def _on_compilation(self, row: Adw.SwitchRow, *_args) -> None:
        album = self._album_for_edit()
        if album is None:
            return
        # Flipping the switch is the user's call: stop auto-detecting.
        album.compilation = bool(row.get_active())
        album.compilation_manual = True
        self._commit(album)

    # —— Actions ——

    def _copy(self, text: str) -> None:
        if not text:
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(text)
        self._window._toast(_('Copied'))

    def _on_open(self, *_args) -> None:
        url = release_url(self._window._album)
        if url:
            Gtk.UriLauncher.new(url).launch(self._window, None, None, None)
