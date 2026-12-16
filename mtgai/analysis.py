"""Instant, rule-based analysis shown before (and given to) the AI: draft pick scores and
signals, combat math, lethal checks, mulligan basics and the opponent's possible tricks."""
from __future__ import annotations

import re
from collections import defaultdict

from .cards import CardDB, is_removal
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
                     "type": c["type"], "gih": g, "est": r.get("est"), "iwd": r.get("iwd"), "ata": r.get("ata"),
                     "low_sample": bool(r) and not r.get("est") and r.get("gih_n", 0) < MIN_SAMPLE, "fit": fit, "score": round(score, 1),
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
        legal = [b for b in free if can_block(b, a)]
        need = 2 if _kw(a, "Menace") else 1
        if len(legal) >= need and not _kw(a, "Trample"):
            for b in legal[:need]:
                free.remove(b)
        else:
            unblocked += a.get("power", 0) * (2 if _kw(a, "Double strike") else 1)
    return unblocked


KW_GAINS = ("menace", "flying", "trample", "first strike", "double strike", "deathtouch", "lifelink",
            "indestructible", "hexproof", "vigilance")
_POWER_GATE = re.compile(r"total power (\d+) or greater")
_PUMP = re.compile(r"(target creature you control|target attacking creature|attacking creatures you control|"
                   r"creatures you control|each attacking creature|this creature|it) gets? \+(\d+)/\+(\d+)")
_GAINS = re.compile(r"gains? ([a-z ,]+?)(?: until end of turn|\.|$)")
_COUNTER = re.compile(r"put (a|two|three) \+1/\+1 counters? on (target creature|target attacking creature|each attacking creature)")


def combat_boosts(side: dict) -> list[dict]:
    """Pumps a player's permanents give when they attack: beginning-of-combat and 'whenever you attack /
    this creature attacks' triggers, read from card text. Arena's power and toughness already include static
    anthems, so only these temporary boosts are missing from the board numbers."""
    total = sum(o.get("power", 0) for o in side["permanents"] if "power" in o)
    out = []
    for o in side["permanents"]:
        for clause in (o.get("text") or "").split(" / "):  # one ability each; its sentences stay together
            low = clause.lower()
            combat = "at the beginning of combat on your turn" in low
            attack = "whenever you attack" in low or "whenever this creature attacks" in low or \
                f"whenever {o['name'].split(',')[0].lower()} attacks" in low
            if not (combat or attack):
                continue
            gate = _POWER_GATE.search(low)
            if gate and total < int(gate.group(1)):
                continue
            m, c = _PUMP.search(low), _COUNTER.search(low)
            if not m and not c:
                continue
            who = (m.group(1) if m else c.group(2))
            power = int(m.group(2)) if m else {"a": 1, "two": 2, "three": 3}[c.group(1)]
            tough = int(m.group(3)) if m else power
            gains = []
            g = _GAINS.search(low[m.end():] if m else low)
            if g:
                gains = [k for k in KW_GAINS if k in g.group(1)]
            # 'gains menace if ... total power N' can be a separate sentence gate
            if "gains menace" in low and "menace" not in gains:
                gains.append("menace")
            scope = "all" if who in ("attacking creatures you control", "creatures you control", "each attacking creature") \
                else "self" if who in ("this creature", "it") else "one"
            out.append({"source": o["name"], "id": o.get("id"), "power": power, "toughness": tough, "gains": gains, "scope": scope,
                        "when": "beginning of combat" if combat else "on attack"})
    return out


def pending_boosts(s: dict) -> list[dict]:
    """The opponent's combat boosts that haven't happened yet. Once a pump resolves, Arena's power and toughness
    already include it, so adding it again would count their buffed creatures twice."""
    boosts = combat_boosts(s["opp"])
    if s.get("active") != "opp" or not boosts:
        return boosts
    phase = s.get("phase")
    waiting = {(x.get("name") or "").removeprefix("ability of ") for x in s.get("stack") or [] if x.get("who") == "opp"}
    attacked = any(o.get("attacking") for o in s["opp"]["permanents"])
    after_combat = phase in ("Main2", "Ending")

    def done(b):
        if b["source"] in waiting:
            return False  # the trigger is on the stack: not in the numbers yet
        if b["when"] == "beginning of combat":
            return phase == "Combat" or after_combat
        return attacked or after_combat
    return [b for b in boosts if not done(b)]


_ENTERS = re.compile(r"whenever (?:this creature or )?another [a-z -]+? (?:you control )?enters")
_GROW_SELF = re.compile(r"(?:this creature|it) gets \+(\d+)/\+(\d+)")
_GROW_ONE = re.compile(r"target creature you control gets \+(\d+)/\+(\d+)")
_GROW_ALL = re.compile(r"(?:other )?creatures you control get \+(\d+)/\+(\d+)")


def enter_growth(side: dict) -> list[dict]:
    """A player's creatures that grow whenever another creature enters on their side (Bristlebane Battler losing a
    -1/-1 counter, Kinsbaile Aspirant's +1/+1, Thoughtweft Lieutenant's pump). Each creature they cast before
    attacking makes their attack bigger than the board shows."""
    out = []
    for o in side["permanents"]:
        for clause in (o.get("text") or "").split(" / "):
            low = clause.lower()
            if not _ENTERS.search(low):
                continue
            g = {"source": o["name"], "id": o.get("id"), "trample": "gains trample" in low}
            if "remove a -1/-1 counter from this creature" in low:
                left = sum(int(c.split()[0]) for c in o.get("counters", []) if "-1/-1" in c and c.split()[0].isdigit())
                if left:
                    out.append(dict(g, scope="self", power=1, toughness=1, max=left))
            elif m := _GROW_ONE.search(low):
                out.append(dict(g, scope="one", power=int(m.group(1)), toughness=int(m.group(2))))
            elif m := _GROW_ALL.search(low):
                out.append(dict(g, scope="all", power=int(m.group(1)), toughness=int(m.group(2))))
            elif "put a +1/+1 counter on this creature" in low or "put a +1/+1 counter on it" in low:
                out.append(dict(g, scope="self", power=1, toughness=1))
            elif m := _GROW_SELF.search(low):
                out.append(dict(g, scope="self", power=int(m.group(1)), toughness=int(m.group(2))))
    return out


def grown(attackers: list[dict], growth: list[dict], casts: int) -> list[dict]:
    """Attackers after `casts` more creatures enter on their side first."""
    att = [dict(a, keywords=list(a.get("keywords", []))) for a in attackers]
    if not att:
        return att
    for g in growth:
        for _ in range(min(casts, g.get("max", casts))):
            targets = att if g["scope"] == "all" else [a for a in att if a.get("id") == g["id"]] if g["scope"] == "self" \
                else [max(att, key=lambda a: a.get("power", 0))]
            for a in targets:
                a["power"] = a.get("power", 0) + g["power"]
                a["toughness"] = a.get("toughness", 0) + g["toughness"]
                if g["trample"] and "Trample" not in a["keywords"]:
                    a["keywords"].append("Trample")
    return att


def swing_back(s: dict, attackers: list[dict], home: list[dict], boosts: list[dict]) -> tuple[int, int, str]:
    """Their next attack into `home`: on the board as it is, and if they first cast creatures from hand that make
    their board grow. Returns (now, with casts, explanation)."""
    att = boosted(attackers, boosts)
    now = _through(att, home)
    growth = enter_growth(s["opp"])
    casts = min(s["opp"].get("hand", 0), 2)
    if not growth or not casts:
        return now, now, ""
    more = _through(grown(att, growth, casts), home)
    if more <= now:
        return now, now, ""
    names = ", ".join(dict.fromkeys(g["source"] for g in growth))
    return now, more, f"about {more} if they cast {casts} creature{'s' if casts > 1 else ''} first, since {names} get bigger whenever a creature enters"


def boosted(attackers: list[dict], boosts: list[dict]) -> list[dict]:
    """Attackers with the opponent's combat boosts applied (single-target ones on the biggest attacker)."""
    att = [dict(a, keywords=list(a.get("keywords", []))) for a in attackers]
    if not att:
        return att
    for b in boosts:
        if b["scope"] == "all":
            targets = att
        elif b["scope"] == "self":
            targets = [a for a in att if a.get("id") == b["id"]]
        else:
            targets = [max(att, key=lambda a: a.get("power", 0))]
        for a in targets:
            a["power"] = a.get("power", 0) + b["power"]
            a["toughness"] = a.get("toughness", 0) + b.get("toughness", 0)
            for k in b["gains"]:
                name = k.capitalize() if k != "first strike" else "First strike"
                if name not in a["keywords"]:
                    a["keywords"].append(name)
    return att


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
    through = _through(boosted(incoming, pending_boosts(s)), my_blockers)
    if through < life or my_shot >= their_life:
        return None
    return {"through": through, "life": life, "hand": me.get("hand", 0), "open_mana": me.get("open_mana", 0),
            "my_shot": my_shot, "their_life": their_life,
            "note": (f"Concede check: their {'attack' if not my_turn else 'next attack'} deals about {through} after your "
                     f"best blocks vs your {life} life, and you can't deal {their_life} first. Only outs: removal, a "
                     f"sweeper, lifegain or a fog from your {me.get('hand', 0)} card(s) in hand or your next draw.")}


def concession(s: dict) -> dict:
    """The board when you conceded, and how lost it was: 'dead' (their next attack kills you after your best
    blocks and you can't win first), 'early' (turn 3 or before), 'mana' (4+ lands behind, or 3 or fewer by turn 8),
    'behind' (they kill you within two or three turns while you can't race, or a big life and board gap) or 'open'
    (none of those: the game wasn't clearly lost)."""
    me, opp = s["me"], s["opp"]
    mine = [o for o in me["permanents"] if "power" in o and not _kw(o, "Defender")]
    theirs = [o for o in opp["permanents"] if "power" in o and not _kw(o, "Defender")]
    untap = lambda L: [dict(o, tapped=False) for o in L]
    life, their_life = me.get("life") or 0, opp.get("life") or 0
    their_hit = _through(boosted(theirs, pending_boosts(s)), untap([o for o in me["permanents"] if "power" in o]))
    my_hit = _through(mine, untap([o for o in opp["permanents"] if "power" in o]))
    clock = lambda hp, dmg: -(-hp // dmg) if dmg > 0 and hp > 0 else None
    their_clock, my_clock = clock(life, their_hit), clock(their_life, my_hit)
    dead = concede_check(dict(s, over=False, pending=None)) is not None
    lands = lambda side: side.get("lands_total", 0)
    power = lambda L: sum(o.get("power", 0) for o in L)
    if dead:
        kind = "dead"
    elif s.get("turn", 0) <= 3:
        kind = "early"
    elif me.get("lands_total") is not None and opp.get("lands_total") is not None and \
            (lands(me) <= lands(opp) - 4 or (s.get("turn", 0) >= 8 and lands(me) <= 3)):
        kind = "mana"
    elif (their_clock is not None and their_clock <= 2 and (my_clock is None or my_clock >= their_clock + 2)) or \
            (their_clock is not None and their_clock <= 3 and my_clock is None and power(theirs) >= 2 * max(1, power(mine))) or \
            (their_life - life >= 10 and power(theirs) >= 2 * max(1, power(mine))):
        kind = "behind"
    else:
        kind = "open"
    return {"kind": kind, "turn": s.get("turn"), "life": life, "their_life": their_life, "hand": me.get("hand", 0),
            "their_hand": opp.get("hand", 0), "power": power(mine), "their_power": power(theirs),
            "lands": lands(me), "their_lands": lands(opp), "their_clock": their_clock, "my_clock": my_clock,
            "creatures": len(mine), "their_creatures": len(theirs)}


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

    boosts = pending_boosts(s)
    if boosts:
        out["boosts"] = boosts
        notes.append("Their attack boosts (not in the power shown): " + "; ".join(
            f"{b['source']} {b['when']}: +{b['power']}/+{b['toughness']}" + (f" and {', '.join(b['gains'])}" if b["gains"] else "")
            + {"all": " to each attacker", "self": " to itself", "one": " to one creature"}[b["scope"]] for b in boosts) + ".")
    if s["active"] == "me" and me.get("life") and opp_cr and ptype not in ("MulliganReq", "ChooseStartingPlayerReq"):
        # Their next attack, boosts included, into everything you could keep back.
        home = [dict(o, tapped=False) for o in my_cr] if s["phase"] in ("Beginning", "Main1") else [o for o in my_cr if not o.get("tapped")]
        nxt, more, why = swing_back(s, [o for o in opp_cr if not _kw(o, "Defender")], home, boosts)
        if why and more >= me["life"] > nxt:
            notes.append(f"Careful: their next attack gets about {nxt} through on the board as it is, but {why}, "
                         f"vs your {me['life']} life.")
        elif nxt >= me["life"]:
            notes.append(f"Careful: their next attack{' with those boosts' if boosts else ''} gets about {nxt} through even "
                         f"if {'you keep every creature back' if s['phase'] in ('Beginning', 'Main1') else 'your untapped creatures block'}"
                         f", vs your {me['life']} life.")
        elif nxt and me["life"] - nxt <= 5:
            notes.append(f"Their next attack{' with those boosts' if boosts else ''} gets about {nxt} through "
                         f"{'if you keep every creature back' if s['phase'] in ('Beginning', 'Main1') else 'your untapped blockers'}"
                         f" (you'd go to {me['life'] - nxt}); every creature you tap or lose makes it worse.")

    if s["active"] == "me" and s["phase"] in ("Beginning", "Main1") and opp.get("life") \
            and ptype not in ("MulliganReq", "ChooseStartingPlayerReq"):
        # This turn's attack, worked out before the AI plans it: is there lethal on board, and what swings back?
        ready = [o for o in my_cr if not o.get("tapped") and (not o.get("sick") or _kw(o, "Haste"))
                 and not _kw(o, "Defender") and o.get("power", 0) > 0]
        if ready:
            dmg = _through(ready, [o for o in opp_cr if not o.get("tapped")])
            home = [o for o in my_cr if o not in ready or _kw(o, "Vigilance")]
            back, more, why = swing_back(s, [o for o in opp_cr if not _kw(o, "Defender")], home, boosts) \
                if me.get("life") else (0, 0, "")
            out["alpha"] = {"through": dmg, "back": back, "back_with_casts": more}
            if dmg >= opp["life"]:
                notes.append(f"LETHAL ON BOARD: attacking with everything that can attack gets about {dmg} through their "
                             f"best blocks vs their {opp['life']} life (before tricks, removal or fogs). Check it first.")
            else:
                notes.append(f"All-out attack now: about {dmg} gets past their best blocks (they'd go to "
                             f"{opp['life'] - dmg}); their swing back into what stays home is about {back} vs your "
                             f"{me['life']} life" + (f", or {why}" if why else "")
                             + (", WHICH WOULD KILL YOU: keep blockers back." if back >= me["life"] else
                                ", WHICH COULD KILL YOU: keep blockers back unless this attack wins." if more >= me["life"] else "."))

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
        if me.get("life") and opp_cr:
            home = [o for o in my_cr if o not in atk or _kw(o, "Vigilance")]
            back, more, why = swing_back(s, [o for o in opp_cr if not _kw(o, "Defender")], home, boosts)
            if more >= me["life"]:
                notes.append(f"Careful: if all of these attack, their swing back gets about {back} past what stays home"
                             + (f", {why}" if why else "") + f", vs your {me['life']} life. Keep enough blockers back.")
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
                    over = max(0, a.get("power", 0) - (bl.get("toughness", 0) - bl.get("damage", 0))) if _kw(a, "Trample") else 0
                    opts.append(f"vs {a['name']} {pt(a)}: " + ("trade" if ad and bd else "you kill it" if ad else
                                                              "your blocker dies (chump)" if bd else "nothing dies")
                                + (f", {over} tramples over" if over else ""))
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

    yard = graveyard_reach(s)
    if yard:
        notes.append(yard)

    ans = answers(db, s, ratings if limited else None)
    if ans:
        out["answers"] = ans
        if ans.get("note"):
            notes.append(ans["note"])

    my_spell = s["active"] == "me" and ptype in ("ActionsAvailableReq", "SelectTargetsReq")
    if limited and set_code and (s["active"] == "opp" or my_spell or ptype in ("DeclareAttackersReq", "DeclareBlockersReq")):
        out["tricks"] = possible_tricks(db, s, ratings, set_code, protect_first=my_spell)
        if out["tricks"]:
            prot = [t["name"] for t in out["tricks"] if t.get("protects")]
            notes.append(f"Instant-speed cards in their colors they could cast now: "
                         + ", ".join(t["name"] for t in out["tricks"][:5]) + "."
                         + (f" Before you target their creature, note {', '.join(prot[:3])} can protect it in response."
                            if my_spell and prot else ""))
    return out


# "any creature card in a graveyard", "from a graveyard", "each player's graveyard", "all graveyards": either side.
ANY_YARD = re.compile(r"\b(?:in|from|into) (?:a|any|target) graveyard|each player's graveyard|all graveyards"
                      r"|each player returns[^.]*graveyard", re.I)


def graveyard_reach(s: dict) -> str | None:
    """Cards you hold or control that can use a creature card from EITHER graveyard (Superior Spider-Man, Ardyn,
    reanimate-anything effects), with the biggest candidates on each side, so the advice doesn't stop at your own."""
    me, opp = s["me"], s["opp"]
    p = s.get("pending") or {}
    src = (p.get("source") or "").split(" (", 1)[0]
    mine = [o for o in list(s.get("hand") or []) + list(me["permanents"])
            + [x for x in s.get("stack") or [] if x.get("who") == "me"]
            if ANY_YARD.search(o.get("text") or "") or (src and o["name"] == src and "graveyard" in (o.get("text") or ""))]
    names = list(dict.fromkeys(o["name"] for o in mine))
    if not names or not (me.get("graveyard_creatures") or opp.get("graveyard_creatures")):
        return None

    def best(side: dict) -> str:
        cards = {o["name"]: o for o in side.get("graveyard_creatures") or []}
        top = sorted(cards.values(), key=lambda o: -(o.get("power", 0) + o.get("toughness", 0)))[:5]
        return ", ".join(o["name"] + (f" {pt(o)}" if "power" in o else "")
                         + (f" [{', '.join(o['keywords'])}]" if o.get("keywords") else "") for o in top) or "none"

    return (f"{', '.join(names)} can use a creature card from EITHER graveyard. Yours: {best(me)}. "
            f"Opponent's: {best(opp)}. Weigh their creatures too (taking one also keeps it from them).")


def threats(db: CardDB, s: dict, ratings: dict | None) -> list[dict]:
    """Their creatures ranked by how badly they need an answer: power, evasion, combat keywords and (in Limited)
    the card's 17lands rating."""
    out = []
    for o in s["opp"]["permanents"]:
        if "power" not in o or o.get("token"):
            continue
        sc = (o.get("power") or 0) + 0.3 * (o.get("toughness") or 0)
        sc += 2 if _kw(o, "Flying") else 0
        sc += sum(1 for k in ("Trample", "Menace", "Lifelink", "Deathtouch", "Double strike", "First strike") if _kw(o, k))
        if ratings and o.get("grpId"):
            g = rate(db.card(o["grpId"]), ratings).get("gih_wr")
            if g:
                sc += (g - 55) / 2
        kws = [k for k in ("Flying", "Trample", "Menace", "Lifelink", "Deathtouch") if _kw(o, k)]
        out.append({"name": o["name"], "pt": pt(o), "kw": kws, "score": round(sc, 1)})
    out.sort(key=lambda x: -x["score"])
    return out[:3]


def answers(db: CardDB, s: dict, ratings: dict | None) -> dict | None:
    """Removal in your hand and left in your library, their biggest threats, and a warning before you spend your
    last answer. Only on your own decisions, and only when your deck list is known."""
    lib = s.get("library") or {}
    la = lib.get("answers")
    p = s.get("pending") or {}
    if not la or not la.get("deck") or s.get("active") != "me" or p.get("type") not in ("ActionsAvailableReq", "SelectTargetsReq"):
        return None
    hand = [h["name"] for h in s.get("hand", []) if h.get("grpId") and is_removal(db.card(h["grpId"]))]
    th = threats(db, s, ratings)
    out = {"hand": hand, "library": la["n"], "next": la["next"], "two": la["two"], "deck": la["deck"],
           "threats": th}
    src = (p.get("source") or "").split(" (", 1)[0]
    casting_removal = p.get("type") == "SelectTargetsReq" and bool(p.get("source_grp")) and is_removal(db.card(p["source_grp"]))
    tline = ", ".join(f"{t['name']} {t['pt']}" + (f" ({', '.join(t['kw'])})" if t["kw"] else "") for t in th[:2])
    lib_part = (f"{la['n']} more in your library ({la['next']}% to draw one next turn, {la['two']}% within two)"
                if la["n"] else "none left in your library")
    if casting_removal and not hand and th:
        out["last"] = True
        out["note"] = (f"Answers: this {src} is your last removal in hand; {lib_part}. Their biggest threats: {tline}. "
                       f"Spend it on a lesser creature only if that wins the game or saves you.")
    elif th and (hand or not la["n"]):
        out["note"] = (f"Answers: removal in hand: {', '.join(hand) or 'none'}; {lib_part}."
                       + (f" Their biggest threats: {tline}." if th else ""))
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


PROTECT = re.compile(r"hexproof|indestructible|protection from|counter target|phase out|return target creature you control", re.I)


def possible_tricks(db: CardDB, s: dict, ratings: dict | None, set_code: str, protect_first: bool = False) -> list[dict]:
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
                    "text": c["text"][:160], "protects": bool(PROTECT.search(c["text"]))})
    rar = {"C": 0, "U": 1, "R": 2, "M": 3}
    out.sort(key=lambda t: (not (protect_first and t["protects"]), -(t["gih"] or 0), rar.get(t["rarity"], 4)))
    return out[:8]


def hard_spot(s: dict) -> bool:
    """A decision worth more thinking time: lethal or a deadly swing on board, a concede check, low life, or a big
    board. About one decision in six; the rest stay on the fast setting."""
    an = s.get("analysis") or {}
    p = (s.get("pending") or {}).get("type")
    if p not in ("ActionsAvailableReq", "DeclareAttackersReq", "DeclareBlockersReq"):
        return False
    if s.get("active") != "me" and p == "ActionsAvailableReq":
        return False
    notes = " ".join(an.get("notes", []))
    if re.search(r"LETHAL|WOULD KILL YOU|COULD KILL YOU|Careful:|Concede check", notes):
        return True
    n = sum("power" in o for side in (s["me"], s["opp"]) for o in side["permanents"])
    return n >= 7 or 0 < (s["me"].get("life") or 99) <= 7

