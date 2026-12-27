# SPDX-License-Identifier: GPL-3.0-or-later
"""Adwaita Application subclass."""

from __future__ import annotations

import logging
from functools import partial

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gio, GLib, Gtk

from ready2rip import config
from ready2rip.drive_setup import drive_setup_skipped_this_session, needs_drive_setup
from ready2rip.i18n import N_, _
from ready2rip.icons import register_application_icons
from ready2rip.resources import METAINFO_RESOURCE, register_resources
from ready2rip.settings import SettingsStore
from ready2rip.shortcuts import present_keyboard_shortcuts
from ready2rip.startup_gate import GateState, StartupGate

log = logging.getLogger(__name__)


class Application(Adw.Application):
    """Main application object.

    Use ``startup`` / ``activate`` signal handlers instead of ``do_startup`` /
    ``do_activate`` vfuncs. Overriding those vfuncs segfaults during
    ``g_object_new`` on some AppImage PyGObject + bundled GLib stacks.
    """

    def __init__(self) -> None:
        self._store: SettingsStore | None = None
        self.startup_gate = StartupGate()
        self._startup_complete = False
        self._last_rip_folder: str | None = None
        super().__init__(
            application_id=config.APPLICATION_ID,
            flags=Gio.ApplicationFlags.HANDLES_OPEN,
        )
        # After default Adw/Gtk Application startup has run.
        # connect() rather than do_activate / do_open: overriding those vfuncs
        # segfaults on some AppImage PyGObject + bundled GLib stacks.
        self.connect_after('startup', self._on_startup)
        self.connect('activate', self._on_activate)
        self.connect('open', self._on_open)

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
        try:
            from ready2rip.rip.tmpdir import sweep_orphaned_scratch

            sweep_orphaned_scratch(self.store.get().resolved_output_directory())
        except Exception:
            log.debug('Could not sweep leftover rip scratch directories', exc_info=True)

    def remember_rip_folder(self, folder: str | None) -> None:
        """Remember the album folder from the latest finished rip."""
        text = (folder or '').strip()
        self._last_rip_folder = text or None

    def _present_main_window(self) -> None:
        if not self._startup_complete:
            return
        from ready2rip.window import Ready2RipWindow

        win = self.props.active_window
        if not win:
            windows = self.get_windows()
            win = windows[0] if windows else None
        if not win:
            win = Ready2RipWindow(application=self, store=self.store)
            win.set_icon_name(config.APPLICATION_ID)
        win.present()
        return win

    def _on_activate(self, *_args) -> None:
        win = self._present_main_window()
        if win is None:
            return
        self._maybe_show_drive_setup(win)

    def _on_open(self, _application, _files, _n_files, _hint) -> None:
        """Open from Removable Media or a ``cdda://`` URI: show the window."""
        # The URI only means an audio CD was inserted. The window already
        # watches the drive, so present it and ignore the path.
        self._on_activate()

    def _should_wait_for_drive_offsets(self) -> bool:
        """True on first launch until DriveOffsets.bin has been fetched or failed."""
        if self.startup_gate.offsets_finished:
            return False
        from ready2rip.drive_offsets import drive_offsets_cache_ready
        from ready2rip.drive_setup import drive_offset_already_known

        if drive_offsets_cache_ready():
            return False
        return not drive_offset_already_known(self.store)

    def drive_offsets_ready(self) -> None:
        """Called on the GTK main loop after the startup offset fetch finishes."""
        self.startup_gate.mark_offsets_finished()
        win = self.props.active_window
        if win is None:
            windows = self.get_windows()
            win = windows[0] if windows else None
        if win is not None:
            self._maybe_show_drive_setup(win)

    def _maybe_show_drive_setup(self, win) -> None:
        from ready2rip.window import Ready2RipWindow

        gate = self.startup_gate
        if isinstance(win, Ready2RipWindow):
            win.startup_gate = gate
        if gate.decided or drive_setup_skipped_this_session():
            if drive_setup_skipped_this_session() and not gate.decided:
                gate.mark_offsets_finished()
                gate.decide(needs_setup=False, skipped=True)
            return
        if not gate.offsets_finished and self._should_wait_for_drive_offsets():
            # Do not treat a listed drive as unknown, and do not block metadata,
            # until the background DriveOffsets.bin fetch hydrates profiles.
            gate.begin_loading_offsets()
            return
        gate.mark_offsets_finished()
        gate.decide(needs_setup=needs_drive_setup(self.store))
        if gate.state is GateState.NEEDS_SETUP:
            # Block metadata immediately — probe may finish before the dialog.
            if isinstance(win, Ready2RipWindow):
                win.set_drive_setup_open(True)
            GLib.idle_add(partial(self._deferred_drive_setup, win))

    def _deferred_drive_setup(self, win=None) -> bool:
        from ready2rip.window import Ready2RipWindow

        if win is None:
            win = self.props.active_window
        presented = False
        if isinstance(win, Ready2RipWindow) and not getattr(win, '_closed', False):
            win.present_drive_setup()
            presented = True
        if not presented and win is not None and hasattr(win, 'set_drive_setup_open'):
            win.set_drive_setup_open(False)
        return GLib.SOURCE_REMOVE

    def _on_quit(self, *_args) -> None:
        from ready2rip.drive_setup import cancel_active_calibration

        cancel_active_calibration(reap=True)
        self.quit()

    def _on_present(self, *_args) -> None:
        self._present_main_window()

    def _on_open_last_rip(self, *_args) -> None:
        folder = self._last_rip_folder
        win = self._present_main_window()
        if not folder:
            return
        try:
            launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(folder))
            launcher.launch(win, None, None, None)
        except Exception:
            log.debug('Could not open last rip folder %s', folder, exc_info=True)

    def _setup_actions(self) -> None:
        self.create_action('quit', self._on_quit, ['<primary>q'])
        self.create_action('present', self._on_present)
        self.create_action('open-last-rip', self._on_open_last_rip)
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
        disc.append(_('_Find Release…'), 'win.find-release')
        disc.append(_('_Eject Disc'), 'win.eject')
        menu.append_section(None, disc)
        section = Gio.Menu()
        section.append(_('_Preferences'), 'win.preferences')
        section.append(_('_Keyboard Shortcuts'), 'app.shortcuts')
        # Translators: {name} is the application name. Keep the leading underscore mnemonic.
        section.append(_('_About {name}').format(name=config.APPLICATION_NAME), 'app.about')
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


_COMMENTS = N_(
    'Ready to Rip lets you accurately rip audio CDs to lossless files with automatic metadata, cover art, lyrics, ReplayGain and more.'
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
    about.set_comments(_(_COMMENTS))
    if hasattr(about, 'set_debug_info') and hasattr(about, 'set_debug_info_filename'):
        try:
            from ready2rip.debug_info import collect_debug_info

            about.set_debug_info(collect_debug_info())
            about.set_debug_info_filename('ready2rip-debug.txt')
        except Exception:
            log.debug('Could not attach About debug information', exc_info=True)
    return about
