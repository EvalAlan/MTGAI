"""Local web panel. Binds to 127.0.0.1.

GET  /                     the panel
GET  /events               live updates (Server-Sent Events)
GET  /api/state            current game/draft, advice, status
GET  /api/history          record, insights, matches
GET  /api/decks            your decks; /api/deck?id=...  one deck in detail
GET  /api/economy          gold, gems, wildcards, free rewards, quests, events, plan
GET  /api/collection       set completion and deck wildcard goals
GET  /img/<grpId>[_face]   card image (Scryfall, cached); /img/n/<name> redirects to it
GET  /api/card?id=|name=   card inspector; /api/search?q=&colors=&fmt=&type=&cmc=&rarity=&set=&owned=&sort=
GET  /api/meta?fmt=        meta decks priced in your wildcards; /api/meta/deck?fmt=&id= as a builder deck
POST /api/meta/refresh     re-read MTGGoldfish now
GET  /api/builds | /api/build?id= | /api/build/from_deck?id= | /api/sets
POST /api/build/save | delete | analyze | parse | export
POST /api/ask | /api/screen | /api/provider | /api/auto | /api/trigger | /api/report"""
from __future__ import annotations

import json
import logging
from urllib.parse import parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .library import MAIN_FORMATS

log = logging.getLogger("mtgai.server")
WEB = Path(__file__).resolve().parent / "web"
STATIC = WEB / "static"


def make_handler(app):
    class H(BaseHTTPRequestHandler):
        server_version = "mtgai"

        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _static(self, name: str):
            """Bundled fonts and styles (mtgai/web/static), cached by the browser for a day."""
            types = {".css": "text/css; charset=utf-8", ".woff2": "font/woff2", ".svg": "image/svg+xml", ".png": "image/png"}
            f = STATIC / name
            if "/" in name or name.startswith(".") or f.suffix not in types or not f.is_file():
                return self._send(404, b"not found", "text/plain")
            body = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", types[f.suffix])
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=86400")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, default=str).encode(), "application/json")

        def _same_origin(self) -> bool:
            # Only the panel itself may press buttons (blocks other web pages posting to localhost).
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            return origin is None or origin.split("://", 1)[-1] == host

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._send(200, (WEB / "panel.html").read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/state":
                self._json(app.full())
            elif path in ("/api/history", "/api/decks", "/api/deck", "/api/economy", "/api/collection", "/api/drafts", "/api/draft",
                          "/api/home", "/api/match"):
                qs = {k: v[0] for k, v in parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "").items()}
                try:
                    if path == "/api/history":
                        out = app.history_view()
                    elif path == "/api/home":
                        out = app.home()
                    elif path == "/api/match":
                        out = app.match_detail(qs.get("id", "")) or {"error": "no such match"}
                    elif path == "/api/decks":
                        out = {"decks": app.decks.listing()}
                    elif path == "/api/deck":
                        out = app.decks.detail(qs.get("id", "")) or {"error": "no such deck"}
                        out["report"] = app.report(f"deck:{qs.get('id', '')}")
                        if not out.get("error"):
                            out["matchups"] = app.matchups(qs.get("id", ""))
                    elif path == "/api/drafts":
                        out = {"drafts": app.drafts_list()}
                    elif path == "/api/draft":
                        out = app.draft_replay(qs.get("key", "")) or {"error": "no such draft"}
                    elif path == "/api/economy":
                        out = {**app.economy(), "report": app.report("economy")}
                    else:
                        out = {**app.collection_view(), "reports": {f: app.report(f"ideas:{f}") for f in
                                                                    ("Standard", "Historic", "Alchemy", "Explorer", "Timeless")}}
                except Exception as e:
                    log.exception("api %s failed", path)
                    out = {"error": str(e)}
                self._json(out)
            elif path == "/api/export/matches.csv":
                body = app.matches_csv().encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="mtgai-matches.csv"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path.startswith("/static/"):
                self._static(path[len("/static/"):])
            elif path.startswith("/img/"):
                self._image(path)
            elif path in ("/api/meta", "/api/meta/deck"):
                qs = {k: v[0] for k, v in parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "").items()}
                try:
                    if path == "/api/meta":
                        out = app.meta.view(qs.get("fmt", "Standard"))
                        out["report"] = app.report(f"meta:{out['format']}")
                    else:
                        out = app.meta.deck(qs.get("fmt", "Standard"), qs.get("id", "")) or {"error": "no such deck"}
                except Exception as e:
                    log.exception("api %s failed", path)
                    out = {"error": str(e)}
                self._json(out)
            elif path in ("/api/card", "/api/search", "/api/builds", "/api/build", "/api/build/from_deck", "/api/sets", "/api/commanders", "/api/downloads", "/api/17lands"):
                qs = {k: v[0] for k, v in parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "").items()}
                try:
                    if path == "/api/card":
                        gid = int(qs.get("id") or 0)
                        if not gid and qs.get("name"):
                            e = app.lib.by_name(qs["name"])
                            gid = e["id"] if e else 0
                        out = app.lib.detail(gid) if gid else {"error": "unknown card"}
                    elif path == "/api/search":
                        out = app.lib.search(qs)
                    elif path == "/api/downloads":
                        out = app.downloads.view()
                    elif path == "/api/17lands":
                        from . import seventeen
                        out = seventeen.status(bool((app.cfg.get("seventeenlands") or {}).get("enabled")))
                    elif path == "/api/commanders":
                        f = qs.get("fmt", "Brawl")
                        out = {"commanders": app.lib.commanders(f, meta=app.meta.commander_share(f))}
                    elif path == "/api/sets":
                        out = {"sets": app.lib.sets(), "formats": [{"key": k, "label": l} for k, l in MAIN_FORMATS]}
                    elif path == "/api/builds":
                        out = {"builds": app.lib.list_builds(), "autobuild": app.report("autobuild")}
                    elif path == "/api/build":
                        out = app.lib.get_build(qs.get("id", "")) or {"error": "no such deck"}
                        out["report"] = app.report(f"build:{qs.get('id', '')}")
                    else:
                        out = app.lib.from_arena_deck(qs.get("id", "")) or {"error": "no such deck"}
                except Exception as e:
                    log.exception("api %s failed", path)
                    out = {"error": str(e)}
                self._json(out)
            elif path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                q = app.hub.subscribe()
                try:
                    self.wfile.write(f"data: {json.dumps({'kind': 'full', 'data': app.full()}, default=str)}\n\n".encode())
                    self.wfile.flush()
                    while not app.stop.is_set():
                        msgs = app.hub.wait(q, 15)
                        if not msgs:
                            self.wfile.write(b": ping\n\n")
                        # Collapse bursts: only the newest state matters.
                        last_state = max((i for i, m in enumerate(msgs) if m.startswith('{"kind": "state"')), default=-1)
                        for i, m in enumerate(msgs):
                            if m.startswith('{"kind": "state"') and i != last_state:
                                continue
                            self.wfile.write(f"data: {m}\n\n".encode())
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    app.hub.unsubscribe(q)
            else:
                self._send(404, b"not found", "text/plain")

        def _image(self, path: str):
            from urllib.parse import unquote
            rest = path[5:]
            face = 0
            try:
                if rest.startswith("n/"):  # by card name: redirect to the id so the browser caches one copy
                    e = app.lib.by_name(unquote(rest[2:]))
                    if not e:
                        return self._send(404, b"unknown card", "text/plain")
                    self.send_response(302)
                    self.send_header("Location", f"/img/{e['id']}")
                    self.send_header("Cache-Control", "max-age=86400")
                    self.end_headers()
                    return
                if "_" in rest:
                    rest, f = rest.split("_", 1)
                    face = int(f)
                f = app.images.path(int(rest), face)
            except (ValueError, OSError):
                f = None
            if f is None:
                return self._send(404, b"no image", "text/plain")
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "max-age=2592000, immutable")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_POST(self):
            if not self._same_origin():
                return self._json({"error": "forbidden"}, 403)
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
            except ValueError:
                body = {}
            path = self.path.split("?", 1)[0]
            if path == "/api/ask":
                app.ask_again()
            elif path == "/api/downloads":
                if body.get("stop"):
                    app.downloads.stop_current()
                    return self._json({"ok": True})
                jobs = [j for j in body.get("jobs") or [] if isinstance(j, str)]
                return self._json({"ok": True, "queued": app.downloads.submit(jobs)})
            elif path == "/api/17lands" and body.get("action") in ("token", "enable", "disable"):
                try:
                    return self._json({"ok": True, **app.seventeen(body["action"], body.get("token"))})
                except (ValueError, RuntimeError, OSError) as e:
                    return self._json({"ok": False, "error": str(e)})
            elif path == "/api/notice":
                app.store.put("notice", None)
                return self._json({"ok": True})
            elif path == "/api/playbook" and body.get("action") in ("update", "reset"):
                if body["action"] == "reset":
                    app.learning.reset()
                    return self._json({"ok": True})
                return self._json({"ok": app.learning.maybe_update(force=True)})
            elif path == "/api/follow_plan" and isinstance(body.get("on"), bool):
                app.set_follow_plan(body["on"])
            elif path == "/api/notify" and isinstance(body.get("on"), bool):
                app.set_notify(body["on"])
            elif path == "/api/auto_update":
                app.set_auto_update(body["meta"] if isinstance(body.get("meta"), list) else None,
                                    body["new_card_images"] if isinstance(body.get("new_card_images"), bool) else None)
            elif path == "/api/overlay":
                return self._json(app.overlay(str(body.get("action") or "toggle"), body.get("mode")))
            elif path == "/api/screen":
                app.read_screen()
            elif path == "/api/provider" and body.get("provider") in ("codex", "claude", "agy", "none"):
                app.set_provider(body["provider"])
            elif path == "/api/auto":
                app.set_auto(bool(body.get("on")))
            elif path == "/api/trigger" and isinstance(body.get("name"), str):
                app.set_trigger(body["name"], bool(body.get("on")))
            elif path == "/api/meta/refresh":
                return self._json({"ok": app.meta.refresh(str(body.get("fmt", "Standard")), force=True)})
            elif path.startswith("/api/build/"):
                try:
                    op = path[len("/api/build/"):]
                    if op == "save":
                        return self._json(app.lib.save_build(body))
                    if op == "delete":
                        app.lib.delete_build(str(body.get("id", "")))
                        return self._json({"ok": True})
                    if op == "analyze":
                        return self._json(app.lib.analyze(body))
                    if op == "parse":
                        return self._json(app.lib.parse(str(body.get("text", ""))))
                    if op == "export":
                        return self._json({"text": app.lib.export(body)})
                except Exception as e:
                    log.exception("build %s failed", path)
                    return self._json({"error": str(e)}, 400)
                return self._json({"error": "unknown"}, 404)
            elif path == "/api/report" and body.get("kind") in ("deck", "economy", "ideas", "build", "meta", "autobuild", "limited", "draftreview"):
                key = app.ask_report(body["kind"], body.get("arg"))
                return self._json({"ok": bool(key), "key": key})
            else:
                return self._json({"error": "unknown"}, 404)
            self._json({"ok": True})

    return H


def serve(app, host: str, port: int) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    return httpd
