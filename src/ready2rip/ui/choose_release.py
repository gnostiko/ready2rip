# SPDX-License-Identifier: GPL-3.0-or-later
"""Choose Release pop-up: pick among several matches for the inserted disc.

This is the pop-up v0.5.7 showed when a disc lookup returned more than one
release (Cancel / Use selected, one radio row per match, best match first).
Rows now describe MusicBrainz results with the Find Release row text
(artist · year · country · label · catalog number · format · tracks) and the
same match badge. Searching for something else is the header search button.
"""

from __future__ import annotations

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, GLib, Gtk

from ready2rip.i18n import C_, _, ngettext
from ready2rip.metadata.release_search import ReleaseCandidate, match_badge, match_tooltip
from ready2rip.ui.release_thumbs import CoverThumbLoader, make_thumb_slot


class ChooseReleaseDialog(Adw.Dialog):
    """Let the user choose one release among the disc's matches."""

    def __init__(
        self,
        candidates: list[ReleaseCandidate],
        *,
        disc_track_count: int = 0,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self.set_title(_('Choose Release'))
        self.set_content_width(560)
        self._candidates = list(candidates)
        self._disc_track_count = max(0, int(disc_track_count or 0))
        self._chosen: ReleaseCandidate | None = None
        self._rows: list[tuple[Gtk.CheckButton, ReleaseCandidate]] = []
        self._thumbs = CoverThumbLoader()
        self.connect('closed', lambda *_: self._thumbs.close())

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(False)
        cancel = Gtk.Button(label=C_('button', 'Cancel'))
        cancel.connect('clicked', lambda *_: self.close())
        header.pack_start(cancel)

        self._apply_btn = Gtk.Button(label=_('Use Selected'))
        self._apply_btn.add_css_class('suggested-action')
        self._apply_btn.connect('clicked', self._on_apply)
        header.pack_end(self._apply_btn)
        toolbar.add_top_bar(header)
        self.set_default_widget(self._apply_btn)

        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        # Size to the match list; cap so a long result set scrolls instead of
        # forcing a tall empty dialog for two or three releases.
        scroll.set_propagate_natural_height(True)
        scroll.set_max_content_height(520)
        clamp = Adw.Clamp(maximum_size=520, tightening_threshold=400)
        if self._disc_track_count > 0:
            # Translators: {n} is the inserted disc track count.
            description = ngettext(
                'Choose the release that matches this disc ({n} track)',
                'Choose the release that matches this disc ({n} tracks)',
                self._disc_track_count,
            ).format(n=self._disc_track_count)
        else:
            description = _('Choose the release that matches this disc')
        group = Adw.PreferencesGroup(
            title=_('Matches'),
            description=description,
            margin_top=12,
            margin_bottom=12,
            margin_start=12,
            margin_end=12,
        )

        group_root: Gtk.CheckButton | None = None
        for i, cand in enumerate(self._candidates):
            # ActionRow title/subtitle are Pango markup (& in labels breaks otherwise).
            title = GLib.markup_escape_text(cand.title or _('Unknown Album'))
            if cand.disambiguation:
                alpha = '<span alpha="60%">'
                title += f' {alpha}({GLib.markup_escape_text(cand.disambiguation)})</span>'
            row = Adw.ActionRow(
                title=title,
                subtitle=GLib.markup_escape_text(cand.subtitle()),
                activatable=True,
            )
            row.set_subtitle_lines(0)
            check = Gtk.CheckButton()
            if i == 0:
                check.set_active(True)
                group_root = check
            elif group_root is not None:
                check.set_group(group_root)
            row.add_prefix(check)
            slot, frame = make_thumb_slot()
            row.add_prefix(slot)
            if cand.release_id:
                self._thumbs.queue(cand.release_id, frame)
            row.set_activatable_widget(check)

            text, style = match_badge(cand, self._disc_track_count)
            if text:
                badge = Gtk.Label(label=text, valign=Gtk.Align.CENTER)
                badge.add_css_class('caption-heading')
                badge.add_css_class(
                    {'success': 'success', 'warning': 'warning'}.get(style, 'dimmed')
                )
                tip = match_tooltip(cand, self._disc_track_count)
                if tip:
                    badge.set_tooltip_text(tip)
                row.add_suffix(badge)

            group.add(row)
            self._rows.append((check, cand))

        clamp.set_child(group)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        self.set_child(toolbar)

    @property
    def chosen(self) -> ReleaseCandidate | None:
        """Release selected when the dialog closes, or ``None`` if cancelled."""
        return self._chosen

    def _on_apply(self, *_args) -> None:
        for check, cand in self._rows:
            if check.get_active():
                self._chosen = cand
                break
        self.close()
