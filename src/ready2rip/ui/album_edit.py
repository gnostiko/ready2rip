# SPDX-License-Identifier: GPL-3.0-or-later
"""Album and track metadata edit rows for the main window."""

from __future__ import annotations

from typing import TYPE_CHECKING

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, Gtk, Pango

from ready2rip.disc.probe import DiscInfo
from ready2rip.i18n import _
from ready2rip.icons import apply_icon
from ready2rip.paths import track_meta_for
from ready2rip.tags.artists import normalize_artists
from ready2rip.ui.adaptive import (
    ARTIST_SPAN,
    TITLE_SPAN,
    TRACK_COLUMN_SPACING,
)

if TYPE_CHECKING:
    from ready2rip.window import Ready2RipWindow


def _hide_album_edit_icon(row: Adw.EntryRow) -> None:
    """Drop the static edit pencil; the row stays a stock editable EntryRow."""

    def walk(widget: Gtk.Widget) -> None:
        if isinstance(widget, Gtk.Image) and 'edit-icon' in widget.get_css_classes():
            widget.set_visible(False)
        child = widget.get_first_child()
        while child is not None:
            walk(child)
            child = child.get_next_sibling()

    walk(row)


def constrain_column_row(row: Gtk.Widget) -> None:
    """Keep long Album and tag values inside the sidebar column.

    Titles and subtitles wrap or ellipsize, and the editable text expands to
    the row instead of asking for its full natural width.
    """
    row.set_hexpand(True)

    def walk(widget: Gtk.Widget) -> None:
        if isinstance(widget, Gtk.Label):
            widget.set_wrap(True)
            widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            widget.set_ellipsize(Pango.EllipsizeMode.END)
        if isinstance(widget, Gtk.Text):
            widget.set_hexpand(True)
        child = widget.get_first_child()
        while child is not None:
            walk(child)
            child = child.get_next_sibling()

    walk(row)


def _prepare_album_row(row: Adw.EntryRow) -> Adw.EntryRow:
    row.add_css_class('ready2rip-album-entry')
    constrain_column_row(row)
    row.connect('map', lambda *_args: _hide_album_edit_icon(row))
    row.connect('map', lambda *_args: constrain_column_row(row))
    _hide_album_edit_icon(row)
    return row


def build_album_edit_rows(window: Ready2RipWindow) -> None:
    """Build Album EntryRows beside the cover.

    Style moved to Release Details (below the Tracks list).
    """
    for row in window._album_field_rows:
        window.album_edit_group.remove(row)
    window._album_field_rows.clear()

    title_row = _prepare_album_row(Adw.EntryRow(title=_('Title')))
    title_row.connect('changed', window._on_album_field_changed)
    window.album_edit_group.add(title_row)
    window._album_field_rows.append(title_row)
    window._album_title_row = title_row

    artist_row = _prepare_album_row(Adw.EntryRow(title=_('Album Artist')))
    artist_row.connect('changed', window._on_album_field_changed)
    window.album_edit_group.add(artist_row)
    window._album_field_rows.append(artist_row)
    window._album_artist_row = artist_row

    date_row = _prepare_album_row(Adw.EntryRow(title=_('Date')))
    date_row.connect('changed', window._on_album_field_changed)
    window.album_edit_group.add(date_row)
    window._album_field_rows.append(date_row)
    window._album_date_row = date_row

    genre_row = _prepare_album_row(Adw.EntryRow(title=_('Genre')))
    genre_row.connect('changed', window._on_album_field_changed)
    window.album_edit_group.add(genre_row)
    window._album_field_rows.append(genre_row)
    window._album_genre_row = genre_row

    disc_row = _prepare_album_row(Adw.EntryRow(title=_('Disc')))
    disc_row.set_text('1/1')
    disc_row.connect('changed', window._on_album_field_changed)
    window.album_edit_group.add(disc_row)
    window._album_field_rows.append(disc_row)
    window._album_disc_row = disc_row
    window._set_album_fields_editable(not window._ripping)
    window._defer_clear_window_focus()
    window._cover_display_size = None
    window._on_art_album_geometry()


def _attach_edit_escape(window: Ready2RipWindow, group: Adw.PreferencesGroup) -> None:
    """Esc inside the track list leaves edit mode (once per group)."""
    if getattr(window, '_track_escape_attached', False):
        return
    window._track_escape_attached = True
    controller = Gtk.EventControllerKey()
    controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

    def on_key(_ctl, keyval, _keycode, state) -> bool:
        if keyval != Gdk.KEY_Escape or not window._tracks_editing:
            return False
        if state & Gtk.accelerator_get_default_mod_mask():
            return False
        window._on_tracks_edit_toggled()
        return True

    controller.connect('key-pressed', on_key)
    group.add_controller(controller)


def rebuild_track_list(window: Ready2RipWindow, info: DiscInfo | None) -> None:
    group = window.track_edit_group
    for row in window._track_rows:
        group.remove(row)
    window._track_rows.clear()
    window._track_checks.clear()
    window._track_title_entries.clear()
    window._track_artist_entries.clear()
    window._track_composer_entries.clear()
    window._track_title_labels.clear()
    window._track_artist_labels.clear()
    window._track_composer_labels.clear()
    window._track_status_labels.clear()
    window._track_lyrics_buttons = {}
    window._track_lyrics_extras_buttons = {}
    window._track_data_rows = {}
    window._track_extras_header = None
    window._track_title_fields = {}
    window._track_artist_fields = {}
    window._track_composer_fields = {}
    window._track_credit_entries = {}
    window._track_credit_labels = {}
    window._track_credit_expanders = {}
    window._track_credit_revealers = {}
    window._track_edit_button = None
    window._track_select_all = None
    if window._track_header_suffix is not None:
        group.set_header_suffix(None)
        window._track_header_suffix = None
    window._tracks_editing = False
    window._track_lead_size = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
    window._track_extras_size = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
    window._track_status_size = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
    window._track_dur_size = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
    window._track_lyrics_size = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
    window._track_lyrics_header = None
    window._track_field_grids = []
    window._track_header_fields = None
    window._track_status_header = None

    if info is None:
        window._show_track_credits = False
        group.set_title(_('Tracks'))
        return

    btn_edit = Gtk.Button(label=_('Edit'))
    btn_edit.add_css_class('flat')
    btn_edit.connect('clicked', window._on_tracks_edit_toggled)
    group.set_header_suffix(btn_edit)
    window._track_header_suffix = btn_edit
    window._track_edit_button = btn_edit
    _attach_edit_escape(window, group)

    album = window._ensure_album_tracks()
    album_artist = normalize_artists(album.artist or '')
    from ready2rip.settings import normalize_tag_detail

    show_credits = normalize_tag_detail(window.store.get().tag_detail) == 'complete'
    window._show_track_credits = show_credits

    col_header = make_track_column_header(window, show_extras=True)
    group.add(col_header)
    window._track_rows.append(col_header)

    window._suppress_meta_write = True
    try:
        for track in info.tracks:
            meta = track_meta_for(album, track.number)
            title = meta.title if meta else ''
            artist = normalize_artists((meta.artist if meta else '') or '')
            composer = normalize_artists((meta.composer if meta else '') or '')
            if not artist and album_artist and window._meta_cache.has_useful_metadata(album):
                artist = album_artist

            row = make_track_edit_row(
                window,
                track.number,
                title=title,
                artist=artist,
                composer=composer,
                duration_label=track.duration_label,
                meta=meta,
                album=album,
                show_credits=bool(show_credits),
            )
            group.add(row)
            window._track_rows.append(row)
    finally:
        window._suppress_meta_write = False

    window._sync_tracks_header()
    window._sync_unchecked_track_dimming()
    window._apply_tracks_edit_mode()
    window._sync_copy_image_ui()


def align_track_row_baseline(*widgets: Gtk.Widget) -> None:
    for widget in widgets:
        widget.set_valign(Gtk.Align.BASELINE)


def make_title_artist_grid(title: Gtk.Widget, artist: Gtk.Widget) -> Gtk.Grid:
    """Title + Artist cells sharing the row's flexible width 3 : 2.

    A homogeneous grid of TITLE_SPAN + ARTIST_SPAN unit columns gives every
    row (and the header) the same split, so the columns stay aligned and
    evenly balanced at any width; long text ellipsizes inside its cell.
    """
    grid = Gtk.Grid()
    grid.set_column_homogeneous(True)
    grid.set_column_spacing(TRACK_COLUMN_SPACING)
    grid.set_row_spacing(0)
    grid.set_hexpand(True)
    grid.set_halign(Gtk.Align.FILL)
    grid.set_baseline_row(0)
    for child in (title, artist):
        child.set_hexpand(True)
        child.set_halign(Gtk.Align.FILL)
        child.set_valign(Gtk.Align.BASELINE)
    grid.attach(title, 0, 0, TITLE_SPAN, 1)
    grid.attach(artist, TITLE_SPAN, 0, ARTIST_SPAN, 1)
    return grid


def _place_artist(grid: Gtk.Grid, title: Gtk.Widget, artist: Gtk.Widget, *, below: bool) -> None:
    """Artist beside Title (3 : 2) or full width under it (compact width)."""
    if getattr(artist, '_r2r_below', False) == below:
        return
    grid.remove(title)
    grid.remove(artist)
    span = TITLE_SPAN + ARTIST_SPAN
    if below:
        grid.attach(title, 0, 0, span, 1)
        grid.attach(artist, 0, 1, span, 1)
        artist.add_css_class('ready2rip-track-artist-below')
    else:
        grid.attach(title, 0, 0, TITLE_SPAN, 1)
        grid.attach(artist, TITLE_SPAN, 0, ARTIST_SPAN, 1)
        artist.remove_css_class('ready2rip-track-artist-below')
    grid.set_row_spacing(6 if below else 0)
    artist._r2r_below = below
    _sync_artist_below_dimming(artist, below=below)


def _sync_artist_below_dimming(artist: Gtk.Widget, *, below: bool) -> None:
    """Under-title artist uses stock ``.dimmed``; restore empty-state dimming beside Title."""
    label = artist.get_first_child()
    if not isinstance(label, Gtk.Label):
        return
    if below:
        label.add_css_class('dimmed')
        return
    entry = label.get_next_sibling()
    empty = isinstance(entry, Gtk.Entry) and not (entry.get_text() or '').strip()
    if empty or label.get_label() in ('', '—'):
        label.add_css_class('dimmed')
    else:
        label.remove_css_class('dimmed')


def apply_track_column_layout(window: Ready2RipWindow) -> None:
    """Adapt track columns to the window width.

    The Artist column is always shown. At compact width it moves under the
    Title as secondary text (so nothing is truncated to a sliver) and its
    header caption hides. Verify stays hidden until a rip starts or a result
    icon is showing.
    At the minimum width (tight) the extras chevron and the lyrics button
    leave the rows too: a tap on a row opens its extras, which then hold the
    Lyrics button. Title and Artist are the flexible columns throughout; Time
    and Verify never shrink or clip.
    """
    grids = getattr(window, '_track_field_grids', None) or []
    if not grids:
        return
    compact = bool(getattr(window, '_track_compact', False))
    tight = bool(getattr(window, '_track_tight', False))
    for grid, title, artist in grids:
        artist.set_visible(True)
        _place_artist(grid, title, artist, below=compact)
    header = getattr(window, '_track_header_fields', None)
    if header is not None:
        _grid, _title_h, artist_h = header
        artist_h.set_visible(not compact)
    any_status = any(img.get_visible() for img in window._track_status_labels.values())
    # Hide the empty Verify column until a rip starts or a result is showing.
    show_status = bool(getattr(window, '_ripping', False)) or any_status
    for img in window._track_status_labels.values():
        slot = img.get_parent()
        if slot is not None:
            slot.set_visible(show_status)
    status_h = getattr(window, '_track_status_header', None)
    if status_h is not None:
        status_h.set_visible(show_status)
    for toggle in window._track_credit_expanders.values():
        slot = toggle.get_parent()
        if slot is not None:
            slot.set_visible(not tight)
    extras_h = getattr(window, '_track_extras_header', None)
    if extras_h is not None:
        extras_h.set_visible(not tight)
    for row in window._track_data_rows.values():
        row.set_activatable(tight)
    # Lyrics slots and the extras Lyrics buttons follow the same flag.
    window._refresh_lyrics_indicators()


def track_caption(
    text: str,
    *extra_classes: str,
    xalign: float = 0.0,
) -> Gtk.Label:
    label = Gtk.Label(label=text)
    label.add_css_class('caption')
    label.add_css_class('dimmed')
    for name in extra_classes:
        label.add_css_class(name)
    label.set_xalign(xalign)
    label.set_valign(Gtk.Align.BASELINE)
    return label


def set_accessible_label(widget: Gtk.Widget, text: str) -> None:
    """Set the screen-reader label for *widget*."""
    widget.update_property([Gtk.AccessibleProperty.LABEL], [text])
    widget.ready2rip_accessible_label = text


def track_include_label(number: int, title: str = '') -> str:
    """Accessible name for a track include checkbox."""
    # Translators: {n} is the two-digit track number.
    label = _('Include track {n}').format(n=f'{number:02d}')
    shown = (title or '').strip()
    placeholder = _('Track {n}').format(n=f'{number:02d}')
    if shown and shown not in {'—', placeholder}:
        return _('{label}: {title}').format(label=label, title=shown)
    return label


def track_field_label(number: int, field: str) -> str:
    """Accessible name for a track edit entry, including the track number."""
    return _('Track {n} {field}').format(n=f'{number:02d}', field=field)


def make_track_field(
    window: Ready2RipWindow,
    *,
    number: int,
    value: str,
    empty_display: str,
    placeholder: str,
    css_class: str | None = None,
    field_name: str = '',
) -> tuple[Gtk.Box, Gtk.Label, Gtk.Entry]:
    field = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    field.set_hexpand(True)
    field.set_halign(Gtk.Align.FILL)
    field.set_valign(Gtk.Align.BASELINE)
    field.set_baseline_position(Gtk.BaselinePosition.CENTER)
    if css_class:
        field.add_css_class(css_class)

    display = value or empty_display
    label = Gtk.Label(label=display)
    label.add_css_class('ready2rip-track-text')
    label.set_hexpand(True)
    label.set_halign(Gtk.Align.START)
    label.set_xalign(0.0)
    label.set_ellipsize(Pango.EllipsizeMode.END)
    label.set_valign(Gtk.Align.BASELINE)
    if not value:
        label.add_css_class('dimmed')

    entry = Gtk.Entry()
    entry.set_text(value)
    entry.set_placeholder_text(placeholder)
    if field_name:
        set_accessible_label(entry, track_field_label(number, field_name))
    entry.set_hexpand(True)
    entry.set_valign(Gtk.Align.BASELINE)
    entry.add_css_class('ready2rip-track-entry')
    entry.set_width_chars(0)
    entry.set_visible(False)
    entry.connect(
        'changed',
        lambda *_a, n=number: window._on_track_field_changed(n),
    )
    # Enter moves to the same field on the next track (the last one finishes).
    entry.connect('activate', lambda e, n=number: window._on_track_entry_enter(n, e))

    field.append(label)
    field.append(entry)
    return field, label, entry


def make_track_column_header(
    window: Ready2RipWindow,
    *,
    show_extras: bool = True,
) -> Gtk.ListBoxRow:
    row = Gtk.ListBoxRow()
    row.set_activatable(False)
    row.set_selectable(False)
    row.add_css_class('ready2rip-track-header')

    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=TRACK_COLUMN_SPACING)
    box.add_css_class('ready2rip-track-row')
    box.set_hexpand(True)
    box.set_baseline_position(Gtk.BaselinePosition.CENTER)

    lead = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    lead.add_css_class('ready2rip-track-lead')
    lead.set_baseline_position(Gtk.BaselinePosition.CENTER)
    select_all = Gtk.CheckButton(active=True)
    select_all.set_tooltip_text(_('Select all tracks'))
    set_accessible_label(select_all, _('Select all tracks'))
    select_all.connect('toggled', window._on_select_all_toggled)
    window._track_select_all = select_all
    num_ph = track_caption('#', 'ready2rip-track-num', 'numeric', xalign=0.5)
    align_track_row_baseline(select_all, num_ph, lead)
    lead.append(select_all)
    lead.append(num_ph)
    window._track_lead_size.add_widget(lead)
    box.append(lead)

    title_h = track_caption(_('Title'), 'heading')
    title_h.set_halign(Gtk.Align.START)
    title_h.set_xalign(0.0)
    artist_h = track_caption(_('Artist'), 'heading')
    artist_h.set_halign(Gtk.Align.START)
    artist_h.set_xalign(0.0)
    for caption in (title_h, artist_h):
        caption.set_ellipsize(Pango.EllipsizeMode.END)
    fields = make_title_artist_grid(title_h, artist_h)
    window._track_header_fields = (fields, title_h, artist_h)
    align_track_row_baseline(title_h, artist_h, fields)
    box.append(fields)

    # Trailing: ▸ · Lyrics · Time · Verify
    meta = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=TRACK_COLUMN_SPACING)
    meta.add_css_class('ready2rip-track-meta')
    meta.set_hexpand(False)
    meta.set_halign(Gtk.Align.END)
    meta.set_valign(Gtk.Align.BASELINE)
    meta.set_baseline_position(Gtk.BaselinePosition.CENTER)

    if show_extras:
        extras_slot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        extras_slot.add_css_class('ready2rip-track-extras-slot')
        extras_slot.set_halign(Gtk.Align.CENTER)
        extras_slot.set_valign(Gtk.Align.BASELINE)
        window._track_extras_size.add_widget(extras_slot)
        window._track_extras_header = extras_slot
        meta.append(extras_slot)

    # Lyrics has no caption: the icon is self-explanatory and carries a tooltip.
    lyrics_h = make_lyrics_slot(window)
    window._track_lyrics_header = lyrics_h
    meta.append(lyrics_h)

    dur_h = track_caption(_('Time'), 'ready2rip-track-dur', 'numeric', xalign=1.0)
    dur_h.set_halign(Gtk.Align.END)
    window._track_dur_size.add_widget(dur_h)
    meta.append(dur_h)

    status_h = track_caption(_('Verify'), 'ready2rip-track-status', xalign=0.5)
    status_h.set_tooltip_text(_('AccurateRip result after a rip'))
    status_h.set_halign(Gtk.Align.CENTER)
    status_h.set_hexpand(False)
    window._track_status_size.add_widget(status_h)
    window._track_status_header = status_h
    meta.append(status_h)

    align_track_row_baseline(dur_h, status_h, meta)
    box.append(meta)
    row.set_child(box)
    return row


LYRICS_ICON = 'media-view-subtitles-symbolic'


def make_lyrics_slot(
    window: Ready2RipWindow,
    *,
    with_button: bool = False,
    number: int = 0,
):
    """Fixed-width slot for the per-track lyrics button (empty in the header).

    The slot joins one size group so the icon column lines up with its header.
    The button is a flat, circular menu button that opens the lyrics popover.
    """
    slot = Gtk.CenterBox()
    slot.add_css_class('ready2rip-track-lyrics')
    slot.set_halign(Gtk.Align.CENTER)
    slot.set_valign(Gtk.Align.BASELINE)
    slot.set_hexpand(False)
    window._track_lyrics_size.add_widget(slot)
    if not with_button:
        return slot
    icon = Gtk.Image()
    icon.add_css_class('ready2rip-track-lyrics-icon')
    icon.set_pixel_size(16)
    apply_icon(icon, LYRICS_ICON, display=window.get_display())
    button = Gtk.MenuButton()
    button.set_has_frame(False)
    button.add_css_class('flat')
    button.add_css_class('circular')
    button.add_css_class('ready2rip-track-lyrics-button')
    button.set_child(icon)
    button.set_halign(Gtk.Align.CENTER)
    button.set_valign(Gtk.Align.CENTER)
    button.set_visible(False)
    set_accessible_label(button, _('Lyrics for track {n}').format(n=f'{number:02d}'))
    slot.set_center_widget(button)
    return slot, button


def make_track_edit_row(
    window: Ready2RipWindow,
    number: int,
    *,
    title: str,
    artist: str,
    composer: str,
    duration_label: str,
    meta=None,
    album=None,
    show_credits: bool = False,
) -> Gtk.ListBoxRow:
    row = Gtk.ListBoxRow()
    row.set_activatable(False)
    row.set_selectable(False)

    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    outer.set_hexpand(True)

    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=TRACK_COLUMN_SPACING)
    box.add_css_class('ready2rip-track-row')
    box.set_hexpand(True)
    box.set_baseline_position(Gtk.BaselinePosition.CENTER)

    lead = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    lead.add_css_class('ready2rip-track-lead')
    lead.set_baseline_position(Gtk.BaselinePosition.CENTER)
    check = Gtk.CheckButton(active=True)
    include = track_include_label(number, title)
    check.set_tooltip_text(include)
    set_accessible_label(check, include)
    check.connect('toggled', window._on_track_check_toggled)
    num = Gtk.Label(label=f'{number:02d}')
    num.add_css_class('ready2rip-track-text')
    num.add_css_class('ready2rip-track-num')
    num.add_css_class('numeric')
    num.add_css_class('dimmed')
    num.set_xalign(0.5)
    align_track_row_baseline(check, num, lead)
    lead.append(check)
    lead.append(num)
    window._track_lead_size.add_widget(lead)
    box.append(lead)

    title_field, title_label, title_entry = make_track_field(
        window,
        number=number,
        value=title,
        empty_display=_('Track {n}').format(n=f'{number:02d}'),
        placeholder=_('Track {n} title').format(n=f'{number:02d}'),
        css_class='ready2rip-track-title',
        field_name=_('title'),
    )
    artist_field, artist_label, artist_entry = make_track_field(
        window,
        number=number,
        value=artist,
        empty_display='—',
        placeholder=_('Artist One; Artist Two'),
        css_class='ready2rip-track-artist',
        field_name=_('artist'),
    )
    fields = make_title_artist_grid(title_field, artist_field)
    window._track_field_grids.append((fields, title_field, artist_field))
    align_track_row_baseline(title_field, artist_field, fields)
    box.append(fields)

    trailing = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=TRACK_COLUMN_SPACING)
    trailing.add_css_class('ready2rip-track-meta')
    trailing.set_hexpand(False)
    trailing.set_halign(Gtk.Align.END)
    trailing.set_valign(Gtk.Align.BASELINE)
    trailing.set_baseline_position(Gtk.BaselinePosition.CENTER)

    trailing.append(make_extras_toggle(window, number))

    lyrics_slot, lyrics_button = make_lyrics_slot(window, with_button=True, number=number)
    lyrics_button.set_create_popup_func(lambda btn, n=number: window._make_lyrics_popover(btn, n))
    trailing.append(lyrics_slot)
    window._track_lyrics_buttons[number] = lyrics_button

    dur = Gtk.Label(label=duration_label)
    dur.add_css_class('ready2rip-track-text')
    dur.add_css_class('ready2rip-track-dur')
    dur.add_css_class('numeric')
    dur.add_css_class('dimmed')
    dur.set_xalign(1.0)
    dur.set_valign(Gtk.Align.BASELINE)
    window._track_dur_size.add_widget(dur)
    trailing.append(dur)

    status_slot = Gtk.CenterBox()
    status_slot.add_css_class('ready2rip-track-status')
    status_slot.set_halign(Gtk.Align.CENTER)
    status_slot.set_valign(Gtk.Align.BASELINE)
    status_slot.set_hexpand(False)
    status = Gtk.Image()
    status.add_css_class('ready2rip-track-status-icon')
    status.set_pixel_size(16)
    status.set_valign(Gtk.Align.CENTER)
    status.set_halign(Gtk.Align.CENTER)
    status.set_visible(False)
    set_accessible_label(status, _('Verify track {n}').format(n=f'{number:02d}'))
    status_slot.set_center_widget(status)
    window._track_status_size.add_widget(status_slot)
    trailing.append(status_slot)

    align_track_row_baseline(dur, status_slot, trailing)
    box.append(trailing)
    outer.append(box)

    attach_track_extras_panel(
        window,
        outer,
        number,
        meta,
        album,
        composer=composer,
        show_credits=show_credits,
    )

    row.set_child(outer)
    # At the minimum width the chevron is hidden; the row itself toggles extras.
    row.connect('activate', lambda _row, n=number: _toggle_extras(window, n))
    window._track_data_rows[number] = row

    window._track_checks[number] = check
    window._track_title_entries[number] = title_entry
    window._track_artist_entries[number] = artist_entry
    window._track_title_labels[number] = title_label
    window._track_artist_labels[number] = artist_label
    window._track_status_labels[number] = status
    window._track_title_fields[number] = title_field
    window._track_artist_fields[number] = artist_field
    return row


def _toggle_extras(window: Ready2RipWindow, number: int) -> None:
    """Row activation (only live at the minimum width): open or close extras."""
    toggle = window._track_credit_expanders.get(number)
    if toggle is not None and getattr(window, '_track_tight', False):
        toggle.set_active(not toggle.get_active())


def _credit_field_specs(meta, album) -> list[tuple[str, str, str]]:
    album_fill = {
        'producer',
        'engineer',
        'mixer',
        'ensemble',
        'orchestra',
    }
    people = album_fill | {
        'lyricist',
        'conductor',
        'performer',
    }
    titles = {
        'lyricist': _('Lyricist'),
        'conductor': _('Conductor'),
        'work': _('Work'),
        'movement': _('Movement'),
        'producer': _('Producer'),
        'engineer': _('Engineer'),
        'mixer': _('Mixer'),
        'ensemble': _('Ensemble'),
        'orchestra': _('Orchestra'),
        'performer': _('Performer'),
    }
    specs: list[tuple[str, str, str]] = []
    for key, title in titles.items():
        raw = str(getattr(meta, key, '') or '') if meta is not None else ''
        if not raw.strip() and album is not None and key in album_fill:
            raw = str(getattr(album, key, '') or '')
        if key in people:
            value = normalize_artists(raw)
        else:
            value = (raw or '').strip()
        specs.append((key, title, value))
    return specs


def make_extras_toggle(
    window: Ready2RipWindow,
    number: int,
) -> Gtk.Widget:
    slot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    slot.add_css_class('ready2rip-track-extras-slot')
    slot.set_halign(Gtk.Align.CENTER)
    slot.set_valign(Gtk.Align.BASELINE)

    toggle = Gtk.ToggleButton()
    toggle.set_has_frame(False)
    toggle.add_css_class('flat')
    toggle.add_css_class('circular')
    toggle.add_css_class('ready2rip-track-extras-toggle')
    toggle.set_halign(Gtk.Align.CENTER)
    toggle.set_valign(Gtk.Align.CENTER)
    toggle.set_tooltip_text(_('Show extras'))
    set_accessible_label(toggle, _('Show extras for track {n}').format(n=f'{number:02d}'))
    icon = Gtk.Image.new_from_icon_name('pan-down-symbolic')
    icon.add_css_class('ready2rip-track-extras-arrow')
    icon.set_pixel_size(16)
    toggle.set_child(icon)
    slot.append(toggle)

    window._track_extras_size.add_widget(slot)
    window._track_credit_expanders[number] = toggle
    return slot


def attach_track_extras_panel(
    window: Ready2RipWindow,
    outer: Gtk.Box,
    number: int,
    meta,
    album,
    *,
    composer: str = '',
    show_credits: bool = False,
) -> None:
    revealer = Gtk.Revealer()
    revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
    revealer.set_reveal_child(False)
    revealer.add_css_class('ready2rip-track-credits')

    panel = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    panel.add_css_class('ready2rip-track-credits-panel')
    panel.set_hexpand(True)
    panel_lead = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    panel_lead.add_css_class('ready2rip-track-lead')
    window._track_lead_size.add_widget(panel_lead)
    panel.append(panel_lead)

    grid = Gtk.Grid()
    grid.set_column_homogeneous(True)
    grid.set_column_spacing(12)
    grid.set_row_spacing(6)
    grid.set_hexpand(True)
    grid.set_halign(Gtk.Align.FILL)

    panel_specs: list[tuple[str, str, str]] = [
        ('composer', _('Composer'), normalize_artists(composer or '')),
    ]
    if show_credits:
        panel_specs.extend(_credit_field_specs(meta, album))

    entries: dict[str, Gtk.Entry] = {}
    labels: dict[str, Gtk.Label] = {}
    for index, (key, title, value) in enumerate(panel_specs):
        cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        cell.set_hexpand(True)
        caption = Gtk.Label(label=title)
        caption.add_css_class('caption')
        caption.add_css_class('dimmed')
        caption.set_xalign(0.0)
        if key == 'composer':
            placeholder = _('Composer One; Composer Two')
            css_class = 'ready2rip-track-composer'
        elif key == 'performer':
            placeholder = _('Name (instrument); Name (instrument)')
            css_class = None
        else:
            placeholder = title
            css_class = None
        field, label, entry = make_track_field(
            window,
            number=number,
            value=value,
            empty_display='—',
            placeholder=placeholder,
            css_class=css_class,
            field_name=title.casefold(),
        )
        cell.append(caption)
        cell.append(field)
        col = index % 2
        row_i = index // 2
        grid.attach(cell, col, row_i + 1, 1, 1)
        if key == 'composer':
            window._track_composer_entries[number] = entry
            window._track_composer_labels[number] = label
            window._track_composer_fields[number] = field
        else:
            entries[key] = entry
            labels[key] = label

    # Lyrics comes first: reachable from here while the row's own button is
    # hidden (tight), and not buried below the credit fields.
    lyrics_button = Gtk.MenuButton()
    content = Adw.ButtonContent(label=_('Lyrics'))
    apply_icon(content, LYRICS_ICON, display=window.get_display())
    lyrics_button.set_child(content)
    lyrics_button.set_halign(Gtk.Align.START)
    lyrics_button.set_visible(False)
    set_accessible_label(lyrics_button, _('Lyrics for track {n}').format(n=f'{number:02d}'))
    lyrics_button.set_create_popup_func(lambda btn, n=number: window._make_lyrics_popover(btn, n))
    grid.attach(lyrics_button, 0, 0, 2, 1)
    window._track_lyrics_extras_buttons[number] = lyrics_button

    panel.append(grid)
    revealer.set_child(panel)
    outer.append(revealer)

    toggle = window._track_credit_expanders.get(number)

    def _on_toggle(btn: Gtk.ToggleButton) -> None:
        expanded = btn.get_active()
        revealer.set_reveal_child(expanded)
        child = btn.get_child()
        if isinstance(child, Gtk.Image):
            child.set_from_icon_name('pan-up-symbolic' if expanded else 'pan-down-symbolic')
        btn.set_tooltip_text(_('Hide extras') if expanded else _('Show extras'))
        set_accessible_label(
            btn,
            (_('Hide extras for track {n}') if expanded else _('Show extras for track {n}')).format(
                n=f'{number:02d}'
            ),
        )

    if toggle is not None:
        toggle.connect('toggled', _on_toggle)
    window._track_credit_entries[number] = entries
    window._track_credit_labels[number] = labels
    window._track_credit_revealers[number] = revealer
