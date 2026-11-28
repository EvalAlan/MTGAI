"""Advice tracking: after each game, compare every in-game recommendation with what you actually did,
then add it up across games (how often you follow the advice, and how games went when you did or didn't).

What can be checked from the log: mulligans (opening hand size), attacks and blocks (which of your creatures
attacked or blocked that turn), the cards the advice told you to cast or play (whether you cast them that
turn), and concessions. Target and order choices aren't checked."""
from __future__ import annotations

import re
import time

NEG_BEFORE = re.compile(r"\b(don't|do not|not|never|hold|keep|save|without|instead of)\b[^.;,]{0,25}$", re.I)
NEG_AFTER = re.compile(r"^[^.;,]{0,6}\b(has no|can't|cannot|isn't|won't)\b", re.I)
NONE_ATTACK = re.compile(r"^\s*(no attacks?|don't attack|do not attack|skip (the )?attacks?|hold (everything|everyone|all) back|pass)\b"
                         r"|\bwithout attacking\b|\bno attacks?\b", re.I)
ALL_ATTACK = re.compile(r"\battack with (all|everything|every creature|both)\b", re.I)
NONE_BLOCK =re.compile(r"^\s*(no blocks?|don't block|do not block|take it|take the damage)\b", re.I)


NOT_CAST = re.compile(r"\b(activate|discard|discarding|cycle|landcycle|plainscycle|swampcycle|forestcycle|islandcycle|mountaincycle|channel|copying|copy|naming|tutor(?: for)?|search for|"
                      r"reveal|exile|exiling|return|sacrifice|crew with|station with|for|untapped for|open for)\s+(?:your\s+|the\s+|a\s+)?$", re.I)


def forms(names: list[str]) -> dict[str, list[str]]:
    """Each name and the short forms the advice uses for it: the part before a comma ('Vash'), and its first or last
    word ('Bookworm' for Oblivious Bookworm) when no other card in the list shares that word."""
    base = {n: n.split(",")[0].strip() for n in names}
    words = [w for b in base.values() for w in {b.split()[0], b.split()[-1]}]
    out = {}
    for n, b in base.items():
        f = [n, b] + [w for w in {b.split()[0], b.split()[-1]} if len(w) >= 5 and words.count(w) == 1]
        out[n] = [x for x in dict.fromkeys(f) if len(x) > 3]
    return out


def named(do: str, names: list[str], cast: bool = False) -> list[str]:
    """Card names the DO line recommends (mentions that aren't negated: 'keep Wall back' doesn't count). With
    cast=True, mentions that aren't casts ('activate Armus', 'discard Ardyn') don't count either."""
    return [n for n, fs in forms(sorted(set(names), key=len, reverse=True)).items() if any(_hit(do, f, cast) for f in fs)]


def _hit(do: str, form: str, cast: bool = False) -> bool:
    for m in re.finditer(r"(?<![\w-])" + re.escape(form) + r"s?(?![\w'-])", do):  # "both Doombots"
        before = do[max(0, m.start() - 40):m.start()]
        if NEG_BEFORE.search(before) or NEG_AFTER.search(do[m.end():m.end() + 30]):
            continue
        if cast and NOT_CAST.search(before):
            continue
        return True
    return False


def check(item: dict, act: dict) -> tuple[str, str]:
    """(followed | partly | not | unchecked, what you did) for one recommendation."""
    do, ctx = item.get("do") or "", item.get("ctx") or {}
    t, kind = str(item.get("turn")), ctx.get("ptype")
    if re.match(r"\s*concede\b", do, re.I):
        return ("followed", "conceded") if act.get("conceded") else ("not", "played on")
    if kind == "MulliganReq":
        mull, opening = ctx.get("mull") or 0, act.get("opening")
        if opening is None:
            return "unchecked", ""
        kept = opening >= 7 - mull
        want_keep = bool(re.match(r"\s*keep\b", do, re.I))
        did = "kept" if kept else "mulliganed"
        return ("followed" if kept == want_keep else "not"), did
    if kind == "DeclareAttackersReq":
        did = set(act.get("attacks", {}).get(t, []))
        mine = ctx.get("attackers") or ctx.get("creatures") or []
        # Only the clauses about attacking: the same line may also cast, crew or station with other creatures.
        do = " ".join(c for c in re.split(r"[;.]|,?\s+then\s+", do) if re.search(r"\b(attack|swing)", c, re.I)) or do
        if NONE_ATTACK.search(do) and not named(do, mine):
            want = set()
        elif ALL_ATTACK.search(do):  # "attack with everything, keep Wall back": all but the ones held back
            mentioned = {n for n in mine if n in do}
            want = set(mine) - (mentioned - set(named(do, mine)))
        else:
            want = set(named(do, mine))
            if not want:
                return "unchecked", ", ".join(sorted(did)) or "no attack"
        return _compare(want, did, "attacked with", "no attack")
    if kind == "DeclareBlockersReq":
        did = set(act.get("blocks", {}).get(t, []))
        want = set(named(do, ctx.get("creatures") or [])) if not NONE_BLOCK.match(do) else set()
        if not want and not NONE_BLOCK.match(do):
            return "unchecked", ", ".join(sorted(did)) or "no blocks"
        return _compare(want, did, "blocked with", "no blocks")
    if kind == "ActionsAvailableReq":
        want = set(named(do, ctx.get("hand") or [], cast=True))
        if not want:
            return "unchecked", ""
        did = set(act.get("casts", {}).get(t, []))
        got = want & did
        doing = ("cast " + ", ".join(sorted(did))) if did else "cast nothing"
        if got == want:
            return "followed", doing
        return ("partly" if got else "not"), doing
    return "unchecked", ""


def _compare(want: set, did: set, verb: str, none: str) -> tuple[str, str]:
    doing = f"{verb} {', '.join(sorted(did))}" if did else none
    if want == did:
        return "followed", doing
    if want & did:
        return "partly", doing
    return "not", doing


def evaluate(gid: str, advice: list[dict], s: dict) -> dict:
    act = s.get("actions") or {}
    items = []
    for a in advice:
        status, did = check(a, act)
        items.append({"turn": a.get("turn"), "label": a.get("label"), "do": a.get("do"), "status": status, "did": did,
                      "planned": bool(a.get("planned"))})
    won = any("Game: you won" in r for r in s.get("result") or [])
    checked = [i for i in items if i["status"] != "unchecked"]
    return {"gid": gid, "event": s.get("event"), "format": s.get("format"), "won": won, "ts": time.time(),
            "items": items, "checked": len(checked),
            "followed": sum(1 for i in checked if i["status"] == "followed"),
            "partly": sum(1 for i in checked if i["status"] == "partly")}


def summary(games: list[dict]) -> dict:
    """Follow rate overall and per decision type, and win rate by how closely you followed the advice."""
    games = sorted(games, key=lambda g: g.get("ts") or 0, reverse=True)
    kinds: dict[str, dict] = {}
    for g in games:
        for i in g["items"]:
            if i["status"] == "unchecked":
                continue
            k = _kind(i["label"] or "")
            d = kinds.setdefault(k, {"kind": k, "n": 0, "followed": 0, "partly": 0})
            d["n"] += 1
            d["followed"] += i["status"] == "followed"
            d["partly"] += i["status"] == "partly"
    rated = [g for g in games if g["checked"]]

    def band(lo, hi):
        gs = [g for g in rated if lo <= g["followed"] / g["checked"] < hi]
        return {"games": len(gs), "won": sum(g["won"] for g in gs)}
    n = sum(g["checked"] for g in rated)
    return {"games": len(games), "checked": n,
            "followed": sum(g["followed"] for g in rated), "partly": sum(g["partly"] for g in rated),
            "kinds": sorted(kinds.values(), key=lambda d: -d["n"]),
            "bands": {"mostly": band(0.8, 1.01), "some": band(0.5, 0.8), "rarely": band(0, 0.5)},
            "recent": [{k: g[k] for k in ("gid", "event", "won", "checked", "followed", "ts")}
                       | {"misses": [i for i in g["items"] if i["status"] in ("not", "partly")][:6]} for g in games[:12]]}


def _kind(label: str) -> str:
    for pre, k in (("Mulligan", "Mulligans"), ("Attacks", "Attacks"), ("Blocks", "Blocks"), ("Precombat", "Main phase"),
                   ("Postcombat", "Main phase"), ("Asked", "Main phase")):
        if label.startswith(pre):
            return k
    return "Other"
