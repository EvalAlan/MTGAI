"""Every Arena card in one searchable index, the card inspector, and the deck builder
(saved decks, Arena-format import and export)."""
from __future__ import annotations

import re
import threading
import time
import uuid
from collections import Counter, defaultdict

from .cards import CardDB, norm
from .collection import BASIC_NAMES, Collection, curve, legal
from .store import Store, jdump, jload, now_iso

MAIN_FORMATS = [("Standard", "Standard"), ("Alchemy", "Alchemy"), ("Explorer", "Explorer"), ("Historic", "Historic"),
                ("Timeless", "Timeless"), ("Brawl", "Brawl"), ("HistoricBrawlRanked", "Historic Brawl"),
                ("Limited", "Limited (draft/sealed)")]
TYPES = ("Creature", "Planeswalker", "Battle", "Instant", "Sorcery", "Enchantment", "Artifact", "Land")
LINE = re.compile(r"^\s*(\d+)\s*x?\s+(.+?)(?:\s+\(([A-Za-z0-9_]+)\)(?:\s+(\S+))?)?\s*$")
SECTIONS = {"deck": "main", "main": "main", "maindeck": "main", "sideboard": "side", "side": "side",
            "commander": "command", "companion": "side", "about": None}

SCHEMA = """
create table if not exists builder_decks (
  id text primary key, name text, format text, main text, side text, command text, notes text,
  source text, updated text);
"""


class Library:
    def __init__(self, store: Store, db: CardDB, coll: Collection, stats=None):
        self.s, self.db, self.coll, self.stats = store, db, coll, stats
        with self.s.lock:
            self.s.con.executescript(SCHEMA)
        self._idx: list[dict] | None = None
        self._by_name: dict[str, dict] = {}
        self._lock = threading.Lock()

    # ── index ────────────────────────────────────────────────────────────────
    def index(self) -> list[dict]:
        with self._lock:
            if self._idx is None:
                self._build()
            return self._idx

    def _build(self) -> None:
        t = time.time()
        rows = self.db.q("select GrpId, ExpansionCode, CollectorNumber, TitleId, ColorIdentity, IsDigitalOnly, "
                         "IsRebalanced from Cards where IsToken=0 and IsPrimaryCard=1 order by GrpId")
        by: dict[str, dict] = {}
        for gid, exp, num, title, ident, digital, _reb in rows:
            c = self.db.card(gid)
            if not c["name"] or c["name"].startswith("card #"):
                continue
            n = norm(c["name"])
            e = by.get(n)
            if e is None:
                e = by[n] = {**{k: c[k] for k in ("name", "cost", "cmc", "type", "text", "colors", "rarity", "pt")},
                             "id": gid, "set": exp or "", "num": num or "", "title": title, "sets": set(),
                             "ident": "".join({"1": "W", "2": "U", "3": "B", "4": "R", "5": "G"}.get(x, "")
                                              for x in (ident or "").split(",") if x),
                             "faces": [f["name"] for f in c.get("faces") or []], "printings": []}
                e["kind"] = next((ty for ty in TYPES if ty in c["type"]), "Other")
                e["search"] = " ".join([c["name"], c["type"], c["text"]] + [f["name"] + " " + f["text"] for f in
                                                                           c.get("faces") or []]).lower()
            elif exp:
                e.update(id=gid, set=exp, num=num or "")  # newest printing wins (its image and export line)
            if exp:
                e["sets"].add(exp)
                e["printings"].append(gid)
        self._idx = sorted(by.values(), key=lambda x: (x["cmc"], x["name"]))
        self._by_name = by
        import logging
        logging.getLogger("mtgai.library").info("card index: %d cards in %.1fs", len(self._idx), time.time() - t)

    def by_name(self, name: str) -> dict | None:
        self.index()
        return self._by_name.get(norm(name))

    def fmt(self, key: str | None) -> dict | None:
        return (self.s.get("formats") or {}).get(key) if key else None

    @staticmethod
    def is_legal(e: dict, fm: dict | None) -> bool:
        if not fm:
            return True
        return bool(e["sets"] & set(fm.get("sets") or [])) and e["title"] not in set(fm.get("banned") or [])

    @staticmethod
    def identity(e: dict) -> set:
        """Color identity: the card's colors plus every colored mana symbol in its cost and rules text."""
        out = set(e.get("colors") or "")
        for sym in re.findall(r"\{([^}]*)\}", (e.get("cost") or "") + " " + (e.get("text") or "")):
            out |= set(sym) & set("WUBRG")
        return out

    def commanders(self, fmt_key: str, limit: int = 40, meta: dict[str, float] | None = None) -> list[dict]:
        """Owned legendary creatures/planeswalkers legal as Brawl commanders. Ranked: commanders in the current meta
        lists first (by share), then by how many of your rares/mythics fit their colors, then total cards that fit
        (raw depth alone always favors five-color commanders)."""
        meta = meta or {}
        self.coll.refresh()
        if not self.coll.available:
            return []
        fm = self.fmt(fmt_key)
        owned = [(self.identity(e), e) for e in self.index() if self.is_legal(e, fm) and self.coll.owned(e["name"])
                 and norm(e["name"]) not in BASIC_NAMES]
        out = []
        for ident, e in owned:
            if "Legendary" not in e["type"] or not ("Creature" in e["type"] or "Planeswalker" in e["type"]):
                continue
            fit = [x for i, x in owned if i <= ident and x is not e]
            out.append({"name": e["name"], "id": e["id"], "colors": "".join(c for c in "WUBRG" if c in ident),
                        "rarity": e["rarity"], "depth": sum(1 for x in fit if x["kind"] != "Land"),
                        "rares": sum(1 for x in fit if x["kind"] != "Land" and x["rarity"] in "RM"),
                        "lands": sum(1 for x in fit if x["kind"] == "Land"), "meta": meta.get(e["name"])})
        out.sort(key=lambda c: (-(c["meta"] or 0), -c["rares"], -c["depth"], c["name"]))
        return out[:limit]

    def owned(self, name: str) -> int | None:
        return self.coll.owned(name) if self.coll.available else None

    # ── search ───────────────────────────────────────────────────────────────
    def search(self, p: dict) -> dict:
        self.coll.refresh()
        words = [w for w in (p.get("q") or "").lower().split() if w]
        cols = set((p.get("colors") or "").upper()) & set("WUBRGC")
        mode = p.get("mode") or "within"
        fm = self.fmt(p.get("fmt"))
        fsets, fban = (set(fm.get("sets") or []), set(fm.get("banned") or [])) if fm else (None, None)
        kind, rar, cset = p.get("type") or "", (p.get("rarity") or "").upper(), (p.get("set") or "").upper()
        cmc = p.get("cmc")
        owned_only = p.get("owned") == "1"
        out = []
        for e in self.index():
            if fsets is not None and (not (e["sets"] & fsets) or e["title"] in fban):
                continue
            if kind and e["kind"] != kind and not (kind == "Creature" and "Creature" in e["type"]):
                continue
            if rar and e["rarity"] not in rar:
                continue
            if cset and cset not in e["sets"]:
                continue
            if cmc not in (None, ""):
                k = int(cmc)
                if (e["cmc"] if e["kind"] != "Land" else -1) != k and not (k == 7 and e["cmc"] >= 7):
                    continue
            if cols:
                cc = set(e["colors"]) or {"C"}
                if mode == "within" and not cc <= cols | {"C"}:
                    continue
                if mode == "any" and not cc & cols:
                    continue
                if mode == "exact" and cc != cols:
                    continue
            if words and not all(w in e["search"] for w in words):
                continue
            n = self.coll.by_name.get(norm(e["name"]), 0) if self.coll.available else None
            if owned_only and not n and norm(e["name"]) not in BASIC_NAMES:
                continue
            if p.get("owned") == "0" and (n or not self.coll.available or norm(e["name"]) in BASIC_NAMES):
                continue
            out.append((e, n))
        sort = p.get("sort") or "cmc"
        if sort == "cmc":
            out.sort(key=lambda x: (x[0]["kind"] == "Land", x[0]["cmc"], x[0]["name"]))
        elif sort == "name":
            out.sort(key=lambda x: x[0]["name"])
        elif sort == "owned":
            out.sort(key=lambda x: (-(x[1] or 0), x[0]["cmc"], x[0]["name"]))
        elif sort == "rarity":
            out.sort(key=lambda x: ("MRUCL".find(x[0]["rarity"]), x[0]["cmc"], x[0]["name"]))
        off, lim = int(p.get("offset") or 0), min(200, int(p.get("limit") or 60))
        return {"total": len(out), "offset": off, "collection": self.coll.available,
                "cards": [self.brief(e, n) for e, n in out[off:off + lim]]}

    @staticmethod
    def brief(e: dict, n: int | None = None) -> dict:
        return {"id": e["id"], "name": e["name"], "cost": e["cost"], "cmc": e["cmc"], "type": e["type"],
                "kind": e["kind"], "colors": e["colors"], "rarity": e["rarity"], "set": e["set"], "pt": e["pt"],
                "owned": None if n is None else (99 if norm(e["name"]) in BASIC_NAMES else min(4, n))}

    def sets(self) -> list[str]:
        fm = self.fmt("Standard") or {}
        std = [x for x in fm.get("sets") or []]
        allsets = Counter(s for e in self.index() for s in e["sets"])
        return std + sorted((s for s in allsets if s not in std and allsets[s] >= 40), reverse=True)

    # ── inspector ────────────────────────────────────────────────────────────
    def _usage(self) -> dict:
        """Per card name: your record in games you drew it, opponents' record when they showed it,
        and which of your decks run it."""
        def build():
            mine, theirs = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
            for r in self.s.q("select my_cards, opp_cards, won from games where won is not null"):
                k = 0 if r["won"] else 1
                for nm in {self.db.card(g)["name"] for g in jload(r["my_cards"], [])}:
                    mine[nm][k] += 1
                for nm in {self.db.card(g)["name"] for g in jload(r["opp_cards"], [])}:
                    theirs[nm][k] += 1
            decks = defaultdict(list)
            for r in self.s.q("select deck_id, name, main, side, command from decks where deleted=0"):
                cnt = Counter(self.db.card(g)["name"] for g in jload(r["main"], []) + jload(r["command"], []))
                for nm, n in cnt.items():
                    decks[nm].append({"id": r["deck_id"], "name": r["name"], "n": n})
            return {"mine": dict(mine), "theirs": dict(theirs), "decks": dict(decks)}
        return self.stats.cached("card_usage", build) if self.stats else build()

    def detail(self, grp: int) -> dict:
        c = self.db.card(grp)
        e = self.by_name(c["name"]) or {}
        self.coll.refresh()
        u = self._usage()
        nm = c["name"]
        rec = lambda wl: {"w": wl[0], "l": wl[1], "n": wl[0] + wl[1],
                          "wr": round(100 * wl[0] / (wl[0] + wl[1]), 1) if wl[0] + wl[1] else None}
        loc = getattr(self.stats, "loc", None)
        decks = [{**d, "name": loc.deck_name(d["name"]) if loc else d["name"]} for d in u["decks"].get(nm, [])]
        legal_in = [{"key": k, "label": label, "legal": self.is_legal(e, self.fmt(k))}
                    for k, label in MAIN_FORMATS if e and self.fmt(k)]
        rating = None
        try:
            from .ratings import rate, ratings_path
            import json
            for s in sorted(e.get("sets") or [c.get("set")], reverse=True):
                if s and ratings_path(s).is_file():
                    r = rate(c, json.loads(ratings_path(s).read_text()))
                    if r:
                        rating = {"set": s, **{k: r.get(k) for k in ("gih_wr", "est", "iwd", "ata", "games")}}
                        break
        except Exception:
            rating = None
        return {**c, "id": grp, "owned": self.owned(nm), "sets": sorted(e.get("sets") or []),
                "printings": e.get("printings", [])[-12:], "num": e.get("num"), "ident": e.get("ident"),
                "legal": legal_in, "decks": decks, "mine": rec(u["mine"].get(nm, [0, 0])),
                "theirs": rec(u["theirs"].get(nm, [0, 0])), "rating": rating}

    # ── deck builder ─────────────────────────────────────────────────────────
    def list_builds(self) -> list[dict]:
        out = []
        for r in self.s.q("select * from builder_decks order by updated desc"):
            main = jload(r["main"], [])
            out.append({"id": r["id"], "name": r["name"], "format": r["format"], "updated": r["updated"],
                        "cards": sum(n for _, n in main), "source": r["source"],
                        "colors": "".join(c for c in "WUBRG" if any(c in self.db.card(g)["colors"] for g, _ in main))})
        return out

    def get_build(self, bid: str) -> dict | None:
        r = self.s.one("select * from builder_decks where id=?", (bid,))
        if not r:
            return None
        return {"id": r["id"], "name": r["name"], "format": r["format"], "main": jload(r["main"], []),
                "side": jload(r["side"], []), "command": jload(r["command"], []), "notes": r["notes"] or "",
                "source": r["source"], "updated": r["updated"]}

    def save_build(self, d: dict) -> dict:
        bid = d.get("id") or uuid.uuid4().hex[:12]
        clean = lambda xs: [[int(g), max(1, min(250, int(n)))] for g, n in xs or [] if int(n) > 0]
        self.s.x("insert into builder_decks (id, name, format, main, side, command, notes, source, updated) "
                 "values (?,?,?,?,?,?,?,?,?) on conflict(id) do update set name=excluded.name, format=excluded.format, "
                 "main=excluded.main, side=excluded.side, command=excluded.command, notes=excluded.notes, "
                 "updated=excluded.updated",
                 (bid, (d.get("name") or "New deck")[:80], d.get("format") or "Standard", jdump(clean(d.get("main"))),
                  jdump(clean(d.get("side"))), jdump(clean(d.get("command"))), (d.get("notes") or "")[:4000],
                  d.get("source") or "builder", now_iso()))
        return self.get_build(bid)

    def delete_build(self, bid: str) -> None:
        self.s.x("delete from builder_decks where id=?", (bid,))

    def from_arena_deck(self, deck_id: str) -> dict | None:
        r = self.s.one("select * from decks where deck_id=?", (deck_id,))
        if not r:
            return None
        pack = lambda gids: [[g, n] for g, n in Counter(gids).items()]
        loc = getattr(self.stats, "loc", None)
        name = loc.deck_name(r["name"]) if loc else r["name"]
        fmt = r["format"] if r["format"] in dict(MAIN_FORMATS) else ("HistoricBrawlRanked" if r["format"] == "HistoricBrawl" else "Standard")
        return {"id": None, "name": f"{name} (copy)", "format": fmt, "main": pack(jload(r["main"], [])),
                "side": pack(jload(r["side"], [])), "command": pack(jload(r["command"], [])), "notes": "",
                "source": "arena"}

    def analyze(self, d: dict) -> dict:
        """Curve, colors, counts, legality, ownership and wildcard cost of a builder deck."""
        self.coll.refresh()
        fm = self.fmt(d.get("format"))
        expand = lambda xs: [int(g) for g, n in xs or [] for _ in range(int(n))]
        main, side, cmd = expand(d.get("main")), expand(d.get("side")), expand(d.get("command"))
        names = Counter(self.db.card(g)["name"] for g in main + side + cmd)
        brawl = "Brawl" in (d.get("format") or "")
        limited = d.get("format") == "Limited"
        limit = 99 if limited else (1 if brawl else 4)
        any_number = lambda n: "any number of cards named" in (self.by_name(n) or {}).get("text", "")
        too_many = [n for n, k in names.items() if k > limit and norm(n) not in BASIC_NAMES and not any_number(n)]
        cards = {}
        for g in set(main + side + cmd):
            c = self.db.card(g)
            cards[str(g)] = {"name": c["name"], "cost": c["cost"], "cmc": c["cmc"], "type": c["type"],
                             "rarity": c["rarity"], "colors": c["colors"], "owned": self.owned(c["name"])}
        off_color = []
        if brawl and cmd:
            ident = set()
            for g in cmd:
                e = self.by_name(self.db.card(g)["name"])
                ident |= self.identity(e) if e else set(self.db.card(g)["colors"])
            for n in sorted({self.db.card(g)["name"] for g in main}):
                e = self.by_name(n)
                if e and not self.identity(e) <= ident:
                    off_color.append(n)
        return {"curve": curve(self.db, main), "count": len(main), "side": len(side), "command": len(cmd),
                "off_color": off_color,
                "illegal": legal(self.db, main + side + cmd, fm) if fm else [],
                "missing": self.coll.missing(main + side + cmd) if self.coll.available else None,
                "too_many": too_many, "cards": cards, "brawl": brawl,
                "size": 40 if limited else (100 if d.get("format") == "HistoricBrawlRanked" else 60)}

    # ── import / export ──────────────────────────────────────────────────────
    def parse(self, text: str) -> dict:
        """Arena-format decklist text -> builder lists. Unknown lines come back in 'unknown'."""
        out = {"main": Counter(), "side": Counter(), "command": Counter()}
        unknown, sec, seen_main, name = [], "main", False, None
        for raw in (text or "").splitlines():
            line = raw.strip()
            if not line:
                if seen_main and sec == "main":
                    sec = "side"
                continue
            if line.lower().startswith("name "):
                name = line[5:].strip()
                continue
            key = line.lower().rstrip(":")
            if key in SECTIONS:
                if SECTIONS[key]:
                    sec = SECTIONS[key]
                continue
            m = LINE.match(line)
            if not m:
                unknown.append(line)
                continue
            n, nm, st, num = int(m.group(1)), m.group(2).strip(), m.group(3), m.group(4)
            g = None
            if st and num:
                r = self.db.q("select GrpId from Cards where ExpansionCode=? and CollectorNumber=? and IsToken=0 "
                              "order by IsPrimaryCard desc limit 1", (st.upper(), num))
                if r and norm(self.db.card(r[0][0])["name"]) == norm(nm):
                    g = r[0][0]
            if g is None:
                e = self.by_name(nm)
                if e is None:
                    (_, c), = self.db.search([nm])
                    e = self.by_name(c["name"]) if c else None
                g = e["id"] if e else None
            if g is None:
                unknown.append(line)
                continue
            out[sec][g] += n
            if sec == "main":
                seen_main = True
        return {"name": name, **{k: [[g, n] for g, n in v.items()] for k, v in out.items()}, "unknown": unknown}

    def export(self, d: dict) -> str:
        def lines(xs):
            rows = []
            for g, n in xs or []:
                c = self.db.card(g)
                r = self.db.q("select ExpansionCode, CollectorNumber from Cards where GrpId=?", (g,))
                tail = f" ({r[0][0]}) {r[0][1]}" if r and r[0][0] and r[0][1] else ""
                rows.append(f"{n} {c['name']}{tail}")
            return rows
        parts = []
        if d.get("command"):
            parts += ["Commander"] + lines(d["command"]) + [""]
        parts += ["Deck"] + lines(d.get("main"))
        if d.get("side"):
            parts += ["", "Sideboard"] + lines(d["side"])
        return "\n".join(parts) + "\n"
