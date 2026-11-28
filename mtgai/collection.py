"""Your card collection. Arena doesn't write it to Player.log any more, so it comes from the newest
snapshot Scry 2 read from the game's memory (read-only). Without Scry 2 the collection views are
limited to the cards in your decks."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path

from .cards import CardDB, norm
from .odds import mana_advice

SCRY_DB = Path(os.path.expanduser("~/.local/share/scry_2/scry_2.db"))
MYTHIC_RATE = 1 / 7.4  # share of Arena pack rare slots that are mythic
RARITY_WC = {"C": "common", "U": "uncommon", "R": "rare", "M": "mythic"}
BASIC_NAMES = {"plains", "island", "swamp", "mountain", "forest", "wastes"}


class Collection:
    def __init__(self, db: CardDB, path: Path = SCRY_DB, store=None):
        self.db, self.path, self.store = db, path, store
        self.cards: dict[int, int] = {}
        self.by_name: Counter = Counter()
        self.meta: dict = {}
        self.loaded_at = 0.0
        self.source = None
        self.mem_checked = ""  # when the live memory read last confirmed the stored collection

    def _set(self, cards: dict[int, int], meta: dict, source: str) -> None:
        self.cards = cards
        self.by_name = Counter()
        for gid, n in cards.items():
            self.by_name[norm(self.db.card(gid)["name"])] += n
        self.meta = meta
        self.source = source

    def refresh(self, max_age: float = 300) -> None:
        if time.time() - self.loaded_at < max_age:
            return
        self.loaded_at = time.time()
        own = self.store.get("collection") if self.store is not None else None
        scry_ts = self._scry_ts()
        own_ts = max(own.get("ts", "") if own else "", self.mem_checked)
        if own and own.get("cards") and (not scry_ts or own_ts >= scry_ts[:19]):
            cards = {int(k): int(v) for k, v in own["cards"].items()}
            self._set(cards, {"ts": own_ts + "Z", "unique": len(cards), "copies": sum(cards.values())},
                      "read from Arena's memory")
            return
        self._load_scry()

    def _scry_ts(self) -> str | None:
        if not self.path.is_file():
            return None
        try:
            con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=5)
            r = con.execute("select max(snapshot_ts) from collection_snapshots").fetchone()
            con.close()
            return r[0] if r else None
        except sqlite3.Error:
            return None

    def _load_scry(self) -> None:
        if not self.path.is_file():
            return
        try:
            import compression.zstd as zstd
        except ImportError:
            return
        try:
            con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=5)
            r = con.execute("select cards_json, snapshot_ts, card_count, total_copies, wildcards_common, "
                            "wildcards_uncommon, wildcards_rare, wildcards_mythic, gold, gems, vault_progress, "
                            "mastery_tier, mastery_xp_in_tier, mastery_orbs, mastery_season_name, "
                            "mastery_season_ends_at, boosters_json from collection_snapshots "
                            "order by id desc limit 1").fetchone()
            con.close()
        except sqlite3.Error:
            return
        if not r:
            return
        blob = r[0]
        raw = zstd.decompress(blob).decode() if isinstance(blob, bytes) else blob
        cards = {int(x["arena_id"]): int(x["count"]) for x in json.loads(raw)}
        self._set(cards, {"ts": r[1], "unique": r[2], "copies": r[3], "mastery_tier": r[11], "mastery_xp": r[12],
                          "mastery_orbs": r[13], "mastery_season": r[14], "mastery_ends": r[15]}, "Scry 2 snapshot")

    @property
    def available(self) -> bool:
        return bool(self.cards)

    def owned(self, name: str) -> int:
        n = norm(name)
        if n in BASIC_NAMES:
            return 99
        return min(4, self.by_name.get(n, 0))

    def missing(self, gids: list[int]) -> dict:
        """Cards a decklist needs that you don't own, and the wildcards to craft them."""
        need = Counter(norm(self.db.card(g)["name"]) for g in gids)
        rarity = {norm(self.db.card(g)["name"]): self.craft_rarity(g) for g in gids}
        label = {norm(self.db.card(g)["name"]): self.db.card(g)["name"] for g in gids}
        out, wc = [], Counter()
        for n, k in need.items():
            if n in BASIC_NAMES:
                continue
            have = min(4, self.by_name.get(n, 0))
            short = max(0, min(k, 4) - have)
            if short:
                out.append({"name": label[n], "need": short, "rarity": rarity[n]})
                wc[RARITY_WC.get(rarity[n], "other")] += short
        return {"cards": sorted(out, key=lambda x: "MRUC".find(x["rarity"])), "wildcards": dict(wc)}

    def craft_rarity(self, gid: int) -> str:
        """The rarity a card is crafted at. Some special printings (e.g. reprinted lands) carry the basic-land
        rarity, so fall back to the lowest real rarity among the card's printings."""
        r = self.db.card(gid)["rarity"]
        if r in "CURM":
            return r
        rows = self.db.q("select min(Rarity) from Cards where TitleId=(select TitleId from Cards where GrpId=?) "
                         "and Rarity between 2 and 5", (gid,))
        return {2: "C", 3: "U", 4: "R", 5: "M"}.get(rows[0][0] if rows else None, r)

    def set_completion(self, sets: list[str]) -> list[dict]:
        out = []
        for code in sets:
            cards = self.db.set_cards(code)
            if not cards:
                continue
            row = {"set": code, "by_rarity": {}}
            for rar in "CURM":
                rc = [c for c in cards if c["rarity"] == rar]
                if not rc:
                    continue
                have = sum(min(4, self.by_name.get(norm(c["name"]), 0)) for c in rc)
                row["by_rarity"][rar] = {"have": have, "total": 4 * len(rc), "unique": len(rc),
                                         "owned_any": sum(1 for c in rc if self.by_name.get(norm(c["name"]), 0))}
            out.append(row)
        return out

    def pack_value(self, sets: list[str], wanted: dict[str, int]) -> list[dict]:
        """Per set: the rares/mythics your decks still need, and the chance one pack's rare slot is one of them.
        Arena packs have duplicate protection, so the slot only draws among cards you don't have 4 of yet."""
        out = []
        for code in sets:
            cards = self.db.set_cards(code)
            row = {"set": code, "need": [], "chance": 0.0}
            slot = {}
            for rar in "RM":
                pool = [c for c in cards if c["rarity"] == rar and self.by_name.get(norm(c["name"]), 0) < 4]
                need = [c for c in pool if wanted.get(norm(c["name"]))]
                slot[rar] = len(need) / len(pool) if pool else 0.0
                row["need"] += [{"name": c["name"], "id": c["id"], "rarity": rar, "copies": wanted[norm(c["name"])]} for c in need]
            if row["need"]:
                row["chance"] = round(100 * ((1 - MYTHIC_RATE) * slot["R"] + MYTHIC_RATE * slot["M"]), 1)
                out.append(row)
        return sorted(out, key=lambda r: -r["chance"])

    def owned_in(self, sets: list[str], rarities: str = "RM", colors: str | None = None) -> list[dict]:
        """Owned cards of the given rarities in these sets (for deck ideas)."""
        out = []
        for code in sets:
            for c in self.db.set_cards(code):
                if c["rarity"] not in rarities:
                    continue
                n = self.by_name.get(norm(c["name"]), 0)
                if n and (colors is None or set(c["colors"]) <= set(colors)):
                    out.append({**c, "owned": min(4, n)})
        return out


def legal(db: CardDB, gids: list[int], fmt: dict | None) -> list[str]:
    """Names of cards that aren't legal in a format (by set list and banned title ids)."""
    if not fmt:
        return []
    sets = set(fmt.get("sets") or [])
    banned = set(fmt.get("banned") or [])
    rows = {}
    bad = []
    for g in set(gids):
        c = db.card(g)
        n = norm(c["name"])
        if n in BASIC_NAMES or n in rows:
            continue
        r = db.q("select c.ExpansionCode, c.TitleId from Cards c where c.TitleId=(select TitleId from Cards where "
                 "GrpId=?) and c.IsToken=0", (g,))
        printed = {x[0] for x in r}
        title = r[0][1] if r else None
        ok = bool(printed & sets) and title not in banned
        rows[n] = ok
        if not ok:
            bad.append(c["name"])
    return sorted(bad)


def curve(db: CardDB, gids: list[int]) -> dict:
    cur = defaultdict(int)
    types = Counter()
    lands = 0
    cols = Counter()
    for g in gids:
        c = db.card(g)
        if "Land" in c["type"] and "Creature" not in c["type"]:
            lands += 1
            continue
        cur[min(c["cmc"], 7)] += 1
        for t in ("Creature", "Instant", "Sorcery", "Enchantment", "Artifact", "Planeswalker", "Battle"):
            if t in c["type"]:
                types[t] += 1
                break
        for ch in c["cost"]:
            if ch in "WUBRG":
                cols[ch] += 1
    spells = len(gids) - lands
    avg = round(sum(db.card(g)["cmc"] for g in gids if "Land" not in db.card(g)["type"]) / spells, 2) if spells else 0
    return {"curve": [cur.get(i, 0) for i in range(8)], "types": dict(types), "lands": lands, "spells": spells,
            "avg_mv": avg, "pips": dict(cols), "total": len(gids), "mana": mana_advice(len(gids), lands, avg)}
