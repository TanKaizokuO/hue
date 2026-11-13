"""Application shell and asynchronous core operations."""

import sys
import threading

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gio, GLib, Gtk

from hue.core import apply, config, extract, palette, paths, plugins
from .pages import HomePage, EditorPage, SettingsWindow, ApplyWindow


class HueApplication(Adw.Application):
    def __init__(self):
        super().__init__(application_id='io.github.tankaizokuo.Hue',
                         flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window = None
        self.theme = None
        self.config = config.load_config()
        self.generation = 0

    def do_activate(self):
        if self.window:
            self.window.present()
            return
        self.window = Adw.ApplicationWindow(application=self, title='hue',
                                            default_width=900, default_height=720)
        self.toasts = Adw.ToastOverlay()
        self.window.set_content(self.toasts)
        shell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toasts.set_child(shell)
        header = Adw.HeaderBar()
        shell.append(header)
        settings = Gtk.Button.new_from_icon_name('emblem-system-symbolic')
        settings.set_tooltip_text('Settings')
        settings.connect('clicked', lambda *_: SettingsWindow(self).present())
        header.pack_end(settings)
        self.stack = Gtk.Stack(vexpand=True)
        switcher = Gtk.StackSwitcher(stack=self.stack)
        header.set_title_widget(switcher)
        shell.append(self.stack)
        self.home = HomePage(self)
        self.editor = EditorPage(self)
        self.stack.add_titled(self.home, 'home', 'Wallpapers')
        self.stack.add_titled(self.editor, 'editor', 'Editor')
        self.window.present()
        self.home.refresh()

    def toast(self, message):
        self.toasts.add_toast(Adw.Toast(title=str(message)))

    def work(self, function, success, failure=None):
        def run():
            try:
                result = function()
            except Exception as error:
                message = str(error)
                GLib.idle_add(lambda: (failure or self.toast)(message) or False)
            else:
                GLib.idle_add(lambda: success(result) or False)
        threading.Thread(target=run, daemon=True).start()

    def available_plugins(self):
        dirs = [paths.bundled_plugins_dir(), paths.user_plugins_dir()]
        dirs.extend(paths.expand(p) for p in self.config.plugin_dirs)
        return plugins.discover(dirs)

    def generate(self, image, mode='dark', vibrancy='material', name=None):
        self.generation += 1
        generation = self.generation
        self.toast('Generating theme…')

        def done(theme):
            if generation != self.generation:
                return
            self.theme = theme
            self.editor.set_theme(theme)
            self.stack.set_visible_child_name('editor')

        self.work(lambda: extract.extract(image, mode=mode, name=name,
                                          vibrancy=vibrancy), done)

    def save(self):
        if self.theme:
            theme = palette.Theme.from_dict(self.theme.to_dict())
            self.work(lambda: palette.save_theme(theme),
                      lambda slug: self.toast(f'Saved {slug}'))

    def show_apply(self):
        if self.theme:
            ApplyWindow(self).present()

    def undo(self):
        self.work(apply.undo, lambda result: self.toast(
            'Undo complete' if result.exit_code == 0 else 'Undo completed with reload failures'))


def main():
    return HueApplication().run(sys.argv)
