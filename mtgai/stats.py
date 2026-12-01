"""Numbers from your own history: records by deck/event/format, play vs draw, mulligans, per-card
performance in your decks, opponents' colors, likely opponent cards, and short insights."""
from __future__ import annotations

import time
from collections import Counter, defaultdict

from .cards import CardDB
from .loc import ClientLoc
from .store import Store, jload

WUBRG = "WUBRG"
COLOR_NAMES = {"": "Colorless", "W": "White", "U": "Blue", "B": "Black", "R": "Red", "G": "Green",
               "WU": "Azorius", "UB": "Dimir", "BR": "Rakdos", "RG": "Gruul", "WG": "Selesnya", "WB": "Orzhov",
               "UR": "Izzet", "BG": "Golgari", "WR": "Boros", "UG": "Simic", "WUB": "Esper", "UBR": "Grixis",
               "BRG": "Jund", "WRG": "Naya", "WUG": "Bant", "WBG": "Abzan", "WUR": "Jeskai", "UBG": "Sultai",
               "WBR": "Mardu", "URG": "Temur"}


def pct(w, n):
    return round(100.0 * w / n, 1) if n else None


def rec(w, l):
    n = w + l
    return {"w": w, "l": l, "n": n, "wr": pct(w, n)}


def color_key(cols: str) -> str:
    return "".join(c for c in WUBRG if c in cols)


def color_name(cols: str) -> str:
    k = color_key(cols)
    return COLOR_NAMES.get(k, f"{len(k)}-color" if len(k) > 3 else k)


class Stats:
    def __init__(self, store: Store, db: CardDB, loc: ClientLoc):
        self.s, self.db, self.loc = store, db, loc
        self._cache: dict = {}

    def cached(self, key, fn):
        v = self.s.version
        hit = self._cache.get(key)
        if hit and hit[0] == v:
            return hit[1]
        out = fn()
        self._cache[key] = (v, out)
        return out

    def name(self, gid) -> str:
        return self.db.card(gid)["name"]

    def is_land(self, gid) -> bool:
        return "Land" in self.db.card(gid)["type"]

    def colors(self, gids) -> str:
        cols = set()
        for g in gids:
            c = self.db.card(g)
            if "Land" not in c["type"]:
                cols |= set(c["colors"])
        return color_key("".join(cols))

    # ── matches ─────────────────────────────────────────────────────────────
    def _games(self) -> dict[str, list]:
        out = defaultdict(list)
        for r in self.s.q("select * from games order by match_id, game_no"):
            out[r["match_id"]].append(r)
        return out

    def match_rows(self) -> list[dict]:
        return self.cached("match_rows", self._match_rows)

    def _match_rows(self) -> list[dict]:
        games = self._games()
        logged = {r[0] for r in self.s.q("select distinct match_id from gamelogs")}
        out = []
        for m in self.s.q("select * from matches order by start desc"):
            gs = games.get(m["match_id"], [])
            opp = set()
            for g in gs:
                opp |= set(jload(g["opp_cards"], []))
            opp_nonland = [x for x in opp if not self.is_land(x)]
            ev = m["event"] or ""
            limited = (m["format"] == "Limited") or any(k in ev for k in ("Draft", "Sealed", "Cube"))
            out.append({
                "id": m["match_id"], "event": ev, "event_title": self.loc.event_title(ev), "format": m["format"],
                "limited": limited, "start": m["start"], "end": m["end"], "opp": m["opp_name"],
                "deck_id": m["deck_id"], "deck": self.loc.deck_name(m["deck_name"]) if m["deck_name"] else None,
                "won": None if m["won"] is None else bool(m["won"]), "games_won": m["games_won"],
                "games_lost": m["games_lost"], "reason": m["reason"], "logged": m["match_id"] in logged,
                "my_colors": self.colors(jload(m["deck_cards"], [])),
                "opp_colors": self.colors(opp_nonland),
                "opp_cards": sorted({self.name(x) for x in opp_nonland})[:40],
                "games": [{"no": g["game_no"], "on_play": None if g["on_play"] is None else bool(g["on_play"]),
                           "mulligans": g["mulligans"], "turns": g["turns"],
                           "won": None if g["won"] is None else bool(g["won"])} for g in gs],
            })
        return out

    @staticmethod
    def _calendar(ms) -> list[dict]:
        """Matches per local day for the last 26 weeks (the History activity calendar)."""
        from datetime import datetime, timedelta
        cut = (datetime.now() - timedelta(weeks=26)).date().isoformat()
        days = defaultdict(lambda: [0, 0])
        for m in ms:
            try:
                d = datetime.fromisoformat((m["start"] or "").replace("Z", "+00:00")).astimezone().date().isoformat()
            except ValueError:
                continue
            if d >= cut:
                days[d][0 if m["won"] else 1] += 1
        return [{"day": d, "w": w, "l": l} for d, (w, l) in sorted(days.items())]

    def summary(self) -> dict:
        return self.cached("summary", self._summary)

    def _summary(self) -> dict:
        ms = [m for m in self.match_rows() if m["won"] is not None]
        tot = rec(sum(m["won"] for m in ms), sum(not m["won"] for m in ms))
        by = lambda key: self._group(ms, key)
        games = [g | {"m": m} for m in ms for g in m["games"] if g["won"] is not None]
        gr = lambda f: rec(sum(1 for g in games if f(g) and g["won"]), sum(1 for g in games if f(g) and not g["won"]))
        days = defaultdict(lambda: [0, 0])
        for m in ms:
            d = (m["start"] or "")[:10]
            days[d][0 if m["won"] else 1] += 1
        streak, kind = 0, None
        for m in ms:  # newest first
            if kind is None:
                kind = m["won"]
            if m["won"] != kind:
                break
            streak += 1
        return {
            "total": tot, "streak": {"n": streak, "won": kind},
            "by_deck": by(lambda m: m["deck"] or "?"),
            "by_event": by(lambda m: m["event_title"] or "?"),
            "by_format": by(lambda m: "Limited" if m["limited"] else "Constructed"),
            "by_opp_colors": by(lambda m: color_name(m["opp_colors"]) if m["opp_colors"] else "unknown"),
            "on_play": gr(lambda g: g["on_play"] is True), "on_draw": gr(lambda g: g["on_play"] is False),
            "kept7": gr(lambda g: g["mulligans"] == 0), "mulled": gr(lambda g: (g["mulligans"] or 0) > 0),
            "short_games": gr(lambda g: 0 < (g["turns"] or 0) <= 10), "long_games": gr(lambda g: (g["turns"] or 0) > 16),
            "days": [{"day": d, "w": w, "l": l} for d, (w, l) in sorted(days.items())][-30:],
            "calendar": self._calendar(ms),
            "last10": rec(sum(m["won"] for m in ms[:10]), sum(not m["won"] for m in ms[:10])),
        }

    def _group(self, ms, keyfn, min_n=1) -> list[dict]:
        g = defaultdict(lambda: [0, 0, None])
        for m in ms:
            k = keyfn(m)
            g[k][0 if m["won"] else 1] += 1
            g[k][2] = max(g[k][2] or "", m["start"] or "")
        rows = [{"key": k, **rec(w, l), "last": last} for k, (w, l, last) in g.items() if w + l >= min_n]
        return sorted(rows, key=lambda r: (-r["n"], r["key"]))

    # ── decks ───────────────────────────────────────────────────────────────
    def deck_matches(self, deck_id: str, deck_name: str | None = None) -> list[dict]:
        return [m for m in self.match_rows() if m["deck_id"] == deck_id or (deck_name and m["deck"] == deck_name)]

    def card_performance(self, deck_id: str, deck_cards: list[int]) -> list[dict]:
        """Per card: win rate in games where you saw it (drawn or in the opening hand) vs games you didn't, how sure
        that gap is, and, for games with a timeline (2026-11-30 on), win rate when it was in your kept opening hand
        and when you cast or played it."""
        names = {self.name(g) for g in deck_cards if not self.is_land(g)}
        mids = {r[0] for r in self.s.q("select match_id from matches where deck_id=?", (deck_id,))}
        seen = defaultdict(lambda: [0, 0])
        total = [0, 0]
        won_of = {}
        games = []  # (length bucket, won, card names seen)
        for r in self.s.q("select match_id, game_no, my_cards, won, turns from games where won is not null"):
            if r["match_id"] not in mids:
                continue
            won_of[(r["match_id"], r["game_no"])] = bool(r["won"])
            total[0 if r["won"] else 1] += 1
            got = {self.name(g) for g in jload(r["my_cards"], [])} & names
            games.append((self._length_bucket(r["turns"] or 0), bool(r["won"]), got))
            for nm in got:
                seen[nm][0 if r["won"] else 1] += 1
        oh, cast = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
        logged = [0, 0]  # games with an opening hand recorded
        for r in self.s.q("select match_id, game_no, log from gamelogs"):
            won = won_of.get((r["match_id"], r["game_no"]))
            if won is None:
                continue
            lg = jload(r["log"], {}) or {}
            i = 0 if won else 1
            if lg.get("opening") is not None:
                logged[i] += 1
                for nm in {self.name(g) for g in lg["opening"]}:
                    if nm in names:
                        oh[nm][i] += 1
            for nm in {self.name(e[3]) for e in lg.get("events") or [] if e[1] == "me" and e[2] in ("cast", "land")}:
                if nm in names:
                    cast[nm][i] += 1
        out = []
        for nm in sorted(names):
            w, l = seen[nm]
            nw, nl = total[0] - w, total[1] - l
            wr_s, wr_n = pct(w, w + l), pct(nw, nw + nl)
            raw = round(wr_s - wr_n, 1) if wr_s is not None and wr_n is not None else None
            adj, z = self._adjusted_gap(games, nm)
            out.append({"name": nm, "seen": w + l, "wr_seen": wr_s, "not_seen": nw + nl, "wr_not_seen": wr_n,
                        "raw_delta": raw, "delta": adj, "z": z,
                        "sure": None if z is None else "likely" if abs(z) >= 2 else "maybe" if abs(z) >= 1.3 else "noise",
                        "oh": sum(oh[nm]), "wr_oh": pct(oh[nm][0], sum(oh[nm])),
                        "cast": sum(cast[nm]), "wr_cast": pct(cast[nm][0], sum(cast[nm]))})
        return sorted(out, key=lambda r: (r["delta"] is None, -(r["delta"] or 0)))

    @staticmethod
    def _length_bucket(turns: int) -> int:
        """Game length bands (turns counted for both players). You see more of your deck in long games, and
        aggro decks win short ones, so card gaps are compared within a band."""
        return 0 if turns <= 6 else 1 if turns <= 9 else 2 if turns <= 12 else 3 if turns <= 16 else 4

    @staticmethod
    def _adjusted_gap(games: list, name: str) -> tuple[float | None, float | None]:
        """Seen-vs-not-seen win-rate gap within game-length bands, weighted across bands, and its
        Cochran-Mantel-Haenszel z score. (None, None) without enough games on both sides."""
        num = den = a_sum = e_sum = v_sum = 0.0
        for b in {g[0] for g in games}:
            band = [g for g in games if g[0] == b]
            x = [g[1] for g in band if name in g[2]]
            y = [g[1] for g in band if name not in g[2]]
            n1, n2 = len(x), len(y)
            if n1 < 2 or n2 < 2:
                continue
            wt = n1 * n2 / (n1 + n2)
            num += wt * (sum(x) / n1 - sum(y) / n2)
            den += wt
            n, wins = n1 + n2, sum(x) + sum(y)
            a_sum += sum(x)
            e_sum += n1 * wins / n
            v_sum += n1 * n2 * wins * (n - wins) / (n * n * (n - 1))
        if not den or sum(1 for g in games if name in g[2]) < 5 or sum(1 for g in games if name not in g[2]) < 5:
            return None, None
        return round(100 * num / den, 1), (round((a_sum - e_sum) / v_sum ** 0.5, 2) if v_sum else None)

    # ── anticipating the opponent ───────────────────────────────────────────
    def opp_index(self):
        return self.cached("opp_index", self._opp_index)

    def _opp_index(self):
        idx = []
        fmt = {r[0]: (r[1] or "", r[2] or "") for r in self.s.q("select match_id, format, event from matches")}
        for r in self.s.q("select match_id, opp_cards, won from games"):
            names = {self.name(g) for g in jload(r["opp_cards"], []) if not self.is_land(g)}
            if len(names) >= 2:
                idx.append((fmt.get(r["match_id"], ("", "")), names, r["won"]))
        return idx

    def rank_history(self) -> dict | None:
        """Constructed and Limited rank through the current season, as ladder positions for a chart."""
        rows = self.s.q("select ts, season, c_class, c_level, c_step, l_class, l_level, l_step, c_pct, l_pct from ranks "
                        "where season=(select max(season) from ranks) order by ts, id")
        if not rows:
            return None
        classes = ["Bronze", "Silver", "Gold", "Platinum", "Diamond", "Mythic"]

        def pos(cls, level, step, pct):
            if cls not in classes:
                return None
            i = classes.index(cls)
            if cls == "Mythic":
                return {"v": 20.0, "label": "Mythic" + (f" {pct:.0f}%" if pct else "")}
            level = level or 4
            return {"v": round(i * 4 + (4 - level) + min(step or 0, 5) / 6, 3),
                    "label": f"{cls} {level}" + (f" · {step} pip{'s' if step != 1 else ''}" if step else "")}
        pts = [{"ts": r["ts"], "c": pos(r["c_class"], r["c_level"], r["c_step"], r["c_pct"]),
                "l": pos(r["l_class"], r["l_level"], r["l_step"], r["l_pct"])} for r in rows]
        return {"season": rows[0]["season"], "points": pts, "classes": classes}

    def predict_opponent(self, seen_names: list[str], fmt: str | None, event: str | None, limit: int = 8) -> dict:
        """Cards that showed up alongside these in your past games against similar decks."""
        seen = {n for n in seen_names if n}
        if len(seen) < 2:  # one card (a Seam Rip) fits too many decks: it called a Boros opponent a white Auras mirror
            return {"similar": 0, "cards": []}
        limited = fmt == "Limited"
        score = Counter()
        weight_total = 0.0
        similar = []
        for (f, ev), names, won in self.opp_index():
            if limited and ev != event:
                continue
            if not limited and f == "Limited":
                continue
            ov = len(seen & names)
            if ov < 2:
                continue
            w = ov / len(seen)
            weight_total += w
            similar.append(won)
            for n in names - seen:
                score[n] += w
        cards = [{"name": n, "pct": round(100 * s / weight_total)} for n, s in score.most_common(limit * 2)
                 if weight_total and s / weight_total >= 0.2][:limit]
        wins = [x for x in similar if x is not None]
        return {"similar": len(similar), "cards": cards, "record": rec(sum(wins), len(wins) - sum(wins))}

    # ── insights ────────────────────────────────────────────────────────────
    def insights(self) -> list[dict]:
        return self.cached("insights", self._insights)

    def _insights(self) -> list[dict]:
        s = self.summary()
        out = []
        add = lambda level, title, text: out.append({"level": level, "title": title, "text": text})
        op, od = s["on_play"], s["on_draw"]
        if op["n"] >= 6 and od["n"] >= 6 and abs(op["wr"] - od["wr"]) >= 8:
            better = "play" if op["wr"] > od["wr"] else "draw"
            add("info", f"You do better on the {better}",
                f"{op['wr']}% on the play ({op['n']} games) vs {od['wr']}% on the draw ({od['n']}). "
                + ("Your decks lean aggressive; mulligan slow hands on the draw more freely." if better == "play"
                   else "Your decks like the extra card; favour choosing draw in Limited Bo3."))
        k7, mu = s["kept7"], s["mulled"]
        if mu["n"] >= 4 and k7["n"] >= 6:
            add("info", "Mulligans", f"{mu['wr']}% after a mulligan ({mu['n']} games) vs {k7['wr']}% keeping 7.")
        decks = [d for d in s["by_deck"] if d["n"] >= 5]
        if decks:
            best = max(decks, key=lambda d: d["wr"])
            worst = min(decks, key=lambda d: d["wr"])
            add("good", "Best deck lately", f"{best['key']}: {best['w']}-{best['l']} ({best['wr']}%).")
            if worst is not best and worst["wr"] < 45:
                add("warn", "Struggling deck", f"{worst['key']}: {worst['w']}-{worst['l']} ({worst['wr']}%). "
                                               "Open it in Decks and ask for a tune-up.")
        cols = [c for c in s["by_opp_colors"] if c["n"] >= 4 and c["key"] != "unknown"]
        if cols:
            hard = min(cols, key=lambda c: c["wr"])
            if hard["wr"] < 45:
                add("warn", "Toughest matchup", f"{hard['key']} opponents: {hard['w']}-{hard['l']} ({hard['wr']}%).")
        l10, tot = s["last10"], s["total"]
        if l10["n"] == 10 and tot["n"] >= 25 and abs(l10["wr"] - tot["wr"]) >= 12:
            add("good" if l10["wr"] > tot["wr"] else "warn", "Recent form",
                f"Last 10: {l10['w']}-{l10['l']} vs {tot['wr']}% overall.")
        st = s["streak"]
        if st["n"] >= 3:
            add("good" if st["won"] else "warn", f"{st['n']}-match {'win' if st['won'] else 'losing'} streak",
                "Keep going." if st["won"] else "Consider a break or a deck swap; tilt is real.")
        ms = [m for m in self.match_rows() if m["won"] is False]
        conc = sum(1 for m in ms if m["reason"] == "Concede")
        if len(ms) >= 10 and conc / len(ms) > 0.45:
            add("info", "Concessions", f"{conc} of your {len(ms)} losses were concessions. Fine when it's hopeless, "
                                       "but Bo1 opponents misplay more than you'd think.")
        return out

    def recent_days(self, days: int = 7) -> float:
        return time.time() - days * 86400

    def drafts(self) -> list[dict]:
        """Past Limited events: pool, final deck, record and prize."""
        out = []
        for r in self.s.q("select * from courses where pool is not null and pool != '[]' order by coalesce(joined, updated) desc"):
            pool, main = jload(r["pool"], []), jload(r["deck_main"], [])
            rares = sorted({self.name(g) for g in pool if self.db.card(g)["rarity"] in ("R", "M")})
            spells = Counter(self.name(g) for g in main if not self.is_land(g))
            out.append({"event": self.loc.event_title(r["event"]), "when": r["joined"] or r["updated"],
                        "wins": r["wins"], "losses": r["losses"], "colors": self.colors(main),
                        "deck": [f"{n}x {c}" if n > 1 else c for c, n in sorted(spells.items())],
                        "rares": rares, "pool_size": len(pool), "prize_gems": r["prize_gems"],
                        "entry": f"{r['entry_fee']} {r['entry_currency']}" if r["entry_fee"] else None})
        return out
