"""Gold, gems, wildcards and packs: what you have, what's still free to earn this day/week, and the
best use of your currency at your own win rates.

Prize tables are Arena's published payouts as of 2025; Arena changes them now and then, so the
panel marks them "check in Arena", and payouts you actually received override them."""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from math import comb

from .loc import ClientLoc
from .store import Store, jload

# wins -> (gems, packs). Bo1 events run to 7 wins or 3 losses; Traditional is 3 Bo3 matches.
EVENTS = {
    "Quick Draft": {"gold": 5000, "gems": 750, "format": "bo1", "max_w": 7, "max_l": 3,
                    "prize": {0: (50, 1.2), 1: (100, 1.22), 2: (200, 1.24), 3: (300, 1.26), 4: (450, 1.3),
                              5: (650, 1.35), 6: (850, 1.4), 7: (950, 1.5)},
                    "note": "Bots, keep all picks. Best gold-to-collection value in Arena."},
    "Premier Draft": {"gold": 10000, "gems": 1500, "format": "bo1", "max_w": 7, "max_l": 3,
                      "prize": {0: (50, 1), 1: (100, 1), 2: (250, 2), 3: (1000, 2), 4: (1400, 3), 5: (1600, 4),
                                6: (1800, 5), 7: (2200, 6)},
                      "note": "Human pod, keep all picks. Gems are better spent here than on packs."},
    "Traditional Draft": {"gold": 10000, "gems": 1500, "format": "bo3", "matches": 3,
                          "prize": {0: (0, 1), 1: (0, 1), 2: (1000, 4), 3: (3000, 6)},
                          "note": "Bo3. High variance; strongest return for good drafters."},
    "Sealed": {"gold": 12500, "gems": 2000, "format": "bo1", "max_w": 7, "max_l": 3,
               "prize": {0: (200, 3), 1: (400, 3), 2: (600, 3), 3: (1200, 3), 4: (1400, 3), 5: (1600, 3),
                         6: (2000, 3), 7: (2200, 3)},
               "note": "Six packs to open and keep: good for collection even at a modest win rate."},
}
PACK_GOLD = 1000
PACK_GEMS = 200
WC_RARE_EVERY = 6
WC_MYTHIC_AT = 30


def bo1_distribution(p: float, max_w: int = 7, max_l: int = 3) -> dict[int, float]:
    """Chance of finishing with each win count in a 'max_w wins or max_l losses' event."""
    p = min(max(p, 0.01), 0.99)
    q = 1 - p
    dist = {}
    for w in range(max_w):
        dist[w] = comb(w + max_l - 1, w) * p ** w * q ** max_l
    dist[max_w] = sum(comb(max_w - 1 + l, l) * p ** max_w * q ** l for l in range(max_l))
    return dist


def bo3_distribution(p: float, matches: int = 3) -> dict[int, float]:
    return {w: comb(matches, w) * p ** w * (1 - p) ** (matches - w) for w in range(matches + 1)}


def bo1_losses(p: float, max_w: int = 7, max_l: int = 3) -> float:
    """Expected losses in a 'max_w wins or max_l losses' run (max_l unless the run reaches max_w wins first)."""
    p = min(max(p, 0.01), 0.99)
    # Runs that hit max_w wins with l < max_l losses: the last game is a win.
    early = sum(comb(max_w - 1 + l, l) * p ** max_w * (1 - p) ** l * l for l in range(max_l))
    reach = sum(comb(max_w - 1 + l, l) * p ** max_w * (1 - p) ** l for l in range(max_l))
    return early + (1 - reach) * max_l


def bo3_match_wr(p: float) -> float:
    """Best-of-three match win rate from a per-game win rate (your Limited history is mostly Bo1 games)."""
    return p * p * (3 - 2 * p)


def event_ev(name: str, win_rate: float) -> dict:
    """Expected prizes at a per-game win rate. Bo3 events convert it to a match win rate first."""
    e = EVENTS[name]
    if e["format"] == "bo1":
        p = win_rate
        dist = bo1_distribution(p, e["max_w"], e["max_l"])
        avg_w = sum(w * pr for w, pr in dist.items())
        games = avg_w + bo1_losses(p, e["max_w"], e["max_l"])
    else:
        p = bo3_match_wr(win_rate)
        dist = bo3_distribution(p, e["matches"])
        avg_w = sum(w * pr for w, pr in dist.items())
        games = e["matches"] * (2 + 2 * win_rate * (1 - win_rate))
    gems = sum(pr * e["prize"][w][0] for w, pr in dist.items())
    packs = sum(pr * e["prize"][w][1] for w, pr in dist.items())
    return {"event": name, "win_rate": round(p * 100), "entry_gold": e["gold"], "entry_gems": e["gems"],
            "ev_gems": round(gems), "ev_packs": round(packs, 2), "avg_wins": round(avg_w, 2),
            "games": round(games, 1), "value_gems": round(gems + packs * PACK_GEMS),
            "gem_return_pct": round(100 * gems / e["gems"]), "note": e["note"],
            "dist": {w: round(pr * 100, 1) for w, pr in dist.items()}}


TOKEN_EVENTS = {"DraftToken": ["Premier Draft", "Traditional Draft"], "SealedToken": ["Sealed"]}


def token_plan(inv: dict | None, game_wr: float | None, n: int, newest_set: str | None,
               rated: tuple[int, int, int] | None, limited_tier: str | None) -> list[dict]:
    """Which event to spend each kind of entry token on, with the reasons. rated = (cards with win rates,
    cards in the set, 17lands games) for the newest set."""
    toks = (inv or {}).get("tokens") or {}
    wr = game_wr / 100 if game_wr is not None and n >= 8 else 0.5
    src = f"your {game_wr}% Limited game win rate over {n}" if game_wr is not None and n >= 8 else \
        "a 50% win rate (not enough Limited history yet)"
    out = []
    for tok, events in TOKEN_EVENTS.items():
        if not toks.get(tok):
            continue
        opts = [event_ev(e, wr) for e in events]
        best = max(opts, key=lambda o: (o["value_gems"], o["games"]))
        # Within 10% on value, the event with more games is the better use (more cards seen, more practice).
        close = [o for o in opts if o["value_gems"] >= 0.9 * best["value_gems"]]
        best = max(close, key=lambda o: o["games"]) if close else best
        reasons = []
        for o in opts:
            reasons.append(f"{o['event']}: about {o['ev_gems']} gems and {o['ev_packs']} packs back "
                           f"(~{o['value_gems']} gems of value, packs at {PACK_GEMS}) over ~{o['games']} games"
                           + (f"; you'd win about {o['win_rate']}% of best-of-three matches" if EVENTS[o['event']]['format'] == 'bo3' else "") + ".")
        if newest_set:
            if rated and rated[0]:
                reasons.append(f"Draft {newest_set}, the newest set: MTGAI has 17lands win rates for {rated[0]} of its "
                               f"{rated[1]} cards ({rated[2]:,} games), so the pick advice has real data.")
            else:
                reasons.append(f"Draft {newest_set}, the newest set (no 17lands win rates cached for it yet: "
                               "Settings → Data & downloads).")
        if limited_tier == "Bronze":
            reasons.append("Your Limited rank is Bronze, where losses cost nothing: every win only moves you up.")
        out.append({"token": tok, "count": toks[tok], "best": best["event"], "set": newest_set, "source": src,
                    "options": opts, "reasons": reasons,
                    "label": {"DraftToken": "Draft Token", "SealedToken": "Sealed Token"}[tok]})
    return out


def parse_time(s: str | None) -> float | None:
    """ISO time to epoch seconds; Arena's times without a zone are UTC."""
    if not s:
        return None
    s = re.sub(r"(\.\d{6})\d+", r"\1", s.strip()).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


CLASSES = ["Bronze", "Silver", "Gold", "Platinum", "Diamond", "Mythic"]
# Steps per tier and per win, from public guides (Bo1); a win's steps are re-measured from your own rank history.
LADDER = {"c": {"tier": {"Bronze": 6, "Silver": 6, "Gold": 6, "Platinum": 6, "Diamond": 6},
                "win": {"Bronze": 2, "Silver": 2, "Gold": 1, "Platinum": 1, "Diamond": 1}},
          "l": {"tier": {"Bronze": 4, "Silver": 5, "Gold": 6, "Platinum": 7, "Diamond": 7},
                "win": {"Bronze": 2, "Silver": 1, "Gold": 1, "Platinum": 1, "Diamond": 1}}}
# Constructed season rewards by the highest class reached (Wizards' ranked season page; Gold+ from older listings).
REWARDS = {"Bronze": "1 pack", "Silver": "1 pack and 500 gold", "Gold": "2 packs and 1,000 gold",
           "Platinum": "3 packs, 1,000 gold and 500 gems", "Diamond": "4 packs, 1,000 gold and 1,500 gems"}


def _rank_key(r: dict, f: str):
    c = r.get(f + "_class")
    return (CLASSES.index(c) if c in CLASSES else -1, -(r.get(f + "_level") or 0), r.get(f + "_step") or 0)


def season_goal(rows: list[dict], f: str, hours: float) -> dict | None:
    """One format's nudge from this season's rank snapshots (f: "c" Constructed, "l" Limited)."""
    fmt = {"c": "Constructed", "l": "Limited"}[f]
    cur = rows[-1]
    cls, lvl, step = cur.get(f + "_class"), cur.get(f + "_level"), cur.get(f + "_step") or 0
    if cls not in CLASSES or cls == "Mythic":
        return None
    played = (cur.get(f + "_won") or 0) + (cur.get(f + "_lost") or 0)
    left = f"{int(hours // 24)}d {int(hours % 24)}h" if hours >= 24 else f"{int(hours)}h"
    if not played:
        return {"format": fmt, "kind": "qualify", "text": f"{fmt}: you haven't played a ranked game this season. One "
                f"ranked game before it ends in {left} earns the season reward"
                + (f" ({REWARDS[cls]})" if f == "c" else "") + "; the Play queue doesn't count."}
    best = max(rows, key=lambda r: _rank_key(r, f))
    best_cls = best.get(f + "_class")
    # Steps a win gives at this class, measured: consecutive snapshots one win apart in the same tier.
    per = LADDER[f]["win"].get(cls, 1)
    seen = [b.get(f + "_step", 0) - a.get(f + "_step", 0) for a, b in zip(rows, rows[1:])
            if b.get(f + "_won", 0) - a.get(f + "_won", 0) == 1 and b.get(f + "_lost") == a.get(f + "_lost")
            and a.get(f + "_class") == b.get(f + "_class") == cls and a.get(f + "_level") == b.get(f + "_level")]
    seen = [x for x in seen if x > 0]
    if seen:
        per = max(set(seen), key=seen.count)
    steps = ((lvl or 1) - 1) * LADDER[f]["tier"].get(cls, 6) + max(1, LADDER[f]["tier"].get(cls, 6) - step)
    wins = -(-steps // per)
    nxt = CLASSES[CLASSES.index(cls) + 1]
    out = {"format": fmt, "kind": "climb", "wins": wins, "next": nxt, "cls": cls}
    gain = f" ({REWARDS[nxt]} instead of {REWARDS[cls]})" if f == "c" and cls in REWARDS and nxt in REWARDS else ""
    safe = " Losses cost nothing in Bronze." if cls == "Bronze" else ""
    locked = f" {best_cls} is locked in: rewards go by your highest rank this season." if best_cls in CLASSES[1:] else ""
    if wins <= 12:
        out["text"] = f"{fmt}: about {wins} ranked win{'s' if wins != 1 else ''} to reach {nxt}{gain}, {left} left.{safe}{locked}"
    elif locked:
        out["kind"], out["text"] = "locked", f"{fmt}:{locked} {nxt} is about {wins} wins away."
    else:
        return None
    return out


def until(s: str | None) -> str | None:
    t = parse_time(s)
    if t is None:
        return None
    d = t - time.time()
    if d <= 0:
        return "now"
    h = int(d // 3600)
    return f"{h // 24}d {h % 24}h" if h >= 24 else f"{h}h {int(d % 3600 // 60)}m"


class Economy:
    def __init__(self, store: Store, loc: ClientLoc):
        self.s, self.loc = store, loc

    def inventory(self) -> dict | None:
        r = self.s.one("select * from inventory order by ts desc, id desc limit 1")
        if not r:
            return None
        inv = dict(r)
        inv["tokens"] = jload(r["tokens"], {})
        inv["boosters"] = jload(r["boosters"], [])
        return inv

    def trend(self, days: int = 7) -> dict:
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))
        rows = self.s.q("select ts, gold, gems from inventory where ts>=? order by ts", (since,))
        prev = self.s.one("select gold, gems from inventory where ts<? order by ts desc limit 1", (since,))
        earned_gold = spent_gold = earned_gems = spent_gems = 0
        last = (prev[0], prev[1]) if prev else (rows[0][1], rows[0][2]) if rows else (None, None)
        series = []
        for ts, g, m in rows:
            if last[0] is not None:
                dg, dm = g - last[0], m - last[1]
                earned_gold += max(dg, 0)
                spent_gold += max(-dg, 0)
                earned_gems += max(dm, 0)
                spent_gems += max(-dm, 0)
            last = (g, m)
            series.append({"ts": ts, "gold": g, "gems": m})
        return {"days": days, "gold_earned": earned_gold, "gold_spent": spent_gold, "gems_earned": earned_gems,
                "gems_spent": spent_gems, "series": series[-200:]}

    def periodic(self) -> dict | None:
        p = self.s.get("periodic")
        if not p:
            return None
        out = {"daily_reset_in": until(p.get("daily_reset")), "weekly_reset_in": until(p.get("weekly_reset"))}
        for kind in ("daily", "weekly"):
            chests = p.get(kind) or {}
            seq = p.get(f"{kind}_seq") or 0
            items = []
            for k in sorted(chests, key=lambda x: int(x)):
                c = chests[k] or {}
                lp = c.get("locParams") or {}
                gold = lp.get("number1") if "Gold" in (c.get("headerLocKey") or "") else 0
                items.append({"n": int(k), "gold": gold or 0, "xp": lp.get("number2") or (lp.get("number1") if not gold else 0),
                              "card": "Card" in (c.get("headerLocKey") or "") or "Card" in (c.get("image1") or ""),
                              "done": int(k) <= seq})
            left = [i for i in items if not i["done"]]
            out[kind] = {"seq": seq, "total": len(items), "items": items, "left": len(left),
                         "gold_left": sum(i["gold"] for i in left)}
        # The sequence id counts the wins already rewarded; past the reset time the track starts over.
        for kind in ("daily", "weekly"):
            rt = parse_time(p.get(f"{kind}_reset"))
            if rt is not None and rt < time.time() and kind in out:
                d = out[kind]
                for i in d["items"]:
                    i["done"] = False
                d["left"], d["gold_left"], d["seq"] = d["total"], sum(i["gold"] for i in d["items"]), 0
                d["reset_passed"] = True
        return out

    def quests(self) -> dict:
        q = self.s.get("quests") or {}
        qs = [self.loc.quest(x) for x in q.get("quests") or []]
        return {"quests": qs, "can_swap": q.get("can_swap"), "gold_left": sum(x["gold"] or 0 for x in qs),
                "as_of": self.s.get_ts("quests")}

    def courses(self) -> list[dict]:
        out = []
        for r in self.s.q("select * from courses where event is not null order by coalesce(joined, updated) desc"):
            ev = r["event"] or ""
            if ev in ("Play", "Ladder", "Traditional_Ladder", "Historic_Ladder", "Alchemy_Ladder", "Explorer_Ladder",
                      "Timeless_Ladder", "Alchemy_Play", "Historic_Play", "AIBotMatch") and not r["entry_fee"]:
                continue
            out.append({"course": r["course_id"], "event": ev, "title": self.loc.event_title(ev), "module": r["module"],
                        "wins": r["wins"], "losses": r["losses"], "entry_currency": r["entry_currency"],
                        "entry_fee": r["entry_fee"], "prize_gems": r["prize_gems"], "prize_gold": r["prize_gold"],
                        "prize_boosters": jload(r["prize_boosters"], []), "joined": r["joined"], "claimed": r["claimed"],
                        "deck_name": r["deck_name"], "pool_size": len(jload(r["pool"], []))})
        return out

    def roi(self) -> dict:
        spent = {"Gems": 0, "Gold": 0}
        won_gems = won_gold = packs = 0
        for c in self.courses():
            if c["entry_currency"] in spent and c["entry_fee"]:
                spent[c["entry_currency"]] += c["entry_fee"]
            won_gems += c["prize_gems"] or 0
            won_gold += c["prize_gold"] or 0
            packs += sum(b.get("count") or 0 for b in c["prize_boosters"])
        return {"spent_gems": spent["Gems"], "spent_gold": spent["Gold"], "won_gems": won_gems, "won_gold": won_gold,
                "packs": packs}

    def season(self) -> dict | None:
        s = self.s.get("season")
        if not s:
            return None
        return {**s, "ends_in": until(s.get("end"))}

    def rank(self) -> dict | None:
        r = self.s.one("select * from ranks order by ts desc, id desc limit 1")
        return dict(r) if r else None

    def season_goals(self) -> list[dict]:
        """End-of-season nudges: play a ranked game to qualify, how many wins the next rank class is, or that the
        class you reached is locked in (season rewards go by your highest rank)."""
        se, rows = self.season(), [dict(r) for r in self.s.q("select * from ranks order by ts, id")]
        if not se or not rows:
            return []
        end = parse_time(se.get("end"))
        hours = (end - time.time()) / 3600 if end else None
        if hours is None or hours <= 0 or hours > 24 * 7:
            return []
        rows = [r for r in rows if r.get("season") == se.get("ordinal")] or rows[-1:]
        return [g for g in (season_goal(rows, "c", hours), season_goal(rows, "l", hours)) if g]

    def plan(self, limited_wr: float | None, limited_n: int, inv: dict | None) -> dict:
        """Where gold and gems go furthest at your win rate."""
        wr = limited_wr / 100 if limited_wr is not None and limited_n >= 8 else 0.5
        source = f"your Limited match win rate ({limited_wr}% over {limited_n})" if limited_n >= 8 else \
            "a 50% win rate (not enough Limited history yet)"
        evs = [event_ev(n, wr) for n in EVENTS]
        tips = []
        toks = (inv or {}).get("tokens") or {}
        if toks.get("DraftToken"):
            tips.append(f"You have {toks['DraftToken']} Draft Token(s): free draft entries. Spend them on the most "
                        "expensive draft they're accepted for (Premier/Traditional = 10,000 gold of value each).")
        if toks.get("SealedToken"):
            tips.append(f"You have {toks['SealedToken']} Sealed Token(s): free Sealed entries (12,500 gold each).")
        orbs = sum(v for k, v in toks.items() if k.endswith("_Orb") and isinstance(v, int))
        if orbs:
            tips.append(f"{orbs} unspent Mastery orb(s): spend them on the Mastery page for cards and cosmetics.")
        packs = [b for b in (inv or {}).get("boosters") or []]
        if packs:
            tips.append("Open your unopened packs: they advance the wildcard track and may hold wildcards.")
        gold = (inv or {}).get("gold") or 0
        gems = (inv or {}).get("gems") or 0
        qd = next(e for e in evs if e["event"] == "Quick Draft")
        if gold >= 5000:
            tips.append(f"You can afford {gold // 5000} Quick Draft(s) with gold. At {source}, each returns about "
                        f"{qd['ev_gems']} gems and {qd['ev_packs']} packs, plus ~3 rares/mythics and 40+ cards from "
                        f"the picks. The same 5000 gold buys 5 packs.")
        elif gold:
            tips.append(f"{5000 - gold} more gold to the next Quick Draft (5000).")
        pd = next(e for e in evs if e["event"] == "Premier Draft")
        if gems >= 1500:
            tips.append(f"Spend gems on Premier/Traditional Draft, not packs: Premier returns ~{pd['gem_return_pct']}% "
                        f"of its entry in gems at your win rate, plus packs and picks.")
        elif gems >= 750:
            tips.append("750 gems is a Quick Draft entry; Premier needs 1500.")
        tips.append("Never buy packs with gems (200 gems/pack); drafts give more cards per gem.")
        wt = (inv or {}).get("wc_track")
        if wt is not None:
            nr = WC_RARE_EVERY - (wt % WC_RARE_EVERY) if wt % WC_RARE_EVERY else WC_RARE_EVERY
            tips.append(f"Wildcard track: next rare wildcard in {nr} pack(s), mythic in {WC_MYTHIC_AT - wt} pack(s) "
                        "(opened packs only).")
        v = (inv or {}).get("vault")
        if v is not None:
            tips.append(f"Vault {v:.1f}%: opens at 100% (1 mythic, 2 rare, 3 uncommon wildcards). Duplicate "
                        "commons/uncommons beyond 4 copies fill it.")
        return {"win_rate_source": source, "events": evs, "tips": tips}
