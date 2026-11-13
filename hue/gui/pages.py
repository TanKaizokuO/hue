"""Wallpaper selection, palette editing, application, and settings screens."""

from pathlib import Path

from gi.repository import Adw, Gdk, Gio, Gtk

from hue.core import apply, config, palette, paths, plugins
from .preview import Preview


def scrolled(child):
    view = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
    view.set_child(child)
    return view


def padded_box(spacing=12):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
    box.set_margin_top(16)
    box.set_margin_bottom(16)
    box.set_margin_start(16)
    box.set_margin_end(16)
    return box


def clear(box):
    while child := box.get_first_child():
        box.remove(child)


class HomePage(Gtk.Box):
    def __init__(self, app):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.app = app
        self.append(Gtk.Label(label='Choose a wallpaper or drop an image here', margin_top=12))
        self.grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,
                                max_children_per_line=5, min_children_per_line=1,
                                row_spacing=10, column_spacing=10,
                                margin_top=12, margin_bottom=12,
                                margin_start=12, margin_end=12)
        self.append(scrolled(self.grid))
        for drop_type in (Gdk.FileList, Gio.File):
            target = Gtk.DropTarget.new(drop_type, Gdk.DragAction.COPY)
            target.connect('drop', self._drop)
            self.add_controller(target)
        self.scan_id = 0

    def _drop(self, _target, value, _x, _y):
        files = value.get_files() if isinstance(value, Gdk.FileList) else [value]
        for file in files:
            path = file.get_path()
            if path and Path(path).suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp'):
                self.app.generate(path)
                return True
        return False

    def refresh(self):
        self.scan_id += 1
        scan_id = self.scan_id
        folders = list(self.app.config.wallpaper_dirs)

        def scan():
            images = set()
            for folder in folders:
                root = paths.expand(folder)
                if root.is_dir():
                    images.update(p for p in root.rglob('*') if p.is_file() and
                                  p.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp'))
            return sorted(images, key=lambda p: str(p).casefold())

        def show(images):
            if scan_id != self.scan_id:
                return
            clear(self.grid)
            for image in images:
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                picture = Gtk.Picture.new_for_filename(str(image))
                picture.set_size_request(150, 100)
                picture.set_content_fit(Gtk.ContentFit.COVER)
                box.append(picture)
                label = Gtk.Label(label=image.name, ellipsize=3, max_width_chars=20)
                box.append(label)
                button = Gtk.Button(child=box, tooltip_text=str(image))
                button.connect('clicked', lambda _button, p=image: self.app.generate(str(p)))
                self.grid.append(button)
        self.app.work(scan, show)


class EditorPage(Gtk.Box):
    def __init__(self, app):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        self.updating = False
        self.body = padded_box()
        self.append(scrolled(self.body))
        self.title = Gtk.Label(label='Select a wallpaper to begin', xalign=0)
        self.title.add_css_class('title-2')
        self.body.append(self.title)
        controls = Gtk.Box(spacing=8)
        self.mode = Gtk.ToggleButton(label='Light mode')
        self.mode.connect('toggled', self._mode_changed)
        controls.append(self.mode)
        controls.append(Gtk.Label(label='Vibrancy'))
        self.vibrancy = Gtk.DropDown.new_from_strings(['Material', 'Vivid', 'Muted'])
        controls.append(self.vibrancy)
        regen = Gtk.Button(label='Regenerate from seed')
        regen.connect('clicked', lambda *_: self.regenerate())
        controls.append(regen)
        self.body.append(controls)
        self.swatches = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,
                                    max_children_per_line=8, column_spacing=6, row_spacing=6)
        self.body.append(self.swatches)
        self.checks = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,
                                  max_children_per_line=3, column_spacing=6, row_spacing=6)
        self.body.append(self.checks)
        self.preview = Preview()
        self.body.append(self.preview)
        actions = Gtk.Box(spacing=8)
        save = Gtk.Button(label='Save theme')
        save.connect('clicked', lambda *_: app.save())
        actions.append(save)
        apply_button = Gtk.Button(label='Apply…')
        apply_button.add_css_class('suggested-action')
        apply_button.connect('clicked', lambda *_: app.show_apply())
        actions.append(apply_button)
        self.body.append(actions)

    def set_theme(self, theme):
        self.updating = True
        self.mode.set_active(theme.mode == 'light')
        self.updating = False
        self.refresh()

    def _mode_changed(self, _button):
        if not self.updating:
            self.regenerate()

    def regenerate(self):
        theme = self.app.theme
        if not theme or not theme.wallpaper:
            return
        self.app.generate(theme.wallpaper, 'light' if self.mode.get_active() else 'dark',
                          ['material', 'vivid', 'muted'][self.vibrancy.get_selected()], theme.name)

    def refresh(self):
        theme = self.app.theme
        if not theme:
            return
        self.title.set_label(theme.name)
        clear(self.swatches)
        for key in palette.COLOR_KEYS:
            self._swatch(key, theme.colors[key], key, None)
        for index, color in enumerate(theme.ansi):
            self._swatch(f'ansi[{index}]', color, None, index)
        clear(self.checks)
        for check in palette.contrast_report(theme):
            label = Gtk.Label(label=f'{check.fg} / {check.bg}: {check.ratio:.2f}:1 (≥{check.required:g})')
            label.add_css_class('success' if check.ok else 'error')
            provider = Gtk.CssProvider()
            color = '#22863a' if check.ok else '#c01c28'
            provider.load_from_data(f'label {{ color: {color}; }}'.encode())
            label.get_style_context().add_provider(provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self.checks.append(label)
        self.preview.set_theme(theme)

    def _swatch(self, title, color, key, index):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        chip = Gtk.DrawingArea(content_width=62, content_height=32)
        rgba = Gdk.RGBA()
        rgba.parse(color)
        def draw(_area, cr, width, height):
            cr.set_source_rgba(rgba.red, rgba.green, rgba.blue, rgba.alpha)
            cr.rectangle(0, 0, width, height)
            cr.fill()
        chip.set_draw_func(draw)
        box.append(chip)
        box.append(Gtk.Label(label=title))
        button = Gtk.Button(child=box, tooltip_text=color)
        button.connect('clicked', self._choose, rgba, key, index)
        self.swatches.append(button)

    def _choose(self, _button, rgba, key, index):
        theme = self.app.theme
        dialog = Gtk.ColorDialog(title='Choose colour', with_alpha=False)
        def chosen(dialog, result):
            try:
                value = dialog.choose_rgba_finish(result)
            except Exception:
                return
            if self.app.theme is not theme:
                return
            color = '#{:02x}{:02x}{:02x}'.format(
                round(value.red * 255), round(value.green * 255), round(value.blue * 255))
            if key is not None:
                theme.colors[key] = color
            else:
                theme.ansi[index] = color
            self.refresh()
        dialog.choose_rgba(self.app.window, rgba, None, chosen)


class ApplyWindow(Adw.Window):
    def __init__(self, app):
        super().__init__(transient_for=app.window, modal=True, title='Apply theme',
                         default_width=520, default_height=500)
        self.app = app
        self.choices = {}
        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(self.root)
        self.root.append(Adw.HeaderBar())
        self.body = padded_box()
        self.root.append(scrolled(self.body))
        self.status = Gtk.Label(label='Detecting applications…', xalign=0, wrap=True)
        self.body.append(self.status)
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.body.append(self.list)
        self.button = Gtk.Button(label='Apply selected')
        self.button.add_css_class('suggested-action')
        self.button.set_sensitive(False)
        self.button.connect('clicked', self._apply)
        self.body.append(self.button)
        app.work(lambda: plugins.detected(config.enabled(app.available_plugins(), app.config)),
                 self._show_plugins)

    def _show_plugins(self, available):
        self.available = available
        self.status.set_label('Select applications to theme' if available else 'No supported applications detected')
        for plugin in available.values():
            check = Gtk.CheckButton(label=plugin.name, active=True)
            self.list.append(check)
            self.choices[plugin.id] = check
            warnings = []
            if plugin.warning:
                warnings.append(plugin.warning)
            if any(hook.mode == 'replace' for hook in plugin.hooks):
                warnings.append('Replaces a configuration file after backing it up.')
            if warnings:
                label = Gtk.Label(label='⚠ ' + ' '.join(warnings), wrap=True, xalign=0, margin_start=24)
                label.add_css_class('warning')
                self.list.append(label)
        self.button.set_sensitive(bool(available))

    def _apply(self, _button):
        selected = [key for key, check in self.choices.items() if check.get_active()]
        if not selected:
            self.status.set_label('Select at least one application.')
            return
        self.button.set_sensitive(False)
        self.status.set_label('Applying…')
        theme = palette.Theme.from_dict(self.app.theme.to_dict())
        self.app.work(lambda: apply.apply(theme, only=selected, plugins=self.available,
                                         config=self.app.config), self._done, self._failed)

    def _failed(self, message):
        self.status.set_label(message)
        self.button.set_sensitive(True)

    def _done(self, result):
        clear(self.list)
        for item in result.results:
            self.list.append(Gtk.Label(label=f'{item.id}: {item.status}' +
                                       (f' — {item.message}' if item.message else ''),
                                       xalign=0, wrap=True))
        self.status.set_label('Apply complete' if result.exit_code == 0 else 'Apply completed with warnings')
        self.set_modal(False)
        self.button.set_sensitive(True)
        toast = Adw.Toast(title='Theme applied')
        toast.set_button_label('Undo')
        toast.connect('button-clicked', lambda *_: self.app.undo())
        self.app.toasts.add_toast(toast)


class SettingsWindow(Adw.PreferencesWindow):
    def __init__(self, app):
        super().__init__(transient_for=app.window, modal=True, title='Settings',
                         default_width=600, default_height=650)
        self.app = app
        page = Adw.PreferencesPage()
        self.add(page)
        self.plugin_group = Adw.PreferencesGroup(title='Applications')
        page.add(self.plugin_group)
        self.folder_group = Adw.PreferencesGroup(title='Wallpaper folders')
        page.add(self.folder_group)
        self._folder_rows = []
        self._folders()
        add = Gtk.Button(label='Add folder…')
        add.connect('clicked', self._add_folder)
        self.folder_group.set_header_suffix(add)
        restore_group = Adw.PreferencesGroup(title='Restore')
        page.add(restore_group)
        row = Adw.ActionRow(title='Restore my original look',
                            subtitle='Remove hue hooks and restore backed-up configurations')
        button = Gtk.Button(label='Restore…', valign=Gtk.Align.CENTER)
        button.add_css_class('destructive-action')
        button.connect('clicked', self._confirm_restore)
        row.add_suffix(button)
        restore_group.add(row)
        app.work(app.available_plugins, self._plugins)

    def _plugins(self, available):
        for plugin in available.values():
            row = Adw.SwitchRow(title=plugin.name, subtitle=plugin.id,
                                active=plugin.id not in self.app.config.disabled)
            row.connect('notify::active', self._toggle_plugin, plugin.id)
            self.plugin_group.add(row)

    def _toggle_plugin(self, row, _param, plugin_id):
        disabled = self.app.config.disabled
        if row.get_active():
            if plugin_id in disabled:
                disabled.remove(plugin_id)
        elif plugin_id not in disabled:
            disabled.append(plugin_id)
        try:
            config.save_config(self.app.config)
        except Exception as error:
            self.app.toast(str(error))

    def _folders(self):
        for row in self._folder_rows:
            self.folder_group.remove(row)
        self._folder_rows.clear()
        for folder in self.app.config.wallpaper_dirs:
            row = Adw.ActionRow(title=folder)
            button = Gtk.Button.new_from_icon_name('user-trash-symbolic')
            button.set_valign(Gtk.Align.CENTER)
            button.set_tooltip_text('Remove folder')
            button.connect('clicked', self._remove_folder, folder)
            row.add_suffix(button)
            self.folder_group.add(row)
            self._folder_rows.append(row)

    def _remove_folder(self, _button, folder):
        self.app.config.wallpaper_dirs.remove(folder)
        self._save_folders()

    def _add_folder(self, _button):
        dialog = Gtk.FileDialog(title='Choose wallpaper folder')
        def selected(dialog, result):
            try:
                file = dialog.select_folder_finish(result)
            except Exception:
                return
            path = file.get_path()
            if path and path not in self.app.config.wallpaper_dirs:
                self.app.config.wallpaper_dirs.append(path)
                self._save_folders()
        dialog.select_folder(self, None, selected)

    def _save_folders(self):
        try:
            config.save_config(self.app.config)
        except Exception as error:
            self.app.toast(str(error))
            return
        self._folders()
        self.app.home.refresh()

    def _confirm_restore(self, _button):
        dialog = Adw.MessageDialog(transient_for=self, heading='Restore original look?',
                                   body='Remove hue hooks and restore original configurations for all applications?')
        dialog.add_response('cancel', 'Cancel')
        dialog.add_response('restore', 'Restore')
        dialog.set_response_appearance('restore', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        def response(_dialog, response_id):
            if response_id == 'restore':
                self.app.work(apply.restore, self._restored)
        dialog.connect('response', response)
        dialog.present()

    def _restored(self, results):
        failures = [r for r in results if r.status not in ('ok', 'skipped')]
        if failures:
            self.app.toast('Restore warnings: ' + '; '.join(f'{r.id}: {r.message}' for r in failures))
        else:
            self.app.toast('Original look restored')
