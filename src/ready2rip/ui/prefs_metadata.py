# SPDX-License-Identifier: GPL-3.0-or-later
"""Metadata preference rows (Lookup, Artwork, Lyrics, Tags)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gtk

from ready2rip.i18n import N_, _
from ready2rip.settings import (
    ARTWORK_SIZES,
    ARTWORK_SIZES_LOSSLESS,
    LYRICS_SAVE_MODES,
    TAG_DETAILS,
    normalize_lyrics_save_mode,
    normalize_tag_detail,
)
from ready2rip.tags.artists import ARTIST_STYLES, normalize_artist_style
from ready2rip.ui.prefs_common import HelpSection, info_button

if TYPE_CHECKING:
    from ready2rip.ui.prefs_controller import PreferencesController


def build_embed_size_expander(
    prefs: PreferencesController,
    *,
    title: str,
    enabled: bool,
    size: int,
    sizes: tuple[tuple[int, str], ...],
    on_toggle,
    on_size,
) -> tuple[Adw.ExpanderRow, Adw.ComboRow]:
    """Feature expander with an embed-size ComboRow."""
    expander = prefs.make_feature_expander(
        title=title,
        enabled=enabled,
        handler=on_toggle,
    )
    size_row = Adw.ComboRow(title=_('Size'))
    size_row.set_model(Gtk.StringList.new([_(label) for _px, label in sizes]))
    prefs._select_art_size_row(size_row, size, values=[px for px, _ in sizes])
    size_row.connect('notify::selected', on_size)
    expander.add_row(size_row)
    return expander, size_row


# Hints live in a header ⓘ popover, never as a group description.
ARTWORK_HELP = N_(
    'Covers are saved at full size as cover.jpg in the album folder. Embedded covers '
    'are scaled so their longest edge matches Size.\n\n'
    'Archive Format is the lossless encode chosen on the Output page; Portable Copy is the '
    'optional MP3, AAC, Opus or Ogg Vorbis companion. WAV and AIFF keep an embedded cover in an ID3 '
    'chunk, which some players ignore.'
)
LYRICS_HELP = N_(
    'Lyrics are saved with the Archive Format only. Sidecar files are .lrc (synced) '
    'or .txt, next to each track.'
)
TAGS_HELP = (
    HelpSection(
        N_('Tag Detail'),
        options=(
            (N_('Standard'), N_('The tags most players use.')),
            (
                N_('Complete'),
                N_('Adds MusicBrainz IDs, detailed credits, and release details.'),
            ),
        ),
    ),
    HelpSection(
        N_('Multiple Artists'),
        N_('Applies to tags and to file and folder names.'),
        options=(
            (N_('Separate Tags'), N_('Each artist is written as its own value.')),
            (N_('Semicolon ;'), N_('One list of artists, such as “A; B; C”.')),
            (N_('feat. in Artist'), N_('One credit, such as “A feat. B & C”.')),
            (N_('feat. in Title'), N_('Guest artists are added to the track title.')),
        ),
    ),
    HelpSection(
        N_('Sort Names'),
        N_(
            'Files artists by surname (“Mayer, John”) without changing how they are shown. '
            'Works at both Tag Detail levels.'
        ),
    ),
    HelpSection(N_('ReplayGain'), N_('Stores loudness values so tracks play at an even volume.')),
    HelpSection(N_('Ripper Tag'), N_('Records the app name and version in each file.')),
)


def build_metadata_rows(prefs: PreferencesController, settings: Any) -> None:
    """Populate Metadata page: Lookup, Artwork, Lyrics, Tags.

    Dependent rows live inside the feature's expander, so they disappear with
    it instead of being dimmed.
    """
    display = prefs.window.get_display()

    # Lookup: MusicBrainz is the source; when it is off nothing else applies.
    prefs._mb_row = prefs.make_feature_expander(
        title=_('MusicBrainz'),
        enabled=settings.use_musicbrainz,
        handler=prefs._on_mb_toggled,
    )
    prefs._auto_lookup_row = prefs.make_switch_row(
        title=_('Look Up Automatically'),
        active=settings.auto_lookup_metadata,
        store_key='auto_lookup_metadata',
    )
    prefs._mb_row.add_row(prefs._auto_lookup_row)
    prefs.add_pref(prefs.window.lookup_group, prefs._mb_row)

    # Artwork
    prefs.window.artwork_group.set_header_suffix(
        info_button(display, _(ARTWORK_HELP), _('About Artwork'))
    )
    prefs._fetch_art_row = prefs.make_feature_expander(
        title=_('Download Artwork'),
        enabled=settings.fetch_artwork,
        handler=prefs._on_fetch_art_toggled,
    )
    prefs._art_caa_row = prefs.make_switch_row(
        title=_('Cover Art Archive'),
        active=settings.artwork_source_caa,
        handler=prefs._on_art_caa_toggled,
    )
    prefs._art_itunes_row = prefs.make_switch_row(
        title=_('iTunes'),
        active=settings.artwork_source_itunes,
        handler=prefs._on_art_itunes_toggled,
    )
    prefs._fetch_art_row.add_row(prefs._art_caa_row)
    prefs._fetch_art_row.add_row(prefs._art_itunes_row)
    prefs.add_pref(prefs.window.artwork_group, prefs._fetch_art_row)

    prefs._art_size_values_lossy = [px for px, _label in ARTWORK_SIZES]
    prefs._art_size_values_lossless = [px for px, _label in ARTWORK_SIZES_LOSSLESS]
    prefs._embed_lossless_row, prefs._art_size_lossless_row = build_embed_size_expander(
        prefs,
        title=_('Embed in Archive Format'),
        enabled=settings.embed_artwork_lossless,
        size=settings.artwork_max_size_lossless,
        sizes=ARTWORK_SIZES_LOSSLESS,
        on_toggle=prefs._on_embed_lossless_toggled,
        on_size=prefs._on_art_size_lossless_changed,
    )
    prefs._embed_lossy_row, prefs._art_size_lossy_row = build_embed_size_expander(
        prefs,
        title=_('Embed in Portable Copy'),
        enabled=settings.embed_artwork,
        size=settings.artwork_max_size,
        sizes=ARTWORK_SIZES,
        on_toggle=prefs._on_embed_lossy_toggled,
        on_size=prefs._on_art_size_lossy_changed,
    )
    prefs.add_pref(prefs.window.artwork_group, prefs._embed_lossless_row)
    prefs.add_pref(prefs.window.artwork_group, prefs._embed_lossy_row)

    # Lyrics: fetching and saving are one feature; the save choice is its sub-row.
    prefs.window.lyrics_group.set_header_suffix(
        info_button(display, _(LYRICS_HELP), _('About Lyrics'))
    )
    prefs._lyrics_save_modes = [mid for mid, _label in LYRICS_SAVE_MODES]
    prefs._fetch_lyrics_row = prefs.make_feature_expander(
        title=_('Fetch Lyrics'),
        enabled=settings.fetch_lyrics,
        handler=prefs._on_fetch_lyrics_toggled,
    )
    prefs._lyrics_mode_row = Adw.ComboRow(title=_('Save In'))
    prefs._lyrics_mode_row.set_model(
        Gtk.StringList.new([_(label) for _mid, label in LYRICS_SAVE_MODES])
    )
    prefs.select_combo(
        prefs._lyrics_mode_row,
        prefs._lyrics_save_modes,
        normalize_lyrics_save_mode(settings.lyrics_save_mode),
    )
    prefs._lyrics_mode_row.connect('notify::selected', prefs._on_lyrics_mode_changed)
    prefs._fetch_lyrics_row.add_row(prefs._lyrics_mode_row)
    prefs.add_pref(prefs.window.lyrics_group, prefs._fetch_lyrics_row)

    # Tags: Tag Detail, Multiple Artists, Sort Names, ReplayGain, Ripper Tag.
    prefs.window.tags_group.set_header_suffix(info_button(display, TAGS_HELP, _('About Tags')))
    prefs._tag_details = [mid for mid, _label in TAG_DETAILS]
    prefs._tag_detail_row = Adw.ComboRow(title=_('Tag Detail'))
    prefs._tag_detail_row.set_model(Gtk.StringList.new([_(label) for _mid, label in TAG_DETAILS]))
    prefs.select_combo(
        prefs._tag_detail_row,
        prefs._tag_details,
        normalize_tag_detail(settings.tag_detail),
    )
    prefs._tag_detail_row.connect('notify::selected', prefs._on_tag_detail_changed)
    prefs._artist_styles = [sid for sid, _label in ARTIST_STYLES]
    prefs._artist_style_row = Adw.ComboRow(title=_('Multiple Artists'))
    prefs._artist_style_row.set_model(
        Gtk.StringList.new([_(label) for _sid, label in ARTIST_STYLES])
    )
    prefs.select_combo(
        prefs._artist_style_row,
        prefs._artist_styles,
        normalize_artist_style(settings.artist_style),
    )
    prefs._artist_style_row.connect('notify::selected', prefs._on_artist_style_changed)
    prefs._write_sort_names_row = prefs.make_switch_row(
        title=_('Sort Names'),
        active=settings.write_sort_names,
        store_key='write_sort_names',
    )
    prefs._rg_row = prefs.make_switch_row(
        title=_('ReplayGain'),
        active=settings.apply_replaygain,
        store_key='apply_replaygain',
    )
    prefs._ripper_tag_row = prefs.make_switch_row(
        title=_('Ripper Tag'),
        active=settings.add_ripper_tag,
        store_key='add_ripper_tag',
    )
    prefs.add_pref(prefs.window.tags_group, prefs._tag_detail_row)
    prefs.add_pref(prefs.window.tags_group, prefs._artist_style_row)
    prefs.add_pref(prefs.window.tags_group, prefs._write_sort_names_row)
    prefs.add_pref(prefs.window.tags_group, prefs._rg_row)
    prefs.add_pref(prefs.window.tags_group, prefs._ripper_tag_row)
