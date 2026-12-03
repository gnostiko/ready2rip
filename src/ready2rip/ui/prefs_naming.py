# SPDX-License-Identifier: GPL-3.0-or-later
"""Output ▸ Album Folder and Track Filename preference groups.

Each group is: a preset ``Adw.ComboRow``; for Custom…, an ``Adw.EntryRow``
with an Insert menu (human names → ``{tokens}``); and a live Preview row. A
bad template gets error styling and a plain-words message inline, and is not
saved, so the last good template keeps being used. Stored settings are the
same ``album-folder-template`` / ``filename-template`` strings as before.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango

from ready2rip.icons import apply_icon
from ready2rip.naming import (
    FILENAME_TOKENS,
    FOLDER_SEPARATOR,
    FOLDER_TOKENS,
    KIND_FILENAME,
    KIND_FOLDER,
    NamingToken,
    preview_paths,
    validate_template,
)
from ready2rip.paths import (
    DEFAULT_ALBUM_FOLDER_TEMPLATE,
    DEFAULT_FILENAME_TEMPLATE,
    FILENAME_SCHEMES,
    FOLDER_SCHEMES,
    NamingScheme,
    scheme_index,
    scheme_tooltip,
)
from ready2rip.rip.plan import ENCODE_EXTENSIONS
from ready2rip.tags.artists import ARTIST_STYLES, normalize_artist_style
from ready2rip.ui.prefs_common import block_handlers, info_button

if TYPE_CHECKING:
    from ready2rip.window import Ready2RipWindow

FOLDER_HELP = (
    'Choose a preset, or Custom… to build your own.\n\n'
    'Use the + button to insert details such as Album Artist or Disc Folder. '
    'They appear in {curly braces} and are replaced for every release. '
    'Add a New Subfolder to nest folders.\n\n'
    'Disc Folder is empty for single-disc releases and CD1, CD2, … for sets.'
)
FILENAME_HELP = (
    'Choose a preset, or Custom… to build your own.\n\n'
    'Use the + button to insert details such as Track Number or Title. '
    'They appear in {curly braces} and are replaced for every track. '
    'The file extension is added automatically.\n\n'
    'Include Track Number or Title so files don’t overwrite each other. '
    'A filename can’t contain /.'
)


class TemplateEditor:
    """Preset combo, Custom… entry with Insert menu, and Preview for one template."""

    def __init__(
        self,
        window: Ready2RipWindow,
        *,
        kind: str,
        group: Adw.PreferencesGroup,
        schemes: tuple[NamingScheme, ...],
        tokens: tuple[NamingToken, ...],
        store_key: str,
        default_template: str,
        help_text: str,
        help_label: str,
    ) -> None:
        self.window = window
        self.kind = kind
        self.schemes = schemes
        self.store_key = store_key
        self.default_template = default_template
        self.custom_text = ''
        self.error: str | None = None

        self.combo = Adw.ComboRow(title='Preset')
        self.combo.set_model(Gtk.StringList.new([s.label for s in schemes]))
        self._bind_popup_tooltips()
        self.combo.connect('notify::selected', self._on_preset_changed)

        self.entry = Adw.EntryRow(title='Template')
        self.entry.connect('changed', self._on_entry_changed)
        self._insert_group = Gio.SimpleActionGroup()
        insert = Gio.SimpleAction.new('insert', GLib.VariantType.new('s'))
        insert.connect('activate', self._on_insert)
        self._insert_group.add_action(insert)
        self.entry.insert_action_group(f'naming-{kind}', self._insert_group)
        self.insert_button = Gtk.MenuButton(
            valign=Gtk.Align.CENTER,
            menu_model=self._insert_menu(tokens, kind),
            tooltip_text='Insert Item',
        )
        self.insert_button.add_css_class('flat')
        apply_icon(self.insert_button, 'list-add-symbolic', display=window.get_display())
        self.insert_button.update_property([Gtk.AccessibleProperty.LABEL], ['Insert Item'])
        self.entry.add_suffix(self.insert_button)

        self.preview = Adw.ActionRow(title='Preview', subtitle_selectable=True)
        self.preview.set_use_markup(False)  # paths may contain & or <
        self.preview.set_subtitle_lines(0)
        self.preview.add_css_class('property')
        self.preview.set_activatable(False)

        group.set_header_suffix(self._help_button(help_text, help_label))
        group.add(self.combo)
        group.add(self.entry)
        self._group = group

    # —— widgets ——

    def _bind_popup_tooltips(self) -> None:
        """Hover a preset in the dropdown to see its pattern."""
        factory = Gtk.SignalListItemFactory()

        def on_setup(_f: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
            label = Gtk.Label(xalign=0.0, hexpand=True)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            item.set_child(label)

        def on_bind(_f: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
            label = item.get_child()
            pos = int(item.get_position())
            if isinstance(label, Gtk.Label) and 0 <= pos < len(self.schemes):
                label.set_label(self.schemes[pos].label)
                label.set_tooltip_text(scheme_tooltip(self.schemes[pos]))

        factory.connect('setup', on_setup)
        factory.connect('bind', on_bind)
        self.combo.set_list_factory(factory)
        self._factory = factory  # keep alive

    @staticmethod
    def _insert_menu(tokens: tuple[NamingToken, ...], kind: str) -> Gio.Menu:
        def add(menu: Gio.Menu, entry: NamingToken) -> None:
            item = Gio.MenuItem.new(entry.label, None)
            item.set_action_and_target_value(
                f'naming-{kind}.insert', GLib.Variant.new_string(entry.token)
            )
            menu.append_item(item)

        menu = Gio.Menu()
        items = Gio.Menu()
        for entry in tokens:
            add(items, entry)
        menu.append_section(None, items)
        if kind == KIND_FOLDER:
            extra = Gio.Menu()
            add(extra, FOLDER_SEPARATOR)
            menu.append_section(None, extra)
        return menu

    def _help_button(self, text: str, label: str) -> Gtk.MenuButton:
        return info_button(self.window.get_display(), text, label)

    # —— state ——

    @property
    def on_custom(self) -> bool:
        idx = self.combo.get_selected()
        return 0 <= idx < len(self.schemes) and self.schemes[idx].id == 'custom'

    def load(self, template: str) -> None:
        """Show *template* from the store (preset when it matches, else Custom…)."""
        stored = (template or '').strip()
        idx = scheme_index(self.schemes, stored or self.default_template)
        with self._quiet():
            self.combo.set_selected(idx)
            if self.schemes[idx].id == 'custom':
                self.custom_text = stored
                self.entry.set_text(stored)
            else:
                self.entry.set_text(self.schemes[idx].template)
        self._sync()

    def _quiet(self):
        """Block our own change handlers while the widgets are set from code."""
        return block_handlers(
            [
                (self.combo, self._on_preset_changed),
                (self.entry, self._on_entry_changed),
            ]
        )

    def _current_template(self) -> str:
        idx = self.combo.get_selected()
        if 0 <= idx < len(self.schemes) and self.schemes[idx].id != 'custom':
            return self.schemes[idx].template
        return self.entry.get_text().strip()

    def _sync(self) -> None:
        """Entry visibility + validation styling from the current widget state."""
        custom = self.on_custom
        self.entry.set_visible(custom)
        self.error = validate_template(self._current_template(), self.kind) if custom else None
        if self.error:
            self.entry.add_css_class('error')
            self.preview.add_css_class('error')
        else:
            self.entry.remove_css_class('error')
            self.preview.remove_css_class('error')
        invalid = (
            Gtk.AccessibleInvalidState.TRUE if self.error else Gtk.AccessibleInvalidState.FALSE
        )
        # GTK reads this state with g_value_get_int, so pass a plain int GValue;
        # PyGObject would otherwise box the enum and trigger a GLib warning.
        self.entry.update_state(
            [Gtk.AccessibleState.INVALID], [GObject.Value(GObject.TYPE_INT, int(invalid))]
        )
        idx = self.combo.get_selected()
        if 0 <= idx < len(self.schemes):
            self.combo.set_tooltip_text(scheme_tooltip(self.schemes[idx]))

    # —— handlers ——

    def _on_preset_changed(self, *_args) -> None:
        idx = self.combo.get_selected()
        if not (0 <= idx < len(self.schemes)):
            return
        scheme = self.schemes[idx]
        if scheme.id == 'custom':
            # Start from what is in use now so Custom… is a tweak, not a blank page.
            seed = self.custom_text or str(getattr(self.window.store.get(), self.store_key))
            with self._quiet():
                self.entry.set_text(seed)
            self._sync()
            self._save_if_valid(seed)
        else:
            with self._quiet():
                self.entry.set_text(scheme.template)
            self._sync()
            self._save_if_valid(scheme.template)
        self.window.naming_section.refresh()

    def _on_entry_changed(self, *_args) -> None:
        if not self.on_custom:
            return
        text = self.entry.get_text().strip()
        self.custom_text = text
        self._sync()
        self._save_if_valid(text)
        self.window.naming_section.refresh()

    def _save_if_valid(self, template: str) -> None:
        # A template with a problem is never saved: rips keep the last good one.
        if validate_template(template, self.kind) is None:
            self.window.store.update(**{self.store_key: template})

    def _on_insert(self, _action: Gio.SimpleAction, param: GLib.Variant) -> None:
        token = param.get_string()
        entry = self.entry
        # PyGObject returns (start, end) for a selection and () for none.
        bounds = tuple(entry.get_selection_bounds())[-2:]
        if len(bounds) == 2 and bounds[0] != bounds[1]:
            entry.delete_text(*bounds)
            pos = min(bounds)
        else:
            pos = entry.get_position()
        entry.insert_text(token, pos)
        entry.set_position(pos + len(token))
        delegate = entry.get_delegate()
        focus = getattr(delegate, 'grab_focus_without_selecting', None)
        (focus or entry.grab_focus)()


class NamingSection:
    """Album Folder + Track Filename groups with a shared live Preview."""

    def __init__(self, window: Ready2RipWindow, settings: Any) -> None:
        self.window = window
        self.folder = TemplateEditor(
            window,
            kind=KIND_FOLDER,
            group=window.folder_naming_group,
            schemes=FOLDER_SCHEMES,
            tokens=FOLDER_TOKENS,
            store_key='album_folder_template',
            default_template=DEFAULT_ALBUM_FOLDER_TEMPLATE,
            help_text=FOLDER_HELP,
            help_label='About Album Folder Naming',
        )
        self.filename = TemplateEditor(
            window,
            kind=KIND_FILENAME,
            group=window.filename_naming_group,
            schemes=FILENAME_SCHEMES,
            tokens=FILENAME_TOKENS,
            store_key='filename_template',
            default_template=DEFAULT_FILENAME_TEMPLATE,
            help_text=FILENAME_HELP,
            help_label='About Track Filename Naming',
        )

        self.artist_row = Adw.ComboRow(
            title='Multiple Artists',
        )
        self.artist_row.set_model(Gtk.StringList.new([label for _sid, label in ARTIST_STYLES]))
        self.artist_row.connect('notify::selected', window._on_artist_style_changed)
        window.filename_naming_group.add(self.artist_row)

        window.folder_naming_group.add(self.folder.preview)
        window.filename_naming_group.add(self.filename.preview)
        self.load(settings)

    def load(self, settings: Any) -> None:
        """Refresh every row from *settings* (no writes to the store)."""
        self.folder.load(settings.album_folder_template)
        self.filename.load(settings.filename_template)
        ids = [sid for sid, _label in ARTIST_STYLES]
        style = normalize_artist_style(settings.artist_style)
        if style in ids:
            self.artist_row.handler_block_by_func(self.window._on_artist_style_changed)
            self.artist_row.set_selected(ids.index(style))
            self.artist_row.handler_unblock_by_func(self.window._on_artist_style_changed)
        self.refresh()

    def refresh(self) -> None:
        """Recompute both Preview rows (also after a disc, format or artist change)."""
        settings = self.window.store.get()
        ext = ENCODE_EXTENSIONS.get(settings.encode_format, '.flac')
        try:
            folder, full = preview_paths(
                folder_template=settings.album_folder_template,
                filename_template=settings.filename_template,
                album=getattr(self.window, '_album', None),
                extension=ext,
                artist_style=settings.artist_style,
            )
        except Exception:
            folder, full = '', ''
        for editor, value in ((self.folder, folder or '(Output Folder)'), (self.filename, full)):
            # Name the problem inline; otherwise show the path a rip would use.
            editor.preview.set_subtitle(editor.error or value)
            editor.preview.set_title('Not Saved' if editor.error else 'Preview')
