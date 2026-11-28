"""Instant, rule-based analysis shown before (and given to) the AI: draft pick scores and
signals, combat math, lethal checks, mulligan basics and the opponent's possible tricks."""
from __future__ import annotations

import re
from collections import defaultdict

from .cards import CardDB
from .odds import keep_odds
from .ratings import MIN_SAMPLE, rate

# ── draft ───────────────────────────────────────────────────────────────────


def pips(cost: str) -> list[str]:
    out = []
    for sym in re.findall(r"\{([^}]*)\}", cost or ""):
        cols = [c for c in sym.split("/") if c in "WUBRG"]
        if cols:
            out.append("/".join(cols))
    return out


def castable_in(card: dict, colors: str) -> bool:
    return all(any(c in colors for c in p.split("/")) for p in pips(card["cost"]))


def lane(pool: list[dict], ratings: dict | None) -> tuple[str, dict[str, float]]:
    """Your two main colors so far, weighted by card quality."""
    base = (ratings or {}).get("meta", {}).get("baseline_wr") or 55.0
    w: dict[str, float] = defaultdict(float)
    for c in pool:
        g = rate(c, ratings).get("gih_wr")
        val = max(0.5, (g - base + 3)) if g is not None else 1.0
        cols = c["colors"] or ""
        for col in cols:
            w[col] += val / len(cols)
    top = "".join(sorted(w, key=w.get, reverse=True)[:2])
    return "".join(sorted(top, key="WUBRG".index)), dict(w)


def draft_pick(db: CardDB, pack: list[int], pool_ids: list[int], pick_no: tuple[int, int],
               ratings: dict | None, seen: dict | None = None) -> dict:
    pool = [db.card(x) for x in pool_ids]
    base = (ratings or {}).get("meta", {}).get("baseline_wr") or 55.0
    colors, weights = lane(pool, ratings)
    commit = min(1.0, len(pool) / 12)  # how much your colors should matter yet
    rows = []
    for gid in pack:
        c = db.card(gid)
        r = rate(c, ratings)
        g = r.get("gih_wr")
        score = g if g is not None else base - 3
        fit = "any"
        if c["colors"]:
            if len(pool) >= 4 and colors:
                on = castable_in(c, colors)
                half = any(col in colors for col in c["colors"])
                fit = "on" if on else ("half" if half else "off")
                if fit == "off" and len(colors) < 2 and len(c["colors"]) == 1:
                    fit = "open"  # only one main color so far: the second one is still open
                score += {"on": 1.5, "half": 0.0, "open": 0.0, "off": -2.5}[fit] * commit
        if "Land" in c["type"] and not c["colors"] and "Basic" in c["type"]:
            score -= 20
        rows.append({"id": gid, "name": c["name"], "cost": c["cost"], "rarity": c["rarity"], "colors": c["colors"],
                     "type": c["type"], "gih": g, "iwd": r.get("iwd"), "ata": r.get("ata"),
                     "low_sample": bool(r) and r.get("gih_n", 0) < MIN_SAMPLE, "fit": fit, "score": round(score, 1),
                     "text": c["text"], "pt": c["pt"]})
    rows.sort(key=lambda x: x["score"], reverse=True)
    pk, pi = pick_no
    wheel = []
    if len(pack) > 8:
        wheel = [x["name"] for x in rows if x.get("ata") and x["ata"] >= pi + 8][:4]
    return {"rows": rows, "lane": colors, "lane_weights": {k: round(v, 1) for k, v in weights.items()},
            "pool_size": len(pool), "likely_wheel": wheel, "baseline": base,
            "signals": signals(db, seen or {}, ratings, base)}


def signals(db: CardDB, seen: dict, ratings: dict | None, base: float) -> list[str]:
    if not ratings:
        return []
    late = defaultdict(int)
    for (pk, pi), cards in seen.items():
        if pi < 5:
            continue
        for x in cards:
            c = db.card(x)
            r = rate(c, ratings)
            if r.get("gih_wr") and r["gih_wr"] >= base + 2 and r.get("gih_n", 0) >= MIN_SAMPLE:
                for col in c["colors"]:
                    late[col] += 1
    if not late:
        return []
    return [f"strong {col} cards seen at pick 5+: {n}" for col, n in sorted(late.items(), key=lambda t: -t[1])]


def pool_summary(db: CardDB, pool_ids: list[int], ratings: dict | None) -> dict:
    cards = [db.card(x) for x in pool_ids]
    curve = defaultdict(int)
    for c in cards:
        if "Land" not in c["type"]:
            curve[min(c["cmc"], 6)] += 1
    return {"count": len(cards), "creatures": sum("Creature" in c["type"] for c in cards),
            "curve": dict(sorted(curve.items())), "lane": lane(cards, ratings)[0]}


# ── game ────────────────────────────────────────────────────────────────────


def _kw(o, k):
    return k in o.get("keywords", [])


def can_block(blocker: dict, attacker: dict) -> bool:
    if blocker.get("tapped") or "power" not in blocker:
        return False
    if _kw(attacker, "Flying") and not (_kw(blocker, "Flying") or _kw(blocker, "Reach")):
        return False
    return True


def fight(att: dict, blk: dict) -> tuple[bool, bool]:
    """(attacker dies, blocker dies) for a one-on-one block, honoring first strike and deathtouch."""
    ap, at = att.get("power", 0), att.get("toughness", 0) - att.get("damage", 0)
    bp, bt = blk.get("power", 0), blk.get("toughness", 0) - blk.get("damage", 0)
    a_kills = ap > 0 and (ap >= bt or _kw(att, "Deathtouch"))
    b_kills = bp > 0 and (bp >= at or _kw(blk, "Deathtouch"))
    a_fs = _kw(att, "First strike") or _kw(att, "Double strike")
    b_fs = _kw(blk, "First strike") or _kw(blk, "Double strike")
    if _kw(att, "Indestructible"):
        b_kills = False
    if _kw(blk, "Indestructible"):
        a_kills = False
    if a_fs and not b_fs and a_kills:
        return False, True
    if b_fs and not a_fs and b_kills:
        return True, False
    return b_kills, a_kills


def pt(o):
    return f"{o.get('power', 0)}/{o.get('toughness', 0)}"


def _through(attackers: list[dict], blockers: list[dict]) -> int:
    """Damage that gets through if the defender blocks the biggest attackers it legally can, one blocker each
    (chump blocks included). Ignores tricks, removal, lifegain and trample: a quick bound, not a proof."""
    left = sorted(attackers, key=lambda a: a.get("power", 0), reverse=True)
    free = [b for b in blockers if not b.get("tapped")]
    unblocked = 0
    for a in left:
        b = next((b for b in free if can_block(b, a)), None)
        if b is not None and not _kw(a, "Trample"):
            free.remove(b)
        else:
            unblocked += a.get("power", 0) * (2 if _kw(a, "Double strike") else 1)
    return unblocked


def concede_check(s: dict) -> dict | None:
    """Is this game very likely lost? True when, on the current board, the opponent's next attack kills you even
    after your best blocks, and you can't kill them first. The AI weighs your hand and draws (outs) before saying
    to concede; this only raises the question."""
    me, opp = s["me"], s["opp"]
    life, their_life = me.get("life"), opp.get("life")
    p = s.get("pending") or {}
    if s.get("over") or not life or not their_life or p.get("type") in ("MulliganReq", "ChooseStartingPlayerReq"):
        return None
    mine = [o for o in me["permanents"] if "power" in o and not _kw(o, "Defender")]
    theirs = [o for o in opp["permanents"] if "power" in o and not _kw(o, "Defender")]
    my_blk = [o for o in me["permanents"] if "power" in o]
    their_blk = [o for o in opp["permanents"] if "power" in o]
    my_turn = s["active"] == "me"
    before_combat = s["phase"] in ("Beginning", "Main1") or (s["phase"] == "Combat" and s.get("step") in ("BeginCombat", "DeclareAttack"))
    if my_turn:
        # Their next attack: everything they have (it untaps), into your creatures that stay untapped.
        incoming, my_blockers = theirs, [o for o in my_blk if not o.get("tapped")]
        # Your best shot first: this turn's attack if combat hasn't happened, else none before theirs.
        mine_now = [o for o in mine if not o.get("tapped") and not o.get("sick")] if before_combat else []
        my_shot = _through(mine_now, [dict(o, tapped=False) for o in their_blk])
    else:
        if before_combat:  # their attack this turn: untapped creatures that can attack
            incoming = [o for o in theirs if not o.get("tapped") and not o.get("sick")]
        elif s["phase"] == "Combat":
            incoming = [o for o in theirs if o.get("attacking")]
        else:
            return None  # their combat is over; your turn comes first
        my_blockers = [o for o in my_blk if not o.get("tapped")]
        my_shot = 0
    through = _through(incoming, my_blockers)
    if through < life or my_shot >= their_life:
        return None
    return {"through": through, "life": life, "hand": me.get("hand", 0), "open_mana": me.get("open_mana", 0),
            "my_shot": my_shot, "their_life": their_life,
            "note": (f"Concede check: their {'attack' if not my_turn else 'next attack'} deals about {through} after your "
                     f"best blocks vs your {life} life, and you can't deal {their_life} first. Only outs: removal, a "
                     f"sweeper, lifegain or a fog from your {me.get('hand', 0)} card(s) in hand or your next draw.")}


def game_analysis(db: CardDB, s: dict, ratings: dict | None, limited: bool, set_code: str | None) -> dict:
    me, opp = s["me"], s["opp"]
    notes: list[str] = []
    out: dict = {"notes": notes}
    my_cr = [o for o in me["permanents"] if "power" in o]
    opp_cr = [o for o in opp["permanents"] if "power" in o]
    by_id = {o["id"]: o for o in my_cr + opp_cr}
    notes.append(f"Opponent has {opp['open_mana']} untapped land(s)"
                 + (f" ({opp['open_colors']})" if opp["open_colors"] else "") + f", {opp['hand']} card(s) in hand.")
    p = s.get("pending") or {}
    ptype = p.get("type")

    # Clock: how many turns each side needs on the current board.
    my_power = sum(o.get("power", 0) for o in my_cr if not _kw(o, "Defender"))
    opp_power = sum(o.get("power", 0) for o in opp_cr if not _kw(o, "Defender"))
    if (opp.get("life") or 0) > 0 and my_power:
        notes.append(f"Your board has {my_power} power vs their {opp['life']} life "
                     f"(~{-(-opp['life'] // my_power)} turns unblocked).")
    if (me.get("life") or 0) > 0 and opp_power:
        notes.append(f"Their board has {opp_power} power vs your {me['life']} life "
                     f"(~{-(-me['life'] // opp_power)} turns unblocked).")

    cc = concede_check(s)
    if cc:
        out["concede"] = cc
        notes.append(cc["note"])

    lib = s.get("library")
    if ptype == "MulliganReq" and lib:
        hand_lands = sum(1 for o in s.get("hand", []) if "Land" in o["type"] and "Creature" not in o["type"])
        lib_lands = next((g["n"] for g in lib["groups"] if g["kind"] == "Land"), 0)
        k = keep_odds(hand_lands, lib["size"], lib_lands)
        notes.append(f"This hand has {hand_lands} land(s); {lib_lands} lands left in {lib['size']} cards. "
                     f"3rd land drop on time: {k['t3_play']}% on the play, {k['t3_draw']}% on the draw; "
                     f"4th: {k['t4_play']}% / {k['t4_draw']}%.")

    if ptype == "DeclareAttackersReq":
        atk = [by_id[i] for i in p.get("attackers", []) if i in by_id]
        blockers = [o for o in opp_cr if not o.get("tapped")]
        total = sum(a.get("power", 0) for a in atk)
        if opp.get("life") is not None and total >= opp["life"]:
            notes.append(f"LETHAL if unblocked: {total} damage vs {opp['life']} life.")
        rows = []
        for a in atk:
            legal = [b for b in blockers if can_block(b, a)]
            res = [(b, *fight(a, b)) for b in legal]
            if not legal:
                verdict = "no blocker can stop it"
            elif all(not ad for _, ad, _ in res):
                verdict = "survives any single block"
            elif any(ad and not bd for _, ad, bd in res):
                bad = [b["name"] for b, ad, bd in res if ad and not bd]
                verdict = "dies for free to " + ", ".join(bad)
            else:
                verdict = "trades at worst"
            rows.append({"name": a["name"], "pt": pt(a), "verdict": verdict,
                         "blockers": [f"{b['name']} {pt(b)}: " + ("trade" if ad and bd else "you die" if ad else
                                                                 "they die" if bd else "bounce") for b, ad, bd in res]})
        out["attack"] = rows
        # Crack-back if everything attacks: their untapped-next-turn creatures vs your life.
        if me.get("life") and opp_power >= me["life"]:
            notes.append(f"Careful: their creatures have {opp_power} power vs your {me['life']} life; "
                         f"keep enough blockers back.")
    elif ptype == "DeclareBlockersReq":
        attackers = {i: by_id[i] for b in p.get("blocks", []) for i in b.get("attackers", []) if i in by_id}
        attackers.update({o["id"]: o for o in opp_cr if o.get("attacking")})
        at_you = [a for a in attackers.values() if a.get("attacking_target") in (None, "you")]
        incoming = sum(a.get("power", 0) for a in at_you)
        if me.get("life") is not None:
            left = me["life"] - incoming
            notes.append(f"Unblocked you take {incoming} and go to {left}." + (" THAT IS LETHAL." if left <= 0 else ""))
        for a in attackers.values():
            if a.get("attacking_target") not in (None, "you", "opponent"):
                notes.append(f"{a['name']} ({pt(a)}) is attacking your {a['attacking_target']}.")
        rows = []
        for b in p.get("blocks", []):
            bl = by_id.get(b.get("blocker"))
            if not bl:
                continue
            opts = []
            for ai in b.get("attackers", []):
                a = by_id.get(ai)
                if a:
                    ad, bd = fight(a, bl)
                    opts.append(f"vs {a['name']} {pt(a)}: " + ("trade" if ad and bd else "you kill it" if ad else
                                                              "your blocker dies (chump)" if bd else "nothing dies"))
            rows.append({"name": bl["name"], "pt": pt(bl), "options": opts})
        out["block"] = rows
    elif ptype == "MulliganReq":
        hand = s.get("hand", [])
        lands = sum("Land" in h["type"] for h in hand)
        spells = [h for h in hand if "Land" not in h["type"]]
        cheap = sum(1 for h in spells if (db.card(h["grpId"])["cmc"] if h.get("grpId") else 9) <= 3)
        n = len(hand)
        ok = (2 <= lands <= 5) if n >= 7 else (1 <= lands <= 4)
        notes.append(f"Hand: {lands} land(s), {len(spells)} spell(s), {cheap} costing 3 or less. "
                     f"Rule of thumb: {'keepable' if ok else 'mulligan'}" + (" (check colors)." if ok else "."))
        out["mulligan"] = {"lands": lands, "spells": len(spells), "cheap": cheap, "rule": "keep" if ok else "mull"}

    if limited and set_code and (s["active"] == "opp" or ptype in ("DeclareAttackersReq", "DeclareBlockersReq")):
        out["tricks"] = possible_tricks(db, s, ratings, set_code)
        if out["tricks"]:
            notes.append(f"Instant-speed cards in their colors they could cast now: "
                         + ", ".join(t["name"] for t in out["tricks"][:5]) + ".")
    return out


def opp_colors(db: CardDB, s: dict) -> str:
    cols = set()
    for o in s["opp"]["permanents"]:
        cols.update(db.card(o["grpId"])["colors"] if o.get("grpId") else "")
    for land in s["opp"]["lands"]:
        nm = land.replace(" (tapped)", "")
        for k, col in (("Plains", "W"), ("Island", "U"), ("Swamp", "B"), ("Mountain", "R"), ("Forest", "G")):
            if k in nm:
                cols.add(col)
    return "".join(c for c in "WUBRG" if c in cols)


def possible_tricks(db: CardDB, s: dict, ratings: dict | None, set_code: str) -> list[dict]:
    """Instants/flash cards from this set that the opponent could cast with their open mana and colors."""
    open_n, open_cols = s["opp"]["open_mana"], s["opp"]["open_colors"] or opp_colors(db, s)
    if open_n <= 0:
        return []
    out = []
    for c in db.set_cards(set_code):
        instant = "Instant" in c["type"] or "Flash" in c.get("keywords", [])
        if not instant or c["cmc"] > open_n or c["rarity"] in ("T", "L", "?"):
            continue
        if not castable_in(c, open_cols):
            continue
        r = rate(c, ratings)
        out.append({"name": c["name"], "cost": c["cost"], "rarity": c["rarity"], "gih": r.get("gih_wr"),
                    "text": c["text"][:160]})
    rar = {"C": 0, "U": 1, "R": 2, "M": 3}
    out.sort(key=lambda t: (-(t["gih"] or 0), rar.get(t["rarity"], 4)))
    return out[:8]
