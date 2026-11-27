"""Card images. Arena's own art is locked in Unity bundles, so images come from Scryfall's public API
(by Arena id, then by name), fetched once and cached in ~/.cache/mtgai/images. Only card ids and names
are sent. Scryfall asks for <= 10 requests/s and a descriptive User-Agent."""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .cards import CardDB

log = logging.getLogger("mtgai.images")
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "mtgai" / "images"
API = "https://api.scryfall.com"
HEADERS = {"User-Agent": "MTGAI/1.0 (local deck tool)", "Accept": "application/json"}
MISS_TTL = 3 * 86400


class Images:
    def __init__(self, db: CardDB, cache: Path = CACHE):
        self.db, self.dir = db, cache
        self.dir.mkdir(parents=True, exist_ok=True)
        self.meta_path = self.dir / "index.json"
        try:
            self.meta: dict[str, dict] = json.loads(self.meta_path.read_text())
        except (OSError, ValueError):
            self.meta = {}
        self._api_lock = threading.Lock()
        self._meta_lock = threading.Lock()
        self._dl = threading.Semaphore(6)
        self._key_locks: dict[str, threading.Lock] = {}
        self._last_api = 0.0
        self._dirty = 0

    # ── Scryfall lookups ─────────────────────────────────────────────────────
    def _api(self, path: str) -> dict | None:
        with self._api_lock:  # one at a time, >= 110 ms apart
            wait = self._last_api + 0.11 - time.time()
            if wait > 0:
                time.sleep(wait)
            try:
                req = urllib.request.Request(API + path, headers=HEADERS)
                with urllib.request.urlopen(req, timeout=10) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(1)
                return None
            except (OSError, ValueError):
                return None
            finally:
                self._last_api = time.time()

    @staticmethod
    def _urls(card: dict) -> list[str]:
        if card.get("image_uris"):
            return [card["image_uris"]["normal"]]
        return [f["image_uris"]["normal"] for f in card.get("card_faces") or [] if f.get("image_uris")]

    def _resolve(self, grp: int) -> dict:
        c = self.db.card(grp)
        name = c["name"].split(" // ")[0]
        if name.startswith("A-"):
            name = name[2:]
        tries = [f"/cards/arena/{grp}"]
        if name and not name.startswith("card #"):
            q = urllib.parse.quote(name)
            if c.get("set"):
                tries.append(f"/cards/named?exact={q}&set={c['set'].lower()}")
            tries.append(f"/cards/named?exact={q}")
            tries.append(f"/cards/named?fuzzy={q}")
        for t in tries:
            d = self._api(t)
            if d and d.get("object") == "card":
                urls = self._urls(d)
                if urls:
                    return {"urls": urls, "scryfall": d.get("scryfall_uri"), "name": d.get("name"),
                            "set": d.get("set"), "ts": time.time()}
        return {"urls": [], "ts": time.time()}

    def info(self, grp: int) -> dict:
        key = str(grp)
        m = self.meta.get(key)
        if m and (m["urls"] or time.time() - m["ts"] < MISS_TTL):
            return m
        with self._meta_lock:
            lk = self._key_locks.setdefault(key, threading.Lock())
        with lk:
            m = self.meta.get(key)
            if m and (m["urls"] or time.time() - m["ts"] < MISS_TTL):
                return m
            m = self._resolve(grp)
            with self._meta_lock:
                self.meta[key] = m
                self._dirty += 1
                if self._dirty >= 10 or not m["urls"]:
                    self.save()
            return m

    def save(self) -> None:
        try:
            tmp = self.meta_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.meta))
            tmp.replace(self.meta_path)
            self._dirty = 0
        except OSError as e:
            log.warning("image index save failed: %s", e)

    # ── files ────────────────────────────────────────────────────────────────
    def path(self, grp: int, face: int = 0) -> Path | None:
        """Local JPEG for a card face, downloading it the first time. None when there's no image."""
        f = self.dir / f"{grp}_{face}.jpg"
        if f.is_file() and f.stat().st_size > 0:
            return f
        m = self.info(grp)
        if not m["urls"]:
            return None
        url = m["urls"][min(face, len(m["urls"]) - 1)]
        with self._dl:
            if f.is_file() and f.stat().st_size > 0:
                return f
            try:
                req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"]})
                with urllib.request.urlopen(req, timeout=15) as r:
                    data = r.read()
            except OSError as e:
                log.info("image %s failed: %s", grp, e)
                return None
            tmp = f.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(f)
        return f

    def faces(self, grp: int) -> int:
        return max(1, len(self.info(grp)["urls"]))
