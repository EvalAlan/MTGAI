"""Always-on-top mini panel for Wayland: a layer-shell overlay window (above other windows, including
fullscreen games) showing the panel's ?mini page. It never takes keyboard focus, so Arena keeps it.

    python3 -m mtgai.overlay [--edge right|left] [--width 420] [--height 0] [--output DP-2] [--opacity 0.95]

Running it again while it's open toggles it (hide/show), so it can be bound to a keyboard shortcut.
Needs GTK 4, gtk4-layer-shell and WebKitGTK 6 (Arch: gtk4-layer-shell webkitgtk-6.0) and a compositor with
layer-shell (COSMIC, KDE, Hyprland, Sway, niri...; not GNOME)."""
from __future__ import annotations

import argparse
import os
import sys

LIB = "/usr/lib/libgtk4-layer-shell.so"
APP_ID = "io.github.evalalan.MTGAI.Overlay"


def _preload() -> None:
    """gtk4-layer-shell must be loaded before libwayland-client, so re-exec with it preloaded."""
    if LIB in os.environ.get("LD_PRELOAD", "") or not os.path.exists(LIB):
        return
    env = dict(os.environ, LD_PRELOAD=(LIB + " " + os.environ.get("LD_PRELOAD", "")).strip())
    os.execvpe(sys.executable, [sys.executable, "-m", "mtgai.overlay", *sys.argv[1:]], env)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="mtgai-overlay", description="Always-on-top MTGAI mini panel (Wayland).")
    ap.add_argument("--edge", choices=("right", "left"), default="right")
    ap.add_argument("--width", type=int, default=420)
    ap.add_argument("--height", type=int, default=0, help="0 = full height of the screen")
    ap.add_argument("--margin", type=int, default=0)
    ap.add_argument("--output", default=None, help="monitor connector, e.g. DP-2 (default: the compositor's choice)")
    ap.add_argument("--opacity", type=float, default=0.96)
    ap.add_argument("--url", default="http://127.0.0.1:47380/?mini")
    a = ap.parse_args(argv)
    _preload()

    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gtk4LayerShell", "1.0")
    gi.require_version("WebKit", "6.0")
    from gi.repository import Gio, Gtk, Gtk4LayerShell as LS, WebKit

    if not LS.is_supported():
        print("This compositor doesn't support layer-shell overlays (GNOME doesn't); "
              "open the mini panel in a browser instead: " + a.url, file=sys.stderr)
        return 2

    app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
    state = {"win": None}

    def build(app):
        win = Gtk.ApplicationWindow(application=app, title="MTGAI")
        LS.init_for_window(win)
        LS.set_namespace(win, "mtgai")
        LS.set_layer(win, LS.Layer.OVERLAY)
        LS.set_keyboard_mode(win, LS.KeyboardMode.NONE)  # clicks work; Arena keeps the keyboard
        LS.set_exclusive_zone(win, 0)                     # float over windows, don't push them aside
        side = LS.Edge.RIGHT if a.edge == "right" else LS.Edge.LEFT
        LS.set_anchor(win, side, True)
        LS.set_anchor(win, LS.Edge.TOP, True)
        if not a.height:
            LS.set_anchor(win, LS.Edge.BOTTOM, True)
        for e in (side, LS.Edge.TOP, LS.Edge.BOTTOM):
            LS.set_margin(win, e, a.margin)
        if a.output:
            mons = win.get_display().get_monitors()
            for i in range(mons.get_n_items()):
                m = mons.get_item(i)
                if m.get_connector() == a.output:
                    LS.set_monitor(win, m)
        win.set_default_size(a.width, a.height or 600)
        win.set_opacity(max(0.3, min(1.0, a.opacity)))

        view = WebKit.WebView()
        view.get_settings().set_enable_developer_extras(False)

        def external(_view, action):  # "full panel" and other new-window links open in the normal browser
            uri = action.get_request().get_uri()
            if uri:
                Gio.AppInfo.launch_default_for_uri(uri, None)
            return None
        view.connect("create", external)
        view.load_uri(a.url)
        win.set_child(view)
        return win

    def activate(app):
        w = state["win"]
        if w is None:
            state["win"] = w = build(app)
            w.present()
        else:
            w.set_visible(not w.get_visible())  # a second launch toggles it

    app.connect("activate", activate)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
