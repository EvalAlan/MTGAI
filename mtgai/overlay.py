"""Always-on-top mini panel for Wayland: a layer-shell overlay window (above other windows, including
fullscreen games) showing the panel's ?mini page. It never takes keyboard focus, so Arena keeps it.

    python3 -m mtgai.overlay [--edge right|left] [--width 420] [--height 0] [--output DP-2] [--opacity 0.95]

Running it again while it's open toggles it (hide/show), so it can be bound to a keyboard shortcut.
Needs GTK 4, gtk4-layer-shell and WebKitGTK 6 (Arch: gtk4-layer-shell webkitgtk-6.0) and a compositor with
layer-shell (COSMIC, KDE, Hyprland, Sway, niri...; not GNOME)."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

LIB = "/usr/lib/libgtk4-layer-shell.so"
APP_ID = "io.github.evalalan.MTGAI.Overlay"
UNIT = "mtgai-overlay"
DEFAULTS = {"edge": "right", "width": 420, "output": None, "opacity": 0.96}


def toggle(cfg: dict, action: str = "toggle") -> dict:
    """action "toggle" (the keyboard shortcut, `mtgai overlay`): open the overlay, or hide/show it if it's open.
    "open" (Pop out): a fresh overlay, replacing one that's open or hidden. "close" (Pop in): close it.
    It runs in its own systemd user unit when available, so restarting or updating MTGAI leaves it open."""
    o = {**DEFAULTS, **(cfg.get("overlay") or {})}
    out = o.get("output") or cfg.get("screenshot_output")
    cmd = [sys.executable, "-m", "mtgai.overlay", "--edge", str(o["edge"]), "--width", str(int(o["width"])),
           "--opacity", str(o["opacity"]), "--url", f"http://127.0.0.1:{cfg.get('port', 47380)}/?mini&overlay"]
    if out:
        cmd += ["--output", str(out)]
    root = str(Path(__file__).resolve().parent.parent)
    run = lambda c, t=10: subprocess.run(c, capture_output=True, text=True, timeout=t, cwd=root)
    last = lambda s: " ".join([ln for ln in (s or "").splitlines() if ln.strip() and "Vulkan" not in ln][-3:])
    try:
        if shutil.which("systemd-run") and shutil.which("systemctl"):
            active = run(["systemctl", "--user", "is-active", "--quiet", UNIT]).returncode == 0
            if action == "close":
                if active:
                    run(["systemctl", "--user", "stop", UNIT])
                return {"ok": True, "closed": True}
            if active and action == "open":
                run(["systemctl", "--user", "stop", UNIT])
                active = False
            if active:
                # Running: a second launch hands "activate" to it over D-Bus (it hides/shows itself) and exits.
                r = run(cmd, 15)
                return {"ok": True, "toggled": True} if r.returncode == 0 else \
                    {"ok": False, "error": last(r.stderr or r.stdout) or f"exit {r.returncode}"}
            run(["systemctl", "--user", "reset-failed", UNIT])
            r = run(["systemd-run", "--user", "--quiet", "--collect", f"--unit={UNIT}",
                     f"--working-directory={root}", "--description=MTGAI mini panel overlay", *cmd])
            if r.returncode != 0:
                return {"ok": False, "error": last(r.stderr) or "systemd-run failed"}
            time.sleep(2.5)
            if run(["systemctl", "--user", "is-active", "--quiet", UNIT]).returncode == 0:
                return {"ok": True, "opened": True}
            j = run(["journalctl", "--user", "-u", UNIT, "-n", "20", "--no-pager", "-o", "cat"]).stdout
            return {"ok": False, "error": last(j) or "the overlay exited"}
        # No systemd: a plain detached process (close and a fresh open aren't possible here; it toggles).
        if action == "close":
            return {"ok": False, "error": "closing the overlay needs systemd; use the keyboard shortcut to hide it"}
        p = subprocess.Popen(cmd, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             stdin=subprocess.DEVNULL, start_new_session=True, text=True)
        try:
            code = p.wait(timeout=2.5)
        except subprocess.TimeoutExpired:
            return {"ok": True, "opened": True}
        return {"ok": True, "toggled": True} if code == 0 else {"ok": False, "error": last(p.stderr.read()) or f"exit {code}"}
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "error": str(e)}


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
    from gi.repository import Gio, GLib, Gtk, Gtk4LayerShell as LS, WebKit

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

        # Keep the page alive: reload when a load fails (MTGAI restarting), the web process dies, or the page
        # isn't the mini panel any more (a reload that caught the server half-restarted left a blank full panel).
        def reload_later(*_):
            GLib.timeout_add_seconds(3, lambda: (view.load_uri(a.url), False)[1])
            return False
        view.connect("load-failed", lambda *_: reload_later() or True)
        view.connect("web-process-terminated", reload_later)

        def check():
            if not view.is_loading():
                def done(v, res):
                    try:
                        ok = v.evaluate_javascript_finish(res).to_boolean()
                    except GLib.Error:
                        ok = False
                    if not ok:
                        view.load_uri(a.url)
                view.evaluate_javascript("!!(document.body && document.body.classList.contains('mini') && typeof S === 'object')",
                                         -1, None, None, None, done)
            return True
        GLib.timeout_add_seconds(15, check)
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
