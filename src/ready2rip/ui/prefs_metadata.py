# SPDX-License-Identifier: GPL-3.0-or-later
"""Metadata preference rows (Lookup, Artwork, Lyrics, Tags)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gtk

from ready2rip.settings import (
    ARTWORK_SIZES,
    ARTWORK_SIZES_LOSSLESS,
    LYRICS_SAVE_MODES,
    TAG_DETAILS,
    normalize_lyrics_save_mode,
    normalize_tag_detail,
)
from ready2rip.tags.artists import ARTIST_STYLES, normalize_artist_style
from ready2rip.ui.prefs_common import info_button

if TYPE_CHECKING:
    from ready2rip.window import Ready2RipWindow


def build_embed_size_expander(
    window: Ready2RipWindow,
    *,
    title: str,
    enabled: bool,
    size: int,
    sizes: tuple[tuple[int, str], ...],
    on_toggle,
    on_size,
) -> tuple[Adw.ExpanderRow, Adw.ComboRow]:
    """Feature expander with an embed-size ComboRow."""
    expander = window._make_feature_expander(
        title=title,
        enabled=enabled,
        handler=on_toggle,
    )
    size_row = Adw.ComboRow(title='Size')
    size_row.set_model(Gtk.StringList.new([label for _px, label in sizes]))
    window._select_art_size_row(size_row, size, values=[px for px, _ in sizes])
    size_row.connect('notify::selected', on_size)
    expander.add_row(size_row)
    return expander, size_row


# Hints live in a header ⓘ popover, never as a group description.
ARTWORK_HELP = (
    'Covers are saved at full size as cover.jpg in the album folder. Embedded covers '
    'are scaled so their longest edge matches Size.\n\n'
    'Main Format is the Format chosen on the Output page; Additional Format is the '
    'optional MP3, AAC, Opus or Ogg Vorbis copy. WAV and AIFF keep an embedded cover in an ID3 '
    'chunk, which some players ignore.'
)
LYRICS_HELP = (
    'Lyrics are saved with the Main Format only. Sidecar files are .lrc (synced) '
    'or .txt, next to each track.'
)
TAGS_HELP = (
    '<b>Tag Detail</b>\n'
    'Standard covers what most players use. Complete adds MusicBrainz IDs, '
    'detailed credits and release details for library tools like Roon, Plex '
    'and Picard.\n\n'
    '<b>Multiple Artists</b>\n'
    'Sets how several artists are written in tags and in file and folder names.\n\n'
    '<b>Sort Names</b>\n'
    'Files artists by surname (“Mayer, John”) without changing how they are shown. '
    'Works at both Tag Detail levels.\n\n'
    '<b>ReplayGain</b> and <b>Ripper Tag</b> have their own switches. Lyrics are '
    'controlled under Lyrics.'
)


def build_metadata_rows(window: Ready2RipWindow, settings: Any) -> None:
    """Populate Metadata page: Lookup, Artwork, Lyrics, Tags.

    Dependent rows live inside the feature's expander, so they disappear with
    it instead of being dimmed.
    """
    display = window.get_display()

    # Lookup: MusicBrainz is the source; when it is off nothing else applies.
    window._mb_row = window._make_feature_expander(
        title='MusicBrainz',
        enabled=settings.use_musicbrainz,
        handler=window._on_mb_toggled,
    )
    window._auto_lookup_row = window._make_switch_row(
        title='Look Up Automatically',
        active=settings.auto_lookup_metadata,
        handler=window._on_auto_lookup_toggled,
    )
    window._mb_row.add_row(window._auto_lookup_row)
    window._add_pref(window.lookup_group, window._mb_row)

    # Artwork
    window.artwork_group.set_header_suffix(info_button(display, ARTWORK_HELP, 'About Artwork'))
    window._fetch_art_row = window._make_feature_expander(
        title='Download Artwork',
        enabled=settings.fetch_artwork,
        handler=window._on_fetch_art_toggled,
    )
    window._art_caa_row = window._make_switch_row(
        title='Cover Art Archive',
        active=settings.artwork_source_caa,
        handler=window._on_art_caa_toggled,
    )
    window._art_itunes_row = window._make_switch_row(
        title='iTunes',
        active=settings.artwork_source_itunes,
        handler=window._on_art_itunes_toggled,
    )
    window._fetch_art_row.add_row(window._art_caa_row)
    window._fetch_art_row.add_row(window._art_itunes_row)
    window._add_pref(window.artwork_group, window._fetch_art_row)

    window._art_size_values_lossy = [px for px, _label in ARTWORK_SIZES]
    window._art_size_values_lossless = [px for px, _label in ARTWORK_SIZES_LOSSLESS]
    window._embed_lossless_row, window._art_size_lossless_row = build_embed_size_expander(
        window,
        title='Embed in Main Format',
        enabled=settings.embed_artwork_lossless,
        size=settings.artwork_max_size_lossless,
        sizes=ARTWORK_SIZES_LOSSLESS,
        on_toggle=window._on_embed_lossless_toggled,
        on_size=window._on_art_size_lossless_changed,
    )
    window._embed_lossy_row, window._art_size_lossy_row = build_embed_size_expander(
        window,
        title='Embed in Additional Format',
        enabled=settings.embed_artwork,
        size=settings.artwork_max_size,
        sizes=ARTWORK_SIZES,
        on_toggle=window._on_embed_lossy_toggled,
        on_size=window._on_art_size_lossy_changed,
    )
    window._add_pref(window.artwork_group, window._embed_lossless_row)
    window._add_pref(window.artwork_group, window._embed_lossy_row)

    # Lyrics: fetching and saving are one feature; the save choice is its sub-row.
    window.lyrics_group.set_header_suffix(info_button(display, LYRICS_HELP, 'About Lyrics'))
    window._lyrics_save_modes = [mid for mid, _label in LYRICS_SAVE_MODES]
    window._fetch_lyrics_row = window._make_feature_expander(
        title='Fetch Lyrics',
        enabled=settings.fetch_lyrics,
        handler=window._on_fetch_lyrics_toggled,
    )
    window._lyrics_mode_row = Adw.ComboRow(title='Save In')
    window._lyrics_mode_row.set_model(
        Gtk.StringList.new([label for _mid, label in LYRICS_SAVE_MODES])
    )
    window._select_combo(
        window._lyrics_mode_row,
        window._lyrics_save_modes,
        normalize_lyrics_save_mode(settings.lyrics_save_mode),
    )
    window._lyrics_mode_row.connect('notify::selected', window._on_lyrics_mode_changed)
    window._fetch_lyrics_row.add_row(window._lyrics_mode_row)
    window._add_pref(window.lyrics_group, window._fetch_lyrics_row)

    # Tags: Tag Detail, Multiple Artists, Sort Names, ReplayGain, Ripper Tag.
    window.tags_group.set_header_suffix(info_button(display, TAGS_HELP, 'About Tags', markup=True))
    window._tag_details = [mid for mid, _label in TAG_DETAILS]
    window._tag_detail_row = Adw.ComboRow(title='Tag Detail')
    window._tag_detail_row.set_model(Gtk.StringList.new([label for _mid, label in TAG_DETAILS]))
    window._select_combo(
        window._tag_detail_row,
        window._tag_details,
        normalize_tag_detail(settings.tag_detail),
    )
    window._tag_detail_row.connect('notify::selected', window._on_tag_detail_changed)
    window._artist_styles = [sid for sid, _label in ARTIST_STYLES]
    window._artist_style_row = Adw.ComboRow(title='Multiple Artists')
    window._artist_style_row.set_model(
        Gtk.StringList.new([label for _sid, label in ARTIST_STYLES])
    )
    window._select_combo(
        window._artist_style_row,
        window._artist_styles,
        normalize_artist_style(settings.artist_style),
    )
    window._artist_style_row.connect('notify::selected', window._on_artist_style_changed)
    window._write_sort_names_row = window._make_switch_row(
        title='Sort Names',
        active=settings.write_sort_names,
        handler=window._on_write_sort_names_toggled,
    )
    window._rg_row = window._make_switch_row(
        title='ReplayGain',
        active=settings.apply_replaygain,
        handler=window._on_rg_toggled,
    )
    window._ripper_tag_row = window._make_switch_row(
        title='Ripper Tag',
        active=settings.add_ripper_tag,
        handler=window._on_ripper_tag_toggled,
    )
    window._add_pref(window.tags_group, window._tag_detail_row)
    window._add_pref(window.tags_group, window._artist_style_row)
    window._add_pref(window.tags_group, window._write_sort_names_row)
    window._add_pref(window.tags_group, window._rg_row)
    window._add_pref(window.tags_group, window._ripper_tag_row)
