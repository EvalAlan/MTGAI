"""Meta decks: the current top archetypes per Arena format. Standard comes from MTGGoldfish's public metagame
pages (tournament results); Historic, Explorer, Alchemy and Timeless from Aetherhub's Arena metagame pages
(decks from Arena players using its tracker), because MTGGoldfish has few or no recent tournaments for them.
Both sites' robots.txt allow reading for reference. Each sample list is priced in *your* wildcards.

Fetched at most once a day per format, one page every ~1.5 s, and cached in the history database.
Only page URLs are requested; nothing about you is sent."""
from __future__ import annotations

import html
import logging
import math
import re
import threading
import time
import urllib.parse
import urllib.request

from .cards import norm
from .collection import BASIC_NAMES, legal
from .store import Store, now_iso

log = logging.getLogger("mtgai.meta")
SITE = "https://www.mtggoldfish.com"
AH = "https://aetherhub.com"
# Format -> Aetherhub metagame page (best-of-one has the most Arena data; Timeless has one page)
AETHERHUB = {"Historic": "Historic-BO1", "Explorer": "Explorer-BO1", "Alchemy": "Alchemy-BO1", "Timeless": "Timeless",
             "Brawl": "Brawl", "Historic Brawl": "Historic-Brawl"}


def source(fmt: str) -> dict:
    if fmt in AETHERHUB:
        return {"name": "Aetherhub", "url": f"{AH}/Metagame/{AETHERHUB[fmt]}/",
                "note": "Arena games from players using Aetherhub's tracker; one sample list per archetype"}
    return {"name": "MTGGoldfish", "url": f"{SITE}/metagame/{FORMATS.get(fmt, ('standard',))[0]}/full",
            "note": "tournament results; one sample list per archetype"}
UA = "Mozilla/5.0 (X11; Linux x86_64) MTGAI/1.0 (personal deck helper)"
FORMATS = {"Standard": ("standard", "Standard"), "Historic": ("historic", "Historic"),
           "Explorer": ("explorer", "Explorer"), "Alchemy": ("alchemy", "Alchemy"),
           "Timeless": ("timeless", "Timeless"), "Brawl": ("brawl", "Brawl"),
           "Historic Brawl": ("historic_brawl", "HistoricBrawlRanked")}
BRAWL = {"Brawl", "Historic Brawl"}
TOP_N = 30
MAX_AGE = 24 * 3600
COLOR_WORDS = {"white": "W", "blue": "U", "black": "B", "red": "R", "green": "G"}


def event_format(event: str | None) -> str | None:
    """The meta format an Arena event id plays (None for Limited, Brawl and other non-meta queues)."""
    e = (event or "").lower()
    if not e or any(k in e for k in ("draft", "sealed", "jumpstart", "cube", "midweek", "momir", "arena_direct")):
        return None
    if "brawl" in e:
        return "Historic Brawl" if "historic" in e else "Brawl"
    for f in ("Historic", "Explorer", "Alchemy", "Timeless"):
        if f.lower() in e:
            return f
    return "Standard" if any(k in e for k in ("ladder", "play", "standard", "constructed")) else None


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read().decode("utf-8", "replace")


def parse_aetherhub(page: str) -> list[dict]:
    """Deck rows on an Aetherhub /Metagame/<format>/ page: name, deck page, colors, meta share, matches, showcase card.
    Its names are generic ("Mono White" several times), so the showcase card is added to tell them apart."""
    out, seen = [], set()
    for chunk in page.split('<tbody class="ae-tbody-deckrow">')[1:]:
        m = re.search(r'href="(/Metagame/[^/"]+/Deck/([a-z0-9-]+?)-(\d+))"', chunk)
        if not m or m.group(3) in seen:
            continue
        seen.add(m.group(3))
        title = re.search(r'data-title="([^"]*)"', chunk)
        cols = re.search(r'data-color="([a-z]*)"', chunk)
        pct = re.search(r'([\d.]+)% of Metagame', chunk)
        n = re.search(r'(\d[\d,]*) matches', chunk)
        img = re.search(r'data-src="[^"]*/([^/"?]+?)(?:\.\d[0-9a-z]*)?\.jpg', chunk)
        card = urllib.parse.unquote(img.group(1)).strip() if img else ""
        name = html.unescape(title.group(1)).strip() if title else m.group(2).replace("-", " ").title()
        out.append({"id": f"ah-{m.group(3)}", "url": AH + m.group(1), "deck_id": m.group(3),
                    "name": f"{name} ({card})" if card and card.lower() not in name.lower() else name,
                    "colors": "".join(c for c in "WUBRG" if c.lower() in (cols.group(1) if cols else "")),
                    "meta": float(pct.group(1)) if pct else None, "count": int(n.group(1).replace(",", "")) if n else None,
                    "key_cards": [card] if card else []})
    return out


def aetherhub_list(text: str, commander: bool = False) -> str | None:
    """Aetherhub's plain-text deck download ("4 Card Name" lines; the sideboard after a blank line). In Brawl
    that second block is the commander, as in Magic Online's format."""
    blocks = [b.strip() for b in re.split(r"\n\s*\n", (text or "").replace("\r", "")) if b.strip()]
    if not blocks or not re.match(r"\d+\s+\S", blocks[0]):
        return None
    side = [ln for b in blocks[1:] for ln in b.splitlines() if re.match(r"\d+\s+\S", ln)]
    if commander and side:
        return "Commander\n" + "\n".join(side) + "\n\nDeck\n" + blocks[0] + "\n"
    return blocks[0] + ("\n\nSideboard\n" + "\n".join(side) if side else "") + "\n"


def parse_metagame(page: str) -> list[dict]:
    """Archetype tiles on /metagame/<fmt>/full: name, page, colors, meta share, sample size, key cards."""
    out = []
    for chunk in page.split("<div class='archetype-tile' id='")[1:]:
        m = re.search(r"href=\"(/archetype/[^\"#]+)#online\">([^<]+)</a>", chunk)
        if not m:
            continue
        cols = re.search(r"aria-label='colors: ([^']*)'", chunk)
        pct = re.search(r"META%\s*</div>\s*<div class='archetype-tile-statistic-value'>\s*([\d.]+)%\s*"
                        r"<span[^>]*>\s*\((\d+)\)", chunk)
        keys = re.findall(r"<li>([^<]+)</li>", chunk.split("archetype-tile-statistics")[0])
        out.append({"id": m.group(1).rsplit("/", 1)[-1], "url": SITE + m.group(1), "name": html.unescape(m.group(2)).strip(),
                    "colors": "".join(COLOR_WORDS.get(w, "") for w in (cols.group(1).split() if cols else [])),
                    "meta": float(pct.group(1)) if pct else None, "count": int(pct.group(2)) if pct else None,
                    "key_cards": [html.unescape(k).strip() for k in keys][:4]})
    return out


def parse_archetype(page: str) -> str | None:
    """The sample decklist embedded in an archetype page (MTGGoldfish's own "text" export)."""
    m = re.search(r'id="deck_input_deck" value="([^"]*)"', page)
    if not m:
        return None
    text = html.unescape(m.group(1))
    return re.sub(r"(?im)^sideboard\s*$", "\nSideboard", text)


class Meta:
    def __init__(self, store: Store, lib, coll, stats=None, on_update=None):
        self.s, self.lib, self.coll, self.stats = store, lib, coll, stats
        self.on_update = on_update
        self._busy: dict[str, str] = {}  # format -> progress text
        self._errors: dict[str, str] = {}
        self._err_at: dict[str, float] = {}  # format -> last failure; automatic retries wait an hour
        self._lock = threading.Lock()
        self._idx: dict[str, tuple] = {}  # format -> (fetched, index) for identify()

    # ── fetching ─────────────────────────────────────────────────────────────
    def refresh(self, fmt: str, force: bool = False) -> bool:
        """Start a background refresh when the cache is stale (or forced). True if one started."""
        if fmt not in FORMATS:
            return False
        cached = self.s.get(f"meta:{fmt}")
        if not force and cached and time.time() - cached.get("fetched", 0) < MAX_AGE:
            return False
        if not force and time.time() - self._err_at.get(fmt, 0) < 3600:
            return False  # failed recently: don't hammer the site on every page view
        with self._lock:
            if fmt in self._busy:
                return False
            self._busy[fmt] = "starting"
        threading.Thread(target=self._fetch, args=(fmt,), daemon=True, name=f"meta-{fmt}").start()
        return True

    def _fetch(self, fmt: str) -> None:
        slug = FORMATS[fmt][0]
        ah = fmt in AETHERHUB
        try:
            self._busy[fmt] = "reading the metagame page"
            page = _get(source(fmt)["url"])
            arch = parse_aetherhub(page) if ah else parse_metagame(page)
            arch = sorted([a for a in arch if a["meta"] is not None], key=lambda a: -a["meta"])[:TOP_N]
            if not arch:
                page_ok = "ae-tbody" in page or "metagame-list-full" in page
                raise RuntimeError(f"{source(fmt)['name']} lists no recent decks for this format" if page_ok
                                   else "no archetypes found (the page layout may have changed)")
            old = {d["id"]: d for d in (self.s.get(f"meta:{fmt}") or {}).get("decks", [])}
            for i, a in enumerate(arch):
                self._busy[fmt] = f"reading deck {i + 1} of {len(arch)}"
                time.sleep(1.5)
                try:
                    a["list"] = aetherhub_list(_get(f"{AH}/Deck/MtgoDeckExport/{a['deck_id']}"), fmt in BRAWL) if ah \
                        else parse_archetype(_get(a["url"]))
                except OSError as e:
                    log.info("meta %s %s: %s", fmt, a["id"], e)
                    a["list"] = None
                if not a["list"] and a["id"] in old:
                    a["list"] = old[a["id"]].get("list")
            self.s.put(f"meta:{fmt}", {"fetched": time.time(), "at": now_iso(), "decks": arch})
            self._errors.pop(fmt, None)
            self._err_at.pop(fmt, None)
            log.info("meta %s: %d archetypes", fmt, len(arch))
        except Exception as e:
            log.warning("meta %s failed: %s", fmt, e)
            self._errors[fmt] = str(e)
            self._err_at[fmt] = time.time()
        finally:
            self._busy.pop(fmt, None)
            if self.on_update:
                self.on_update(fmt)

    # ── views ────────────────────────────────────────────────────────────────
    def _faced(self) -> list:
        return self.stats.opp_index() if self.stats else []

    def view(self, fmt: str) -> dict:
        fmt = fmt if fmt in FORMATS else "Standard"
        self.refresh(fmt)
        data = self.s.get(f"meta:{fmt}") or {}
        self.coll.refresh()
        inv = self.s.one("select wc_c, wc_u, wc_r, wc_m from inventory order by ts desc limit 1")
        have = dict(zip(("common", "uncommon", "rare", "mythic"), inv)) if inv else {}
        fm = self.lib.fmt(FORMATS[fmt][1])
        faced = self._faced()
        decks = []
        for a in data.get("decks", []):
            d = {k: a[k] for k in ("id", "url", "name", "colors", "meta", "count", "key_cards")}
            if a.get("list"):
                d.update(self.price(a["list"], have, fm))
            d["faced"] = self._faced_record(a, faced)
            decks.append(d)
        return {"format": fmt, "formats": list(FORMATS), "at": data.get("at"), "busy": self._busy.get(fmt),
                "error": self._errors.get(fmt), "wildcards": have, "collection": self.coll.available,
                "source": source(fmt)["url"], "source_name": source(fmt)["name"], "source_note": source(fmt)["note"],
                "decks": decks}

    def price(self, text: str, have: dict, fm: dict | None) -> dict:
        """Owned share, wildcards needed (main deck and with sideboard), craftability and Arena availability."""
        p = self.lib.parse(text)
        expand = lambda xs: [g for g, n in xs for _ in range(n)]
        main, side = expand(p["main"]) + expand(p.get("command") or []), expand(p["side"])
        avail = self.coll.available
        miss_main = self.coll.missing(main) if avail else None
        miss_all = self.coll.missing(main + side) if avail else None
        nonbasic = [g for g in main if norm(self.lib.db.card(g)["name"]) not in BASIC_NAMES]
        owned = 0
        if avail:
            cnt: dict[str, int] = {}
            for g in nonbasic:
                n = self.lib.db.card(g)["name"]
                cnt[n] = cnt.get(n, 0) + 1
            owned = sum(min(k, self.coll.owned(n)) for n, k in cnt.items())

        def short(miss):
            if not miss:
                return {}
            return {k: max(0, v - (have.get(k) or 0)) for k, v in miss["wildcards"].items() if v > (have.get(k) or 0)}
        row = lambda g, n: {"id": g, "n": n, "name": self.lib.db.card(g)["name"], "type": self.lib.db.card(g)["type"],
                            "rarity": self.lib.db.card(g)["rarity"], "cmc": self.lib.db.card(g)["cmc"],
                            "owned": self.coll.owned(self.lib.db.card(g)["name"]) if avail else None}
        out = {"main": [row(g, n) for g, n in p["main"]], "side": [row(g, n) for g, n in p["side"]],
               "command": [row(g, n) for g, n in p.get("command") or []],
               "unknown": p["unknown"], "cards": len(main),
               "owned_pct": round(100 * owned / len(nonbasic)) if avail and nonbasic else None,
               "wc_main": miss_main["wildcards"] if miss_main else None,
               "wc_all": miss_all["wildcards"] if miss_all else None,
               "missing": miss_main["cards"] if miss_main else None,
               "short_main": short(miss_main), "short_all": short(miss_all),
               "illegal": legal(self.lib.db, main + side, fm) if fm else []}
        out["craftable"] = avail and not out["short_main"] and not p["unknown"]
        out["craftable_all"] = avail and not out["short_all"] and not p["unknown"]
        need = out["wc_main"] or {}
        out["wc_rm"] = (need.get("rare") or 0) + (need.get("mythic") or 0)
        out["key_grp"] = self._showcase(p)
        return out

    def _showcase(self, p: dict) -> int | None:
        """The deck's showcase card: its commander, else its most-played rare/mythic non-land."""
        if p.get("command"):
            return p["command"][0][0]
        best = None
        for g, n in p["main"]:
            c = self.lib.db.card(g)
            if "Land" in c["type"]:
                continue
            score = (c["rarity"] in "RM", n, c["cmc"])
            if best is None or score > best[0]:
                best = (score, g)
        return best[1] if best else None

    def _faced_record(self, a: dict, faced: list) -> dict | None:
        """Your record in past games against decks that showed 2+ of this archetype's key cards."""
        if not a.get("list") or not faced:
            return None
        keys = set()
        for line in a["list"].splitlines():
            m = re.match(r"\s*\d+\s+(.+)", line)
            if m and norm(m.group(1)) not in BASIC_NAMES:
                keys.add(m.group(1).strip())
            if line.strip().lower() == "sideboard":
                break
        w = l = 0
        for (f, _ev), names, won in faced:
            if f == "Limited" or won is None:
                continue
            if len(keys & names) >= 3:
                w += won
                l += not won
        return {"w": w, "l": l, "n": w + l} if w + l else None

    # ── opponent deck from the cards they showed ─────────────────────────────
    def _index(self, fmt: str, data: dict) -> dict:
        got = self._idx.get(fmt)
        if got and got[0] == data.get("fetched"):
            return got[1]
        decks = []
        for a in data.get("decks", []):
            if not a.get("list"):
                continue
            p = self.lib.parse(a["list"])
            main = {}
            for g, n in p["main"]:
                c = self.lib.db.card(g)
                main.setdefault(c["name"], {"name": c["name"], "id": g, "n": 0, "land": "Land" in c["type"] and "Creature" not in c["type"],
                                            "cmc": c["cmc"]})["n"] += n
            names = set(main) | {self.lib.db.card(g)["name"] for g, _ in p["side"]}
            names = {n for n in names if norm(n) not in BASIC_NAMES}
            decks.append({"a": a, "main": main, "names": names})
        df: dict[str, int] = {}
        for d in decks:
            for n in d["names"]:
                df[n] = df.get(n, 0) + 1
        idx = {"decks": decks, "idf": {n: math.log(1 + len(decks) / k) for n, k in df.items()}}
        self._idx[fmt] = (data.get("fetched"), idx)
        return idx

    def identify(self, seen_names: list[str], event: str | None) -> dict | None:
        """Which meta archetype the opponent is most likely on, from the cards they've shown."""
        fmt = event_format(event)
        if not fmt:
            return None
        data = self.s.get(f"meta:{fmt}")
        if not data:
            self.refresh(fmt)  # first game in this format: fetch its meta lists in the background
            return None
        idx = self._index(fmt, data)
        seen = {n for n in seen_names if n and norm(n) not in BASIC_NAMES}
        if len(seen) < 2 or not idx["decks"]:
            return None
        scored = []
        for d in idx["decks"]:
            hit = sorted(n for n in seen if n in d["names"])
            scored.append((sum(idx["idf"][n] for n in hit), hit, d))
        scored.sort(key=lambda x: -x[0])
        score, hit, d = scored[0]
        if len(hit) < 2 or len(hit) / len(seen) < 0.5:
            return None
        second = scored[1][0] if len(scored) > 1 else 0
        a = d["a"]
        expect = sorted((c for c in d["main"].values() if c["name"] not in seen and norm(c["name"]) not in BASIC_NAMES),
                        key=lambda c: (c["land"], -c["n"], c["cmc"]))
        return {"format": fmt, "id": a["id"], "name": a["name"], "colors": a.get("colors"), "meta": a.get("meta"),
                "url": a.get("url"), "matched": hit, "shown": len(seen),
                "confidence": "high" if score >= 1.5 * second and len(hit) >= 3 else "medium",
                "alternatives": [x[2]["a"]["name"] for x in scored[1:3] if x[0] >= 0.6 * score and x[0] > 0],
                "expect": expect[:16], "record": self._faced_record(a, self._faced())}

    def commander_share(self, fmt_key: str) -> dict[str, float]:
        """Commander name -> meta share from the cached Brawl lists for an Arena format key (e.g. HistoricBrawlRanked)."""
        fmt = next((k for k, v in FORMATS.items() if v[1] == fmt_key and k in BRAWL), None)
        out: dict[str, float] = {}
        for a in (self.s.get(f"meta:{fmt}") or {}).get("decks", []) if fmt else []:
            m = re.search(r"(?im)^commander\s*\n\s*\d+\s+(.+)$", a.get("list") or "")
            if m and a.get("meta") is not None:
                n = m.group(1).strip()
                out[n] = round(out.get(n, 0) + a["meta"], 2)
        return out

    def deck(self, fmt: str, deck_id: str) -> dict | None:
        data = self.s.get(f"meta:{fmt}") or {}
        a = next((d for d in data.get("decks", []) if d["id"] == deck_id), None)
        if not a or not a.get("list"):
            return None
        p = self.lib.parse(a["list"])
        return {"id": None, "name": a["name"], "format": FORMATS.get(fmt, ("", "Standard"))[1], "main": p["main"],
                "side": p["side"], "command": p.get("command") or [], "notes": f"From {a['url']}", "source": "meta"}
