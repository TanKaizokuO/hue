"""Live mock desktop and GTK widget preview."""

from gi.repository import Gtk

from hue.core.color import hex_to_rgb


class Preview(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.theme = None
        self.area = Gtk.DrawingArea(content_width=560, content_height=260, hexpand=True)
        self.area.set_draw_func(self._draw)
        self.append(self.area)
        self.widgets = Gtk.Box(spacing=8)
        self.widgets.append(Gtk.Button(label="Button"))
        self.widgets.append(Gtk.Entry(placeholder_text="Text field", hexpand=True))
        self.widgets.append(Gtk.CheckButton(label="Enabled", active=True))
        self.append(self.widgets)
        self.provider = Gtk.CssProvider()
        for widget in (self.widgets, *self._children(self.widgets)):
            widget.get_style_context().add_provider(
                self.provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    @staticmethod
    def _children(widget):
        child = widget.get_first_child()
        while child:
            yield child
            child = child.get_next_sibling()

    def set_theme(self, theme):
        self.theme = theme
        c = theme.colors
        css = (f"box, entry {{ background: {c['surface']}; color: {c['foreground']}; }} "
               f"button {{ background: {c['accent']}; color: {c['accent_fg']}; }} "
               f"checkbutton {{ color: {c['foreground']}; }}")
        self.provider.load_from_data(css.encode())
        self.area.queue_draw()

    def _draw(self, _area, cr, width, height):
        if self.theme is None:
            return
        c = self.theme.colors

        def fill(color, x, y, w, h):
            rgb = hex_to_rgb(color)
            cr.set_source_rgb(*(v / 255 for v in rgb))
            cr.rectangle(x, y, w, h)
            cr.fill()

        fill(c['border'], 0, 0, width, height)
        fill(c['background'], 2, 2, width - 4, height - 4)
        fill(c['surface'], 2, 2, width - 4, 30)
        fill(c['accent'], 14, 13, 8, 8)
        cr.select_font_face('monospace')
        cr.set_font_size(13)
        cr.set_source_rgb(*(v / 255 for v in hex_to_rgb(c['foreground'])))
        cr.move_to(30, 22)
        cr.show_text('hue  —  terminal preview')
        cr.move_to(18, 62)
        cr.show_text('$ echo "Hello, colour"')
        cr.move_to(18, 86)
        cr.show_text('Hello, colour')
        for i, color in enumerate(self.theme.ansi):
            x = 18 + (i % 8) * max(20, (width - 36) / 8)
            y = 110 + (i // 8) * 25
            fill(color, x, y, max(15, (width - 52) / 8), 18)
        fill(c['surface_alt'], 2, height - 28, width - 4, 26)
        cr.set_source_rgb(*(v / 255 for v in hex_to_rgb(c['muted'])))
        cr.move_to(14, height - 10)
        cr.show_text('Applications                         hue')
