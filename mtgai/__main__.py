"""MTGAI: live advice for MTG Arena drafts and games in a local web panel.

  python3 -m mtgai                 run the helper (panel at http://127.0.0.1:47380/)
  python3 -m mtgai --log FILE      follow a different log (e.g. a replay)
  python3 -m mtgai --provider none no AI calls (dry run)
  python3 -m mtgai state           print the current game/draft once and exit
  python3 -m mtgai overlay         open the on-top mini panel, or hide/show it (bind this to a key)
"""
from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
import webbrowser
from pathlib import Path

from .app import App, load_config
from .logtail import iter_file, unwrap


def main() -> None:
    ap = argparse.ArgumentParser(prog="mtgai", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="run", choices=["run", "state", "overlay"])
    ap.add_argument("--log", help="Player.log to follow (default: auto-detect)")
    ap.add_argument("--config", help="config file (default ~/.config/mtgai/config.json)")
    ap.add_argument("--provider", choices=["codex", "claude", "agy", "none"], help="override the AI provider")
    ap.add_argument("--port", type=int)
    ap.add_argument("--open", action="store_true", help="open the panel in a browser")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    cfg_path = Path(a.config) if a.config else None
    cfg = load_config(cfg_path)
    if a.provider:
        cfg["provider"] = a.provider
    if a.port:
        cfg["port"] = a.port
    if a.cmd == "overlay":
        from .overlay import toggle
        r = toggle(cfg)
        if not r.get("ok"):
            sys.exit(f"mtgai overlay: {r.get('error')}")
        return
    app = App(cfg, Path(a.log) if a.log else None, cfg_path)

    if a.cmd == "state":
        if not app.log_path:
            sys.exit("Player.log not found")
        for head, obj in iter_file(app.log_path):
            app.games.feed(head, obj)
            app.drafts.feed(head, unwrap(obj))
        app.refresh(force=True)
        print(json.dumps(app.state, indent=1, default=str))
        return

    from .server import serve
    httpd = serve(app, cfg["host"], cfg["port"])
    url = f"http://{cfg['host']}:{cfg['port']}/"
    logging.getLogger("mtgai").info("panel at %s | AI: %s | log: %s", url, app.provider.label(), app.log_path)
    app.run()

    def stop(*_):
        app.stop.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if a.open:
        webbrowser.open(url)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
