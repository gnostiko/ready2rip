# SPDX-License-Identifier: GPL-3.0-or-later
"""Adwaita Application subclass."""

from __future__ import annotations

import logging

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gio, GLib, Gtk

from ready2rip import config
from ready2rip.drive_setup import needs_drive_setup
from ready2rip.icons import register_application_icons
from ready2rip.resources import METAINFO_RESOURCE, register_resources
from ready2rip.settings import SettingsStore
from ready2rip.shortcuts import present_keyboard_shortcuts

log = logging.getLogger(__name__)


class Application(Adw.Application):
    """Main application object.

    Use ``startup`` / ``activate`` signal handlers instead of ``do_startup`` /
    ``do_activate`` vfuncs. Overriding those vfuncs segfaults during
    ``g_object_new`` on some AppImage PyGObject + bundled GLib stacks.
    """

    def __init__(self) -> None:
        self._store: SettingsStore | None = None
        self._setup_shown = False
        self._startup_complete = False
        super().__init__(
            application_id=config.APPLICATION_ID,
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        # After default Adw/Gtk Application startup has run.
        self.connect_after('startup', self._on_startup)
        self.connect('activate', self._on_activate)

    @property
    def store(self) -> SettingsStore:
        if self._store is None:
            self._store = SettingsStore()
        return self._store

    def _on_startup(self, *_args) -> None:
        # Register Adw widgets for Gtk.Template before any window is built.
        from ready2rip.window import ensure_adw_template_types

        ensure_adw_template_types()
        self._startup_complete = True
        GLib.set_application_name(config.APPLICATION_NAME)
        GLib.set_prgname(config.APPLICATION_ID)
        try:
            register_application_icons()
        except Exception:
            log.debug('Could not register application icons', exc_info=True)
        try:
            register_resources()
        except Exception:
            log.debug('Could not register application resources', exc_info=True)
        self._setup_actions()
        self.set_menubar(None)

    def _on_activate(self, *_args) -> None:
        if not self._startup_complete:
            return
        from ready2rip.window import Ready2RipWindow

        win = self.props.active_window
        if not win:
            win = Ready2RipWindow(application=self, store=self.store)
            win.set_icon_name(config.APPLICATION_ID)
        win.present()
        if not self._setup_shown and needs_drive_setup(self.store):
            self._setup_shown = True
            # Block metadata immediately — probe may finish before the dialog.
            if isinstance(win, Ready2RipWindow):
                win.set_drive_setup_open(True)
            GLib.idle_add(self._deferred_drive_setup)

    def _deferred_drive_setup(self) -> bool:
        from ready2rip.window import Ready2RipWindow

        win = self.props.active_window
        if isinstance(win, Ready2RipWindow):
            win.present_drive_setup()
        return GLib.SOURCE_REMOVE

    def _setup_actions(self) -> None:
        self.create_action('quit', lambda *_: self.quit(), ['<primary>q'])
        self.create_action('about', self.on_about)
        self.create_action(
            'shortcuts',
            self.on_shortcuts,
            ['<primary>question', '<shift><primary>slash'],
        )

        self.set_accels_for_action('win.close', ['<primary>w'])
        self.set_accels_for_action('win.rip', ['<primary>r'])
        self.set_accels_for_action('win.eject', ['<primary>e'])
        self.set_accels_for_action('win.preferences', ['<primary>comma'])
        self.set_accels_for_action('win.find-release', ['<primary>f'])

    def build_primary_menu(self) -> Gio.Menu:
        """HIG primary menu: app actions first, then the standard items.

        Eject Disc is here too so it stays reachable when the compact layout
        hides the header button.
        """
        menu = Gio.Menu()
        disc = Gio.Menu()
        disc.append('_Find Release…', 'win.find-release')
        disc.append('_Eject Disc', 'win.eject')
        menu.append_section(None, disc)
        section = Gio.Menu()
        section.append('_Preferences', 'win.preferences')
        section.append('_Keyboard Shortcuts', 'app.shortcuts')
        section.append(f'_About {config.APPLICATION_NAME}', 'app.about')
        menu.append_section(None, section)
        return menu

    def on_shortcuts(self, *_args) -> None:
        present_keyboard_shortcuts(self.props.active_window)

    def on_about(self, *_args) -> None:
        build_about_dialog().present(self.props.active_window)

    def create_action(self, name: str, callback, shortcuts: list[str] | None = None) -> None:
        action = Gio.SimpleAction.new(name, None)
        action.connect('activate', callback)
        self.add_action(action)
        if shortcuts:
            self.set_accels_for_action(f'app.{name}', shortcuts)


_COMMENTS = (
    'Ready2Rip lets you accurately rip audio CDs to lossless files '
    'with automatic metadata, cover art, lyrics, ReplayGain and more.'
)


def build_about_dialog() -> Adw.AboutDialog:
    """About dialog from the AppStream metainfo (release notes included).

    ``Adw.AboutDialog.new_from_appdata`` (libadwaita 1.5+) fills the name, icon,
    developer, version, links, license and "What's New" from the metainfo
    GResource. Without the resource (or on older libadwaita) the same fields are
    set by hand. Stock layout only; no reaching into the dialog's children.
    """
    about = None
    if register_resources() and hasattr(Adw.AboutDialog, 'new_from_appdata'):
        try:
            about = Adw.AboutDialog.new_from_appdata(METAINFO_RESOURCE, config.APPLICATION_VERSION)
        except Exception:
            about = None
    if about is None:
        about = Adw.AboutDialog(
            application_name=config.APPLICATION_NAME,
            application_icon=config.APPLICATION_ID,
            developer_name='gnostiko',
            version=config.APPLICATION_VERSION,
            website='https://github.com/gnostiko/ready2rip',
            issue_url='https://github.com/gnostiko/ready2rip/issues',
        )
    # Not covered by AppStream: credits, copyright, an explicit GTK license
    # (so the Legal page never falls back to "Custom"), and a short blurb.
    about.set_developers(['gnostiko https://github.com/gnostiko'])
    about.set_copyright('© 2026 gnostiko')
    about.set_license_type(Gtk.License.GPL_3_0)
    about.set_comments(_COMMENTS)
    return about
