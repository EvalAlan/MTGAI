"""Settings → Data & downloads: refresh meta decks, 17lands ratings, card images and the collection on demand,
and keep the chosen meta formats fresh in the background, so the tabs open without waiting.

One job runs at a time (the sites are free services; MTGGoldfish pages are 1.5 s apart, Scryfall lookups
110 ms apart). Progress is published to the panel as `downloads` events."""
from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections import deque

from .meta import FORMATS
from .ratings import ratings_path

log = logging.getLogger("mtgai.downloads")
META_MAX_AGE = 24 * 3600


class Downloads:
    def __init__(self, app):
        self.app = app
        self.queue: deque[str] = deque()
        self.current: dict | None = None      # {job, label, done, total, started}
        self.last: dict[str, dict] = {}       # job -> {at, ok, note}
        self._cv = threading.Condition()
        self.cancel = threading.Event()
        self.new_ids: set[int] = set()        # pictures to fetch for cards that just entered the collection

    # ── queue ────────────────────────────────────────────────────────────────
    def submit(self, jobs: list[str]) -> list[str]:
        added = []
        with self._cv:
            for j in jobs:
                if j in self.queue or (self.current and self.current["job"] == j) or not self._valid(j):
                    continue
                self.queue.append(j)
                added.append(j)
            self._cv.notify()
        self.publish()
        return added

    @staticmethod
    def _valid(j: str) -> bool:
        kind, _, arg = j.partition(":")
        return (kind == "meta" and arg in FORMATS) or (kind == "ratings" and arg.isalnum() and len(arg) <= 5) or \
            j in ("images:owned", "images:meta", "images:decks", "images:new", "collection", "17lands:install")

    def stop_current(self) -> None:
        with self._cv:
            self.queue.clear()
        self.cancel.set()
        self.publish()

    def worker(self) -> None:
        while not self.app.stop.is_set():
            with self._cv:
                while not self.queue and not self.app.stop.is_set():
                    self._cv.wait(5)
                if self.app.stop.is_set():
                    return
                job = self.queue.popleft()
            self.cancel.clear()
            self.current = {"job": job, "label": self.label(job), "done": 0, "total": 0, "started": time.time()}
            self.publish()
            try:
                note = self.run(job)
                self.last[job] = {"at": time.time(), "ok": True, "note": note}
            except Exception as e:
                log.warning("download %s failed: %s", job, e)
                self.last[job] = {"at": time.time(), "ok": False, "note": str(e)}
            self.current = None
            self.publish()

    def scheduler(self) -> None:
        """Hourly: queue the auto-updated meta formats whose lists are over a day old."""
        self.app.stop.wait(90)
        while not self.app.stop.is_set():
            try:
                self.watch_sets()
            except Exception:
                log.exception("set watch failed")
            for fmt in self.auto_formats():
                d = self.app.store.get(f"meta:{fmt}") or {}
                failed = time.time() - self.app.meta._err_at.get(fmt, 0) < META_MAX_AGE  # e.g. no recent decks
                if time.time() - d.get("fetched", 0) > META_MAX_AGE and not failed:
                    self.submit([f"meta:{fmt}"])
            self.app.stop.wait(3600)

    # ── new expansions ───────────────────────────────────────────────────────
    def watch_sets(self) -> list[str]:
        """Arena patches its card database for every new set. Hourly: reload MTGAI if the database file changed
        (when you're not mid-game), and when a set appears that wasn't there before, fetch its 17lands ratings,
        refresh the meta decks it will shake up, and tell you in the panel."""
        app = self.app
        from .paths import find_card_db
        path = find_card_db()
        if path and app.db.path and path != app.db.path:
            log.info("Arena's card database changed (%s); restarting to load it", path.name)
            app.store.put("notice", {"kind": "update", "at": time.time(),
                                     "text": "Arena updated its card database; MTGAI reloaded it."})
            if not app.state.get("game") and not app.state.get("draft") and os.environ.get("INVOCATION_ID"):
                subprocess.Popen(["systemctl", "--user", "restart", "mtgai"], start_new_session=True)
            return []
        rows = app.db.q("select ExpansionCode, count(*) from Cards where IsToken=0 and IsPrimaryCard=1 "
                        "group by ExpansionCode having count(*) >= 150")
        now = sorted(r[0] for r in rows if r[0])
        known = app.store.get("known_sets")
        if known is None:  # first run: remember what's there, announce nothing
            app.store.put("known_sets", now)
            return []
        new = [s for s in now if s not in known]
        if not new:
            return []
        app.store.put("known_sets", now)
        log.info("new set(s) in Arena: %s", ", ".join(new))
        self.submit([f"ratings:{s}" for s in new] + [f"meta:{f}" for f in self.auto_formats()])
        app.store.put("notice", {"kind": "set", "sets": new, "at": time.time(),
                                 "text": f"New in Arena: {', '.join(new)}. MTGAI is fetching its 17lands ratings (they fill "
                                         "in over the first days of drafting) and refreshing the meta decks."})
        app.hub.publish("data", {"areas": ["notice"]})
        return new

    def new_cards(self, names: list[str]) -> None:
        """Cards that just entered the collection: queue their pictures (the printing the panel shows)."""
        if not (self.app.cfg.get("auto_update") or {}).get("new_card_images", True):
            return
        for n in names:
            e = self.app.lib.by_name(n)
            if e and not (self.app.images.dir / f"{e['id']}_0.jpg").is_file():
                self.new_ids.add(int(e["id"]))
        if self.new_ids:
            self.submit(["images:new"])

    def auto_formats(self) -> list[str]:
        cfg = self.app.cfg.get("auto_update") or {}
        return [f for f in cfg.get("meta", []) if f in FORMATS]

    # ── jobs ─────────────────────────────────────────────────────────────────
    @staticmethod
    def label(job: str) -> str:
        kind, _, arg = job.partition(":")
        if job == "17lands:install":
            return "the 17lands client"
        return {"meta": f"{arg} meta decks", "ratings": f"17lands {arg} ratings", "collection": "collection from Arena",
                "images": {"owned": "images of cards you own", "meta": "images of meta deck cards",
                           "new": "images of your new cards",
                           "decks": "images of your decks' cards"}.get(arg, "images")}[kind]

    def run(self, job: str) -> str:
        kind, _, arg = job.partition(":")
        if kind == "meta":
            meta = self.app.meta
            meta.refresh(arg, force=True)
            while arg in meta._busy and not self.app.stop.is_set():
                self.current["note"] = meta._busy.get(arg)
                m = re.search(r"(\d+) of (\d+)", meta._busy.get(arg) or "")
                if m:
                    self.current["done"], self.current["total"] = int(m.group(1)), int(m.group(2))
                self.publish()
                time.sleep(1)
            err = meta._errors.get(arg)
            if err:
                raise RuntimeError(err)
            return f"{len((self.app.store.get(f'meta:{arg}') or {}).get('decks', []))} archetypes"
        if kind == "ratings":
            r = self.app.ratings
            r.refresh(arg)
            while arg.upper() in r._building and not self.app.stop.is_set():
                time.sleep(1)
            return r.status(arg)
        if kind == "collection":
            return self.app.read_collection_now()
        if job == "17lands:install":
            from . import seventeen
            return seventeen.install()
        if kind == "images":
            return self._images(self._image_ids(arg))
        raise ValueError(job)

    def _image_ids(self, which: str) -> list[int]:
        lib, app = self.app.lib, self.app
        ids: list[int] = []
        if which == "new":
            ids, self.new_ids = list(self.new_ids), set()
        elif which == "owned":
            app.coll.refresh()
            ids = [e["id"] for e in lib.index() if app.coll.available and app.coll.owned(e["name"])]
        elif which == "meta":
            for fmt in FORMATS:
                for d in (app.store.get(f"meta:{fmt}") or {}).get("decks", []):
                    if d.get("list"):
                        p = lib.parse(d["list"])
                        ids += [g for g, _ in p["main"] + p["side"]]
        elif which == "decks":
            import json
            for r in app.store.q("select main, side, command from decks where deleted=0"):
                for col in r:
                    ids += json.loads(col or "[]")
        seen, out = set(), []
        for g in ids:
            if g not in seen:
                seen.add(g)
                out.append(int(g))
        return out

    def _images(self, ids: list[int]) -> str:
        img = self.app.images
        todo = [g for g in ids if not (img.dir / f"{g}_0.jpg").is_file()]
        self.current.update(total=len(todo), done=0)
        got, done, lock = 0, 0, threading.Lock()

        def one(g: int) -> None:
            nonlocal got, done
            if self.cancel.is_set() or self.app.stop.is_set():
                return
            ok = False
            try:
                if img.path(g):  # the Scryfall lookup inside is serialized and spaced 110 ms apart
                    ok = True
                    for face in range(1, img.faces(g)):
                        img.path(g, face)
            except Exception:
                pass
            with lock:
                got += ok
                done += 1
                self.current["done"] = done
                if done % 10 == 0:
                    self.publish()
        # Overlap the image downloads (cards.scryfall.io) while lookups stay one at a time.
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="img") as ex:
            list(ex.map(one, todo))
        img.save()
        stopped = " (stopped)" if self.cancel.is_set() else ""
        return f"{got} new of {len(ids)} cards ({len(ids) - len(todo)} were already cached){stopped}"

    # ── view ─────────────────────────────────────────────────────────────────
    def view(self) -> dict:
        app = self.app
        fmts = []
        for f in FORMATS:
            d = app.store.get(f"meta:{f}") or {}
            fmts.append({"format": f, "fetched": d.get("fetched"), "decks": len(d.get("decks", [])),
                         "busy": app.meta._busy.get(f), "error": app.meta._errors.get(f)})
        sets = []
        cached = sorted(p.stem.split("_", 1)[1] for p in ratings_path("X").parent.glob("ratings_*.json"))
        latest = self._latest_sets()
        for s in sorted(set(cached) | set(latest), key=lambda s: (s not in latest, s)):
            p = ratings_path(s)
            if p.is_file():
                app.ratings.get(s)  # load from disk so the status can describe it
            sets.append({"set": s, "cached": p.is_file(), "at": p.stat().st_mtime if p.is_file() else None,
                         "status": app.ratings.status(s) if p.is_file() or s in app.ratings._building else "not downloaded"})
        img_dir = app.images.dir
        files = list(img_dir.glob("*_0.jpg"))
        size = sum(f.stat().st_size for f in img_dir.glob("*.jpg"))
        coll = app.store.get("collection") or {}
        return {"current": self.current, "queue": list(self.queue), "last": self.last,
                "auto_meta": self.auto_formats(), "meta": fmts, "ratings": sets,
                "auto_new_images": (app.cfg.get("auto_update") or {}).get("new_card_images", True),
                "images": {"cards": len(files), "mb": round(size / 1e6)},
                "collection": {"read_at": coll.get("ts"), "cards": len(coll.get("cards") or {}),
                               "source": app.coll.source, "note": app.coll_note, "memory": app.cfg.get("read_memory", True)}}

    def _latest_sets(self) -> list[str]:
        """The newest sets in Standard: the ones current drafts and Sealed are likely to use."""
        fm = (self.app.store.get("formats") or {}).get("Standard") or {}
        sets = [s for s in fm.get("sets") or [] if self.app.db.set_cards(s)]
        return sets[-3:]

    def publish(self) -> None:
        try:
            self.app.hub.publish("downloads", {"current": self.current, "queue": list(self.queue)})
        except Exception:
            pass
