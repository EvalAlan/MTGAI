"""Your decks: lists, curve, colors, record, per-card performance, legality and what's missing."""
from __future__ import annotations

from collections import Counter

from .cards import CardDB
from .collection import Collection, curve, legal
from .loc import ClientLoc
from .stats import Stats, color_name, rec
from .store import Store, jload

FORMAT_ALIASES = {"Standard": "Standard", "Alchemy": "Alchemy", "Historic": "Historic", "Explorer": "Explorer",
                  "Timeless": "Timeless", "Brawl": "Brawl", "HistoricBrawl": "HistoricBrawlRanked", "Draft": None,
                  "Sealed": None}


class Decks:
    def __init__(self, store: Store, db: CardDB, loc: ClientLoc, stats: Stats, coll: Collection):
        self.s, self.db, self.loc, self.stats, self.coll = store, db, loc, stats, coll

    def fmt(self, name: str | None) -> dict | None:
        formats = self.s.get("formats") or {}
        key = FORMAT_ALIASES.get(name or "", name)
        return formats.get(key) if key else None

    def listing(self) -> list[dict]:
        rows = self.s.q("select * from decks where deleted=0 and main is not null")
        played = {}
        for m in self.stats.match_rows():
            if m["deck_id"] and m["won"] is not None:
                p = played.setdefault(m["deck_id"], [0, 0, ""])
                p[0 if m["won"] else 1] += 1
                p[2] = max(p[2], m["start"] or "")
        out = []
        for r in rows:
            main = jload(r["main"], [])
            if not main:
                continue
            w, l, last = played.get(r["deck_id"], (0, 0, ""))
            name = self.loc.deck_name(r["name"])
            out.append({"id": r["deck_id"], "name": name, "format": r["format"], "colors": self.stats.colors(main),
                        "cards": len(main), "precon": (r["name"] or "").startswith("?=?Loc/"), **rec(w, l),
                        "last_played": last or (r["last_played"] if r["last_played"] and r["last_played"][:4] > "2000" else ""),
                        "tile": r["tile"]})
        return sorted(out, key=lambda d: (d["last_played"] or "", d["n"]), reverse=True)

    def _grouped(self, gids: list[int]) -> list[tuple[str, int]]:
        c = Counter(self.db.card(g)["name"] for g in gids)
        order = {self.db.card(g)["name"]: (("Land" in self.db.card(g)["type"]), self.db.card(g)["cmc"]) for g in gids}
        return sorted(c.items(), key=lambda kv: (order[kv[0]], kv[0]))

    def detail(self, deck_id: str) -> dict | None:
        r = self.s.one("select * from decks where deck_id=?", (deck_id,))
        if not r:
            return None
        main, side = jload(r["main"], []), jload(r["side"], [])
        cmd = jload(r["command"], [])
        name = self.loc.deck_name(r["name"])
        ms = [m for m in self.stats.deck_matches(deck_id) if m["won"] is not None]
        games = [g for m in ms for g in m["games"] if g["won"] is not None]
        gr = lambda f: rec(sum(1 for g in games if f(g) and g["won"]), sum(1 for g in games if f(g) and not g["won"]))
        opp_cols = self.stats._group(ms, lambda m: color_name(m["opp_colors"]) if m["opp_colors"] else "unknown")
        faced = Counter(c for m in ms for c in m["opp_cards"])
        fmt = self.fmt(r["format"])
        self.coll.refresh()
        missing = self.coll.missing(main + side) if self.coll.available else None
        cards = []
        for nm, n in self._grouped(main):
            g = next(x for x in main if self.db.card(x)["name"] == nm)
            c = self.db.card(g)
            cards.append({"id": g, "name": nm, "n": n, "cost": c["cost"], "type": c["type"], "rarity": c["rarity"],
                          "cmc": c["cmc"], "owned": self.coll.owned(nm) if self.coll.available else None})
        versions = [{"ts": v["ts"], "hash": v["hash"]} for v in
                    self.s.q("select ts, hash from deck_versions where deck_id=? order by ts desc", (deck_id,))]
        return {
            "id": deck_id, "name": name, "format": r["format"], "colors": self.stats.colors(main), "tile": r["tile"],
            "cards": cards, "side": self._grouped(side), "ids": {self.db.card(g)["name"]: g for g in main + side + cmd}, "command": [self.db.card(g)["name"] for g in cmd],
            "list": self._grouped(main), "curve": curve(self.db, main),
            "record": rec(sum(m["won"] for m in ms), sum(not m["won"] for m in ms)),
            "on_play": gr(lambda g: g["on_play"] is True), "on_draw": gr(lambda g: g["on_play"] is False),
            "opponents": opp_cols, "common_opp_cards": [c for c, _ in faced.most_common(30)],
            "perf": self.stats.card_performance(deck_id, main) if ms else [],
            "matches": ms[:30], "missing": missing, "illegal": legal(self.db, main + side, fmt) if fmt else [],
            "versions": versions[:20], "history": self.version_history(deck_id), "collection": self.coll.source,
        }

    def version_history(self, deck_id: str) -> list[dict]:
        """Each list you played this deck with (from the decklist saved with every match), oldest first: when, your
        record with it, and what changed from the list before. Empty until the deck has been played with two lists."""
        rows = self.s.q("select deck_cards, start, won from matches where deck_id=? and deck_cards is not null "
                        "order by start", (deck_id,))
        vers: list[dict] = []
        for r in rows:
            key = tuple(sorted(jload(r["deck_cards"], [])))
            if not key:
                continue
            if not vers or vers[-1]["key"] != key:
                vers.append({"key": key, "first": r["start"], "last": r["start"], "w": 0, "l": 0})
            v = vers[-1]
            v["last"] = r["start"]
            if r["won"] is not None:
                v["w" if r["won"] else "l"] += 1
        if len(vers) < 2:
            return []
        out = []
        for i, v in enumerate(vers):
            cur = Counter(self.db.card(g)["name"] for g in v["key"])
            prev = Counter(self.db.card(g)["name"] for g in vers[i - 1]["key"]) if i else Counter()
            out.append({"first": v["first"], "last": v["last"], **rec(v["w"], v["l"]), "cards": sum(cur.values()),
                        "added": sorted((cur - prev).items()) if i else [], "removed": sorted((prev - cur).items()) if i else []})
        return out[::-1]

    def review_context(self, deck_id: str) -> dict | None:
        d = self.detail(deck_id)
        if not d:
            return None
        rec_s = lambda x: f"{x['w']}-{x['l']}" + (f" ({x['wr']}%)" if x["wr"] is not None else "")
        out = {**d, "record": rec_s(d["record"]), "on_play": rec_s(d["on_play"]), "on_draw": rec_s(d["on_draw"])}
        inv = self.s.one("select wc_c, wc_u, wc_r, wc_m from inventory order by ts desc limit 1")
        if inv:
            out["wildcards"] = {"common": inv[0], "uncommon": inv[1], "rare": inv[2], "mythic": inv[3]}
        fmt = self.fmt(d["format"])
        if self.coll.available and fmt:
            in_deck = {n for n, _ in d["list"]}
            opts = [c for c in self.coll.owned_in(fmt["sets"], "RM", d["colors"] or None)
                    if c["name"] not in in_deck and "Basic" not in c["type"]]
            seen = set()
            out["owned_options"] = []
            for c in opts:
                if c["name"] not in seen:
                    seen.add(c["name"])
                    out["owned_options"].append(f"{c['name']} {c['cost']} x{c['owned']}")
        return out
