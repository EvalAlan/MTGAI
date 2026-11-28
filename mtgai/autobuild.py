"""AI deck building from your collection: pick colors, strategy, curve, card types and a focus, and the AI
builds the best deck it can from cards you own (legal in the format), then suggests wildcard upgrades.

The AI sees a ranked, capped pool of your cards (and a list of strong cards you don't own, taken from
current meta lists). Its answer is parsed and checked: card names resolved, copies owned, legality,
deck size (topped up or trimmed with basic lands), and each upgrade priced in wildcards."""
from __future__ import annotations

import re
from collections import Counter

from .cards import produces
from .cards import norm
from .collection import BASIC_NAMES, RARITY_WC

BASIC_BY_COLOR = {"W": "Plains", "U": "Island", "B": "Swamp", "R": "Mountain", "G": "Forest"}
STRATEGIES = {"any": "whatever is strongest with these cards", "aggro": "aggro: fast, low curve, attack early",
              "midrange": "midrange: efficient threats and removal", "control": "control: answers, card advantage, a few finishers",
              "tempo": "tempo: cheap threats backed by interaction", "ramp": "ramp: mana acceleration into big threats",
              "combo": "combo/synergy: build around an engine"}
CURVES = {"any": None, "low": "low curve (average mana value about 2 or less)",
          "medium": "medium curve (average mana value about 2.5-3)", "high": "high curve (fine to top out at 5-7)"}
POOL_CAP, LAND_CAP, TEXT_CAP = 260, 30, 110
SECTION = re.compile(r"^\s*\**\s*(NAME|DECK|MAIN ?DECK|SIDEBOARD|COMMANDER|UPGRADES)\s*\**\s*:?\s*(.*)$", re.I)
CARD = re.compile(r"^\s*[-*•]?\s*(\d+)\s*x?\s+(.+?)\s*(?:\([A-Z0-9]{2,6}\)\s*\S*)?\s*$")


class AutoBuilder:
    def __init__(self, lib, coll, store, meta=None):
        self.lib, self.coll, self.s, self.meta = lib, coll, store, meta

    # ── inputs ───────────────────────────────────────────────────────────────
    @staticmethod
    def clean(p: dict) -> dict:
        p = dict(p or {})
        out = {"format": str(p.get("format") or "Standard")[:40],
               "colors": "".join(c for c in "WUBRG" if c in str(p.get("colors") or "").upper()),
               "strategy": p.get("strategy") if p.get("strategy") in STRATEGIES else "any",
               "curve": p.get("curve") if p.get("curve") in CURVES else "any",
               "types": [t for t in (p.get("types") or []) if t in ("Creature", "Instant", "Sorcery", "Enchantment",
                                                                      "Artifact", "Planeswalker", "Battle")][:6],
               "focus": str(p.get("focus") or "")[:200],
               "wildcards": max(0, min(40, int(p.get("wildcards") or 0))),
               "sideboard": bool(p.get("sideboard")),
               "splash": bool(p.get("splash", True)),
               "commander": str(p.get("commander") or "")[:120]}
        return out

    def _meta_counts(self, fmt_key: str) -> Counter:
        """How many current meta lists in this format play each card (a rough power signal)."""
        c = Counter()
        from .meta import FORMATS
        fmt = next((k for k, v in FORMATS.items() if v[1] == fmt_key), None)
        data = self.s.get(f"meta:{fmt}") if fmt else None
        for d in (data or {}).get("decks", []):
            seen = set()
            for line in (d.get("list") or "").splitlines():
                m = re.match(r"\s*\d+\s+(.+)", line)
                if m:
                    seen.add(norm(m.group(1)))
            c.update(seen)
        return c

    def pool(self, p: dict) -> dict:
        """Owned, legal, on-color cards ranked for this request; plus unowned upgrade candidates."""
        self.coll.refresh()
        fm = self.lib.fmt(p["format"])
        cols = set(p["colors"])
        cmd = self.lib.by_name(p["commander"]) if p.get("commander") and "Brawl" in p["format"] else None
        if cmd:
            cols = self.lib.identity(cmd)  # the commander's colors decide the pool
        meta = self._meta_counts(p["format"])
        words = [w for w in re.findall(r"[a-z']{3,}", p["focus"].lower())]
        spells, lands, upgrades = [], [], []
        for e in self.lib.index():
            if not self.lib.is_legal(e, fm):
                continue
            n = norm(e["name"])
            if n in BASIC_NAMES:
                continue
            owned = self.coll.owned(e["name"]) if self.coll.available else 0
            if e["kind"] == "Land":
                made = set(produces(e)) - {"C"}
                if cols and made and not (made & cols):
                    continue
                if cols and made - cols and len(made) < 5 and not made <= cols:
                    continue  # duals into an off color
                if owned:
                    lands.append((meta[n] * 2 + (2 if made and made <= cols else 0), e, owned))
                elif meta[n]:
                    upgrades.append((meta[n], e, owned))
                continue
            cc = self.lib.identity(e) if cmd else set(e["colors"])
            if cols and not cc <= cols:
                continue
            if not cols and len(cc) > 2:
                continue
            score = {"M": 3, "R": 2.5, "U": 1.5, "C": 1}.get(e["rarity"], 1) + meta[n] * 1.5
            if words and any(w in e["search"] for w in words):
                score += 6
            if p["types"] and any(t in e["type"] for t in p["types"]):
                score += 2
            if p["curve"] == "low":
                score += 1.5 if e["cmc"] <= 2 else (0 if e["cmc"] <= 3 else -2)
            elif p["curve"] == "high":
                score += 1 if e["cmc"] >= 4 else 0
            elif p["curve"] == "medium":
                score += 0.5 if 2 <= e["cmc"] <= 4 else 0
            if p["strategy"] == "aggro" and e["cmc"] >= 5:
                score -= 2
            if owned:
                spells.append((score, e, owned))
            elif e["rarity"] in "RMU" and (meta[n] or (words and any(w in e["search"] for w in words))):
                upgrades.append((meta[n] * 2 + (2 if words and any(w in e["search"] for w in words) else 0)
                                 + (1 if e["rarity"] in "RM" else 0), e, owned))
        spells.sort(key=lambda x: (-x[0], x[1]["cmc"], x[1]["name"]))
        lands.sort(key=lambda x: (-x[0], x[1]["name"]))
        upgrades.sort(key=lambda x: (-x[0], x[1]["name"]))
        return {"spells": spells[:POOL_CAP], "lands": lands[:LAND_CAP], "upgrades": upgrades[:50],
                "total_owned": len(spells), "format": fm}

    # ── prompt ───────────────────────────────────────────────────────────────
    @staticmethod
    def _line(e: dict, owned: int | None) -> str:
        t = re.sub(r"\s+", " ", e["text"])
        t = t if len(t) <= TEXT_CAP else t[:TEXT_CAP - 1] + "…"
        bits = [e["name"], e["cost"] or "-", e["type"]]
        if e["pt"]:
            bits.append(e["pt"])
        if owned is not None:
            bits.append(f"own {owned}")
        bits.append(e["rarity"])
        return " | ".join(bits) + (f" | {t}" if t else "")

    def prompt(self, p: dict) -> str:
        pool = self.pool(p)
        brawl = "Brawl" in p["format"]
        size = 100 if p["format"] == "HistoricBrawlRanked" else 60
        inv = self.s.one("select wc_c, wc_u, wc_r, wc_m from inventory order by ts desc limit 1")
        wc = dict(zip(("common", "uncommon", "rare", "mythic"), inv)) if inv else {}
        cmd_e = self.lib.by_name(p["commander"]) if p.get("commander") and brawl else None
        colors = "".join(c for c in "WUBRG" if c in self.lib.identity(cmd_e)) if cmd_e else p["colors"]
        L = [f"Build the strongest {p['format']} deck you can for MTG Arena from cards I OWN (listed below).",
             f"Colors: {colors or ('your choice (at most 2 colors unless the pool clearly supports more)' if not brawl else 'your choice, from the commander')}.",
             f"Strategy: {STRATEGIES[p['strategy']]}."]
        if CURVES[p["curve"]]:
            L.append(f"Curve: {CURVES[p['curve']]}.")
        if p["types"]:
            L.append(f"Favor these card types: {', '.join(p['types'])}.")
        if p["focus"]:
            L.append(f"Focus / build around: {p['focus']}")
        cmd = self.lib.by_name(p["commander"]) if p.get("commander") and brawl else None
        if cmd:
            L.append(f"Commander: {cmd['name']} (I own it; put it in the COMMANDER section). Build around it.")
        if brawl:
            L.append(f"Brawl: exactly {size} cards including 1 commander (a legendary creature or planeswalker I own, "
                     "in the COMMANDER section), singleton (1 copy of each non-basic card), all within the commander's colors.")
        else:
            L.append(f"Exactly {size} cards in the main deck, at most 4 copies of any non-basic card, about 22-26 lands "
                     "(fewer for very low curves). Use basic lands freely (they're unlimited).")
        if p["wildcards"]:
            L.append(f"You may include up to {p['wildcards']} rare/mythic copies I don't own (I'll craft them). "
                     "Otherwise never use more copies than I own.")
        else:
            L.append("Use ONLY cards I own and never more copies than the 'own' count. Don't add unowned cards to the deck; "
                     "put them under UPGRADES instead.")
        L.append(f"MY WILDCARDS: {wc}")
        L.append(f"\nMY CARDS (name | cost | type | P/T | copies owned | rarity | text). Top {len(pool['spells'])} of "
                 f"{pool['total_owned']} matching spells:")
        L += [self._line(e, o) for _, e, o in pool["spells"]]
        L.append("\nMY NON-BASIC LANDS IN THESE COLORS:")
        L += [self._line(e, o) for _, e, o in pool["lands"]] or ["(none)"]
        if pool["upgrades"]:
            L.append("\nSTRONG CARDS I DON'T OWN (seen in current meta decks; candidates for UPGRADES):")
            L += [self._line(e, None) for _, e, o in pool["upgrades"][:40]]
        L.append("""
Answer in exactly this layout (no markdown tables):
NAME: <short deck name>""" + ("\nCOMMANDER:\n1 <Card Name>" if brawl else "") + """
DECK:
<count> <Card Name>
...""" + ("\nSIDEBOARD:\n<count> <Card Name>\n... (15 cards)" if p["sideboard"] and not brawl else "") + """
UPGRADES:
+<n> <Card to craft> (<rarity>), -<n> <Card it replaces>: <reason>
... (3-8 lines, best first; cards I don't own, priced in wildcards)
DO: <the deck's game plan in one sentence>
WHY: <why these cards and this build are the best available from my collection>
WATCH: <weaknesses and bad matchups>
NEXT: <what to craft first and why>""")
        return "\n".join(L)

    def limited_prompt(self, p: dict, pool: list[int], ratings: dict | None, event: str, ratings_status: str) -> str:
        """A 40-card Limited deck from a draft or sealed pool (17lands win rates included when known)."""
        from .ratings import rate
        cnt = Counter(pool)
        rows = []
        for g, n in cnt.items():
            c = self.lib.db.card(g)
            r = rate(c, ratings) if ratings else {}
            t = re.sub(r"\s+", " ", c["text"])
            t = t if len(t) <= 140 else t[:139] + "…"
            bits = [f"{n}x {c['name']}", c["cost"] or "-", c["type"]]
            if c["pt"]:
                bits.append(c["pt"])
            bits.append(c["rarity"])
            if r.get("gih_wr"):
                bits.append(f"GIH {r['gih_wr']}")
            rows.append((-(r.get("gih_wr") or 0), " | ".join(bits) + (f" | {t}" if t else "")))
        rows.sort()
        L = [f"Build the best 40-card Limited deck for {event} from this pool (only these cards, never more copies "
             "than listed, plus any number of basic lands).",
             f"Colors: {p['colors'] or 'your choice: the two strongest, deepest colors'}."
             + (" A light splash is fine if the payoff is worth it and there's fixing." if p.get("splash") else " No splash."),
             f"Strategy: {STRATEGIES[p['strategy']]}."]
        if CURVES[p["curve"]]:
            L.append(f"Curve: {CURVES[p['curve']]}.")
        if p["types"]:
            L.append(f"Favor these card types: {', '.join(p['types'])}.")
        if p["focus"]:
            L.append(f"Focus: {p['focus']}")
        L.append("Usually 17 lands (16 with a very low curve) and about 15-17 creatures. "
                 f"Ratings: {ratings_status}. GIH = 17lands win rate when the card is in hand (higher is better).")
        L.append("\nPOOL (count | cost | type | P/T | rarity | GIH | text):")
        L += [r for _, r in rows]
        L.append("""
Answer in exactly this layout:
NAME: <short deck name>
DECK:
<count> <Card Name>
... (40 cards including basic lands, e.g. "9 Forest")
DO: colors and game plan in one sentence
WHY: the key cards and why these colors
WATCH: weak spots and what beats this deck
NEXT: the best sideboard swaps for Bo3 or bad matchups""")
        return "\n".join(L)

    # ── answer ───────────────────────────────────────────────────────────────
    def _resolve(self, name: str):
        e = self.lib.by_name(name)
        if e is None:
            (_, c), = self.lib.db.search([name])
            e = self.lib.by_name(c["name"]) if c else None
        return e

    def parse(self, text: str, p: dict, pool: list[int] | None = None) -> dict:
        """Read the AI's deck. With `pool` (Limited), copies are checked against the pool, the size is 40 and the
        rest of the pool becomes the sideboard."""
        sec, name = None, None
        lists = {"DECK": [], "SIDEBOARD": [], "COMMANDER": []}
        up_lines = []
        for raw in (text or "").splitlines():
            line = raw.strip().replace("**", "")
            m = SECTION.match(line)
            if m:
                key = m.group(1).upper().replace(" ", "")
                sec = {"MAINDECK": "DECK"}.get(key, key)
                rest = m.group(2).strip()
                if sec == "NAME":
                    name = rest or name
                    sec = None
                elif rest and sec in lists:
                    cm = CARD.match(rest)
                    if cm:
                        lists[sec].append((int(cm.group(1)), cm.group(2)))
                elif rest and sec == "UPGRADES":
                    up_lines.append(rest)
                continue
            if re.match(r"^(DO|WHY|WATCH|NEXT)\s*:", line, re.I):
                sec = None
                continue
            if sec in lists:
                cm = CARD.match(line)
                if cm:
                    lists[sec].append((int(cm.group(1)), cm.group(2)))
            elif sec == "UPGRADES" and line:
                up_lines.append(line.lstrip("-*• "))
        if not lists["DECK"]:
            lists["DECK"] = self._loose_list(text)  # the model ignored the layout: read "4 each A, B; 22 Plains"
        issues, unknown = [], []
        zones: dict[str, Counter] = {"main": Counter(), "side": Counter(), "command": Counter()}
        for sec_name, zone in (("DECK", "main"), ("SIDEBOARD", "side"), ("COMMANDER", "command")):
            for n, nm in lists[sec_name]:
                e = self._resolve(nm)
                if e is None:
                    unknown.append(nm)
                    continue
                zones[zone][e["id"]] += n
        if unknown:
            issues.append("Dropped cards that don't exist on Arena: " + ", ".join(unknown[:8]))
        # Owned and legal?
        fm = None if pool is not None else self.lib.fmt(p["format"])
        pool_names = Counter(norm(self.lib.db.card(g)["name"]) for g in (pool or []))
        over, illegal = [], []
        crafted = 0
        for zone in ("main", "command", "side"):
            for g, n in zones[zone].items():
                c = self.lib.db.card(g)
                if norm(c["name"]) in BASIC_NAMES:
                    continue
                e = self.lib.by_name(c["name"]) or {}
                if e and not self.lib.is_legal(e, fm):
                    illegal.append(c["name"])
                if pool is not None:
                    own = pool_names.get(norm(c["name"]), 0)
                else:
                    own = self.coll.owned(c["name"]) if self.coll.available else n
                if n > own and zone != "side":
                    over.append(f"{n}× {c['name']} (own {own})")
                    crafted += n - own
        if illegal:
            issues.append(f"Not legal in {p['format']}: " + ", ".join(sorted(set(illegal))))
        if over:
            lead = ("Uses cards that aren't in your pool: " if pool is not None else
                    "Uses cards you'd need to craft: " if p["wildcards"] else "Uses more copies than you own: ")
            issues.append(lead + ", ".join(over[:10]))
        # Deck size: top up or trim with basics.
        size = 40 if pool is not None else (100 if p["format"] == "HistoricBrawlRanked" else 60)
        total = sum(zones["main"].values()) + sum(zones["command"].values())
        if zones["main"] and total != size:
            fixed = self._fix_size(zones["main"], size - total, p["colors"])
            if fixed:
                issues.append(fixed)
        if pool is not None:  # the rest of the pool is the sideboard
            left = Counter(pool)
            for g, n in zones["main"].items():
                nm = norm(self.lib.db.card(g)["name"])
                for pg in [x for x in left if norm(self.lib.db.card(x)["name"]) == nm]:
                    take = min(n, left[pg])
                    left[pg] -= take
                    n -= take
            zones["side"] = Counter({g: n for g, n in left.items() if n > 0})
        deck = {"id": None, "name": (name or "AI deck")[:80], "format": "Limited" if pool is not None else p["format"],
                "main": [[g, n] for g, n in zones["main"].items()], "side": [[g, n] for g, n in zones["side"].items()],
                "command": [[g, n] for g, n in zones["command"].items()], "notes": "", "source": "ai"}
        from .collection import curve
        main_ids = [g for g, n in zones["main"].items() for _ in range(n)]
        info = {}
        for z in ("main", "side", "command"):
            for g in zones[z]:
                c = self.lib.db.card(g)
                info[str(g)] = {"name": c["name"], "type": c["type"], "cmc": c["cmc"], "cost": c["cost"], "rarity": c["rarity"]}
        return {"deck": deck, "issues": issues, "upgrades": [] if pool is not None else self._upgrades(up_lines, fm),
                "params": p, "crafted": crafted, "curve": curve(self.lib.db, main_ids) if main_ids else None,
                "cards": info}

    @staticmethod
    def _loose_list(text: str) -> list[tuple[int, str]]:
        """Cards from prose like "22 Plains; 4 each A, B, and C; 2 each D and E; 1 each F"."""
        body = re.split(r"(?im)^\s*(?:UPGRADES|WHY|WATCH|NEXT)\s*:", text or "")[0]
        out = []
        for chunk in re.split(r"[;\n]|(?<=\D)\.\s", body):
            chunk = re.sub(r"^.*?[—:-]\s+(?=\d)", "", chunk.strip())
            m = re.match(r"(\d+)\s+each\s+(.+)", chunk, re.I)
            if m:
                n = int(m.group(1))
                for nm in re.split(r",\s*(?:and\s+)?|\s+and\s+", m.group(2)):
                    nm = nm.strip(" .")
                    if nm:
                        out.append((n, nm))
                continue
            for m in re.finditer(r"(\d+)\s*x?\s+([A-Z][^,;()]+?)(?=,|$|\s+and\s)", chunk):
                out.append((int(m.group(1)), m.group(2).strip(" .")))
        return [(n, nm) for n, nm in out if 0 < n <= 30]

    def _fix_size(self, main: Counter, diff: int, colors: str) -> str | None:
        basics = {g: n for g, n in main.items() if norm(self.lib.db.card(g)["name"]) in BASIC_NAMES}
        if diff > 0:
            pips = Counter()
            for g, n in main.items():
                for ch in self.lib.db.card(g)["cost"]:
                    if ch in "WUBRG":
                        pips[ch] += n
            cols = [c for c in (colors or "".join(sorted(pips))) if c in BASIC_BY_COLOR] or ["W"]
            weights = {c: pips.get(c, 0) + 1 for c in cols}
            tot = sum(weights.values())
            share = {c: diff * weights[c] / tot for c in cols}
            added = {c: int(share[c]) for c in cols}
            for c in sorted(cols, key=lambda c: share[c] - added[c], reverse=True)[:diff - sum(added.values())]:
                added[c] += 1
            for c, k in added.items():
                e = self.lib.by_name(BASIC_BY_COLOR[c])
                if e and k:
                    main[e["id"]] += k
            return f"Added {diff} basic land(s) to reach the deck size."
        if diff < 0 and basics:
            cut = -diff
            for g in sorted(basics, key=lambda g: -basics[g]):
                take = min(cut, main[g] - 1 if main[g] > 1 else main[g])
                main[g] -= take
                cut -= take
                if main[g] <= 0:
                    del main[g]
                if not cut:
                    break
            return f"Removed {-diff - cut} basic land(s) to get down to the deck size." + (
                f" Still {cut} over." if cut else "")
        return f"The deck has {'more' if diff < 0 else 'fewer'} cards than the format needs ({abs(diff)} off)."

    def _upgrades(self, lines: list[str], fm) -> list[dict]:
        """Lines like "+4 A (uncommon), -1 B, -2 C: reason" -> adds/removes resolved and priced."""
        item = re.compile(r"([+-])\s*(\d+)\s*x?\s+([^,;:(—–+]+?)\s*(?:\([^)]*\))?\s*(?=,|;|:|—|–|\+|\s-\s*\d|\s+for\s|\s+replac|$)")
        out = []
        for line in lines:
            parts = list(item.finditer(line))
            adds = [(int(m.group(2)), m.group(3).strip()) for m in parts if m.group(1) == "+"]
            rems = [(int(m.group(2)), m.group(3).strip()) for m in parts if m.group(1) == "-"]
            if not adds:
                continue
            last = parts[-1].end()
            why = re.sub(r"^\s*[:—–-]\s*", "", line[last:]).strip()
            n, nm = adds[0]
            e = self._resolve(nm)
            if e is None:
                out.append({"text": line, "found": False})
                continue
            removes = []
            for k, rn in rems:
                r = self._resolve(rn)
                if r:
                    removes.append({"id": r["id"], "name": r["name"], "n": k})
            own = self.coll.owned(e["name"]) if self.coll.available else 0
            rar = self.coll.craft_rarity(e["id"])
            out.append({"found": True, "add": {"id": e["id"], "name": e["name"], "n": n}, "removes": removes,
                        "why": why, "rarity": rar, "owned": own, "craft": max(0, min(n, 4) - own),
                        "wildcard": RARITY_WC.get(rar, "other"), "legal": self.lib.is_legal(e, fm)})
        return out[:10]
