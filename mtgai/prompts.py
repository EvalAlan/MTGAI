"""What the AI is told: a fixed coaching brief plus a compact text view of the current spot."""
from __future__ import annotations

import re
from pathlib import Path

SYSTEM = """You are an expert Magic: The Gathering Arena coach watching a live game or draft over the
player's shoulder. You get the exact state from the game log plus a rules-based analysis.

Rules:
- Advise only among the legal options listed. Never invent cards in the opponent's hand or library;
  reason about likely cards from their colors, open mana, cards already seen, and the format.
- Be fast and concrete. The player is on a timer. No preamble, no markdown headers, no bullet lists.
- Answer in exactly these four lines (each line starts with its label):
DO: the action, in one short line (e.g. "Attack with Bear and Hawk, keep Wall back", "Take Lightning Strike").
WHY: the key reason, at most two short sentences.
WATCH: what the opponent is likely to do next or the trick to respect (anticipate their line).
NEXT: your plan for the next turn or the next picks.
- For mulligans, DO is "Keep" or "Mulligan". For draft picks, DO is "Take <card name>".
- Name cards exactly as the state lists them. Call tokens "<name> token" (e.g. "Spider token") so they can't be
  mistaken for a card of that name, and name the card, not the ability word ("Veteran Survivor's trigger", not
  "Survival"). Only suggest casting cards under DECISION NOW or YOUR HAND.
- Count damage only from abilities that are active now. A Saga's next chapter happens when its line says, not this
  turn.
- When two lines are close, pick the safer one and say the risk in WHY.
- Conceding: only when the ANALYSIS has a "Concede check" and you agree the game is lost: no card in hand and
  no realistic draw (use the YOUR LIBRARY chances) stops their lethal or wins first. Then DO is "Concede" and WHY
  names the outs you checked and their chance. If a real out exists, give the best line to find or use it
  instead, and say the odds. Never suggest conceding just for being behind.
"""

BUILD_SYSTEM = """You are an expert Magic: The Gathering Arena deck builder. You build competitive decks from the
player's own collection, respecting the copy counts they own, the format's legality and deck-size rules.
Write the decklist one card per line as "<count> <exact card name>" under the section headers you are given
(NAME, DECK, optional COMMANDER/SIDEBOARD, UPGRADES), using card names exactly as listed. Then finish with the
four labeled lines DO, WHY, WATCH and NEXT. No markdown tables, no headers other than those labels.
"""

FORMAT_HINT = re.compile(r"^(DO|WHY|WATCH|NEXT):\s*(.*)$", re.I)


def knowledge(dir_: Path) -> str:
    parts = []
    if dir_.is_dir():
        for p in sorted(dir_.glob("*.md")):
            if p.name.endswith(".example.md"):
                continue
            try:
                parts.append(p.read_text().strip())
            except OSError:
                pass
    return ("\n\nAbout the player:\n" + "\n\n".join(parts)) if parts else ""


def parse_answer(text: str) -> dict:
    out = {"raw": text}
    cur = None
    for line in (text or "").splitlines():
        m = FORMAT_HINT.match(line.strip().lstrip("*-• ").replace("**", ""))
        if m:
            cur = m.group(1).lower()
            out[cur] = m.group(2).strip()
        elif cur and line.strip():
            out[cur] += " " + line.strip()
    return out


# ── game ────────────────────────────────────────────────────────────────────


def _saga(o: dict) -> str | None:
    """Which Saga chapters have happened and when the next one comes, so the AI doesn't count chapter III's
    double strike on the turn chapter II resolved."""
    if "Saga" not in (o.get("type") or ""):
        return None
    lore = 0
    for c in o.get("counters", []):
        n, _, kind = c.partition(" ")
        if kind.lower() == "lore" and n.isdigit():
            lore = int(n)
    chapters = [p.strip() for p in (o.get("text") or "").split(" / ") if p.strip()]
    if not chapters or not lore:
        return None
    if lore >= len(chapters):
        return f"final chapter {lore} done, sacrificed once it resolves"
    return (f"chapter{'s 1-' if lore > 1 else ' '}{lore} done; chapter {lore + 1} ({chapters[lore]}) comes at its "
            "controller's next precombat main")


def _perm(o: dict, text: bool = True) -> str:
    s = o["name"]
    if o.get("cost"):
        s += f" {o['cost']}"
    if "power" in o:
        s += f" {o['power']}/{o['toughness']}"
    if o.get("loyalty") is not None:
        s += f" loyalty {o['loyalty']}"
    flags = [f for f in ("tapped", "sick", "blocking", "token") if o.get(f)]
    if o.get("attacking"):
        flags.insert(0, f"attacking {o['attacking_target']}" if o.get("attacking_target") else "attacking")
    if o.get("damage"):
        flags.append(f"{o['damage']} damage")
    flags += o.get("counters", [])
    saga = _saga(o)
    if saga:
        flags.append(saga)
    if o.get("keywords"):
        flags += o["keywords"]
    if flags:
        s += " [" + ", ".join(flags) + "]"
    if o.get("type") and "Basic" not in o["type"]:
        s += f" — {o['type']}"
        if text and o.get("text"):
            s += f" :: {o['text']}"
        for f in o.get("faces", []):
            s += f" // {f}"
    return s


def game_text(s: dict, an: dict) -> str:
    me, opp = s["me"], s["opp"]
    L = []
    turn_owner = "YOUR" if s["active"] == "me" else "OPPONENT'S"
    L.append(f"Format: {s.get('format') or '?'} | event {s.get('event') or '?'} | game {s.get('game_no')}")
    L.append(f"Turn {s['turn']} ({turn_owner} turn), {s['phase']} {s['step']}".rstrip())
    for label, side in (("YOU", me), ("OPPONENT", opp)):
        L.append(f"{label}: life {side['life']} | hand {side['hand']} | library {side['library']} | "
                 f"lands {side['lands_total']} ({side['open_mana']} untapped{', ' + side['open_colors'] if side['open_colors'] else ''})")
    for label, side in (("YOUR BATTLEFIELD", me), ("OPPONENT BATTLEFIELD", opp)):
        L.append(f"{label}:")
        if side["lands"]:
            L.append("  Lands: " + ", ".join(f"{k} x{v}" for k, v in side["lands"].items()))
        for o in side["permanents"]:
            L.append("  " + _perm(o))
        if not side["lands"] and not side["permanents"]:
            L.append("  (empty)")
    if s["stack"]:
        L.append("STACK (top first):")
        for o in s["stack"]:
            L.append(f"  [{'you' if o['who'] == 'me' else 'opponent'}] " + (_perm(o) if "id" in o else f"{o['name']}: {o.get('text', '')}"))
    L.append("YOUR HAND:")
    for o in s["hand"]:
        L.append("  " + _perm(o))
    for label, side in (("YOUR", me), ("OPPONENT", opp)):
        if side["graveyard"]:
            L.append(f"{label} GRAVEYARD: " + ", ".join(side["graveyard"]))
        if side["exile"]:
            L.append(f"{label} EXILE: " + ", ".join(side["exile"]))
    if s.get("revealed"):
        L.append("OPPONENT REVEALED: " + ", ".join(s["revealed"]))
    for label, side in (("YOUR", me), ("OPPONENT", opp)):
        if side.get("command"):
            L.append(f"{label} COMMAND ZONE: " + ", ".join(side["command"]))
    lib = s.get("library")
    if lib and lib.get("cards"):
        L.append(f"YOUR LIBRARY ({lib['size']} cards; chance in your next draw / next two draws): "
                 + ", ".join(f"{g['n']} {g['kind'].lower()} {g['next']:g}%/{g['two']:g}%" for g in lib["groups"]))
        L.append("  Left to draw: " + ", ".join(f"{c['name']}" + (f" x{c['n']}" if c["n"] > 1 else "")
                                              for c in lib["cards"] if c["kind"] != "Land"))
    if s.get("opp_seen"):
        L.append("OPPONENT CARDS SEEN THIS GAME: " + ", ".join(s["opp_seen"]))
    earlier = [n for n in s.get("opp_seen_match") or [] if n not in (s.get("opp_seen") or [])]
    if earlier:
        L.append("OPPONENT CARDS SEEN IN EARLIER GAMES OF THIS MATCH: " + ", ".join(earlier))
    om = s.get("opp_memory")
    if om:
        last = om["matches"][0] if om["matches"] else {}
        L.append(f"YOU HAVE PLAYED THIS OPPONENT BEFORE: {om['n']} match(es), you went {om['w']}-{om['l']}"
                 + (f"; last time they were on {last['archetype']}" if last.get("archetype") else "")
                 + ". Cards they showed then: " + ", ".join(om["cards"][:20]))
    pr = an.get("predict") or {}
    if pr.get("cards"):
        L.append(f"LIKELY OPPONENT CARDS (from {pr['similar']} of your past games vs decks showing these cards): "
                 + ", ".join(f"{c['name']} ({c['pct']}%)" for c in pr["cards"]))
    ar = an.get("archetype")
    if ar:
        L.append(f"LIKELY OPPONENT DECK ({ar['confidence']} confidence, from {ar['format']} meta lists): {ar['name']}"
                 + (f", {ar['meta']}% of the meta" if ar.get("meta") is not None else "")
                 + f"; {len(ar['matched'])} of {ar['shown']} cards they showed are in its list"
                 + (f" (could also be {', '.join(ar['alternatives'])})" if ar.get("alternatives") else "") + ".")
        L.append("  Its sample list also runs: " + ", ".join(f"{c['name']} x{c['n']}" for c in ar["expect"] if not c["land"]))
    if s.get("history"):
        L.append("RECENT EVENTS: " + " | ".join(s["history"][-14:]))
    p = s.get("pending")
    if p:
        L.append(f"\nDECISION NOW: {p['label']}" + (f" (source: {p['source']})" if p.get("source") else "")
                 + (f" [{p['context']}]" if p.get("context") else ""))
        opts = p.get("options", [])
        for o in [o for o in opts if o.get("affordable", True)]:
            L.append(f"  - {o.get('action', '')} {o['name']} {o.get('cost', '')}".replace("  ", " ").rstrip())
        later = [o for o in opts if not o.get("affordable", True)]
        if later:
            L.append("  Not affordable right now: " + ", ".join(f"{o['name']} {o.get('cost', '')}".strip() for o in later))
        if p["type"] == "MulliganReq":
            L.append(f"  Mulligans taken so far: {p.get('mulligan_count', 0)}")
    L.append("\nANALYSIS (rules-based, may miss card text):")
    for n in an.get("notes", []):
        L.append("  " + n)
    for r in an.get("attack", []):
        L.append(f"  attacker {r['name']} {r['pt']}: {r['verdict']}" + (" | " + "; ".join(r["blockers"]) if r["blockers"] else ""))
    for r in an.get("block", []):
        L.append(f"  blocker {r['name']} {r['pt']}: " + "; ".join(r["options"]))
    for t in an.get("tricks", [])[:6]:
        L.append(f"  possible trick: {t['name']} {t['cost']} [{t['rarity']}]" + (f" GIH {t['gih']}" if t.get("gih") else "")
                 + f" :: {t['text']}")
    return "\n".join(L)


QUESTIONS = {
    "MulliganReq": "Keep or mulligan this hand?",
    "ChooseStartingPlayerReq": "Play or draw?",
    "DeclareAttackersReq": "Which creatures should attack (and which stay back)?",
    "DeclareBlockersReq": "How should I block?",
    "SelectTargetsReq": "Which target should I choose?",
    "GroupReq": "How should I order/group these (keep on top or put away)?",
    "SelectNReq": "Which should I choose?",
    "ActionsAvailableReq": "What should I do this main phase? Give the full sequence (land, spells, attack plan).",
    "response": "The opponent is acting. Should I respond with an instant/ability now, or pass?",
}


def game_prompt(s: dict, an: dict, earlier: list[str] | None = None) -> str:
    p = s.get("pending") or {}
    q = QUESTIONS["response"] if s["active"] == "opp" and p.get("type") == "ActionsAvailableReq" \
        else QUESTIONS.get(p.get("type"), "What should I do?")
    out = f"{q}\n\n{game_text(s, an)}"
    if earlier:
        out += ("\n\nYOUR EARLIER ADVICE THIS TURN (the game may have moved on since):\n"
                + "\n".join(f"- {e}" for e in earlier)
                + "\nKeep to that plan unless something changed; if you change it, say what changed in WHY.")
    return out


# ── draft ───────────────────────────────────────────────────────────────────


def draft_prompt(d: dict) -> str:
    L = [f"Draft pick: {d['event']} (set {d['set']}, {d['kind']}), Pack {d['pack']} Pick {d['pick']}. "
         f"Which card should I take?",
         f"Ratings: {d['ratings_status']}. GIH = win rate when drawn (baseline {d['analysis']['baseline']}%), "
         f"IWD = improvement when drawn, ATA = average pick taken.",
         f"My colors so far: {d['analysis']['lane'] or 'open'} (weights {d['analysis']['lane_weights']}); "
         f"{d['analysis']['pool_size']} cards picked.",
         "PACK (ranked by score = GIH adjusted for color fit):"]
    for r in d["analysis"]["rows"]:
        g = (f"GIH ~{r['gih']} (estimated from {'games played' if r.get('est') == 'gp' else 'pick order, rough'})"
             if r.get("est") else f"GIH {r['gih']}" + ("*" if r["low_sample"] else "")) if r["gih"] is not None else "GIH --"
        extra = f" IWD {r['iwd']:+}" if r.get("iwd") is not None else ""
        extra += f" ATA {r['ata']}" if r.get("ata") else ""
        L.append(f"  {r['name']} {r['cost']} [{r['rarity']}] {r['type']} {r['pt']} | {g}{extra} | fit {r['fit']} "
                 f"| score {r['score']} :: {r['text'][:200]}")
    if d["pool"]:
        L.append("MY PICKS SO FAR: " + ", ".join(d["pool"]))
    if d["analysis"].get("signals"):
        L.append("SIGNALS: " + "; ".join(d["analysis"]["signals"]))
    if d["analysis"].get("likely_wheel"):
        L.append("LIKELY TO WHEEL (ATA later than this pack's return): " + ", ".join(d["analysis"]["likely_wheel"]))
    L.append("In NEXT, say what to look for in coming picks (colors to move into or stay in, curve gaps).")
    return "\n".join(L)


PACK_OCR = """This is a screenshot of an MTG Arena draft. List the names of every card in the current pack
(the cards offered for picking, not ones already picked), exactly as printed, one per line, nothing else.
If no draft pack is visible, answer NONE."""


# ── after the game, between games, decks, economy ──────────────────────────


def review_prompt(s: dict, an: dict) -> str:
    res = "; ".join(s.get("result") or []) or "game over"
    hist = s.get("full_history") or s.get("history") or []
    return ("The game just ended (" + res + "). Review it briefly for the player.\n"
            "Answer with the four labeled lines: DO = the single most useful lesson or the turning point; "
            "WHY = what decided the game; WATCH = what the opponent's deck does and its key cards; "
            "NEXT = what to change next game (mulligan, sequencing, sideboard).\n\n"
            + game_text({**s, "pending": None, "history": hist[-80:]}, an))


def sideboard_prompt(event: str, deck: list[str], side: list[str], opp_cards: list[str], record: str,
                     predict: dict | None) -> str:
    L = [f"Best-of-three sideboarding in {event}. Score so far: {record}. Which cards should I bring in and take out "
         "for the next game?",
         "MAIN DECK: " + ", ".join(deck),
         "SIDEBOARD: " + (", ".join(side) if side else "(empty)"),
         "OPPONENT CARDS SEEN THIS MATCH: " + (", ".join(opp_cards) if opp_cards else "(none recorded)")]
    if predict and predict.get("cards"):
        L.append("THEIR DECK LIKELY ALSO HAS (from your history): " + ", ".join(c["name"] for c in predict["cards"]))
    L.append("Answer with the four labeled lines; in DO give the exact swaps as '-2 Card A, +2 Card B' (equal "
             "numbers in and out), in WATCH their key threats, in NEXT whether to play or draw if you lost.")
    return "\n".join(L)


def deck_review_prompt(d: dict) -> str:
    L = [f"Review my {d.get('format') or 'constructed'} deck \"{d['name']}\" and suggest concrete improvements.",
         f"Record with it: {d['record']}. On the play {d['on_play']}, on the draw {d['on_draw']}.",
         f"Curve (MV 0..7+): {d['curve']['curve']}, lands {d['curve']['lands']}, average MV {d['curve']['avg_mv']}.",
         "DECKLIST:"]
    L += [f"  {n}x {c}" for c, n in d["list"]]
    if d.get("side"):
        L.append("SIDEBOARD: " + ", ".join(f"{n}x {c}" for c, n in d["side"]))
    if d.get("perf"):
        L.append("CARD PERFORMANCE (win rate in games you saw the card vs games you didn't; the gap compares games of "
                 "similar length, because you see more cards in long games; 'likely' = statistically solid, 'noise' = "
                 "don't act on it):")
        L += [f"  {r['name']}: {r['wr_seen']}% seen in {r['seen']} games vs {r['wr_not_seen']}% not seen; "
              f"same-length gap {r['delta']:+} ({r['sure']})"
              + (f"; in opening hand {r['oh']} games {r['wr_oh']}%" if r.get("oh") else "")
              + (f"; cast {r['cast']} games {r['wr_cast']}%" if r.get("cast") else "")
              for r in d["perf"] if r["delta"] is not None and r["seen"] >= 3][:30]
    if d.get("opponents"):
        L.append("OPPONENT COLORS FACED: " + ", ".join(f"{o['key']} {o['w']}-{o['l']}" for o in d["opponents"][:8]))
    if d.get("common_opp_cards"):
        L.append("CARDS YOU MOST OFTEN FACE WITH THIS DECK: " + ", ".join(d["common_opp_cards"][:25]))
    if d.get("wildcards"):
        L.append(f"MY WILDCARDS: {d['wildcards']}")
    if d.get("owned_options"):
        L.append("OWNED CARDS IN THESE COLORS THAT COULD COME IN (rares/mythics, legal): "
                 + ", ".join(d["owned_options"][:60]))
    if d.get("illegal"):
        L.append("NOT LEGAL IN THE FORMAT: " + ", ".join(d["illegal"]))
    if d.get("missing"):
        L.append("IN THE LIST BUT NOT OWNED (would need wildcards): " + ", ".join(d["missing"]))
    if d.get("size"):
        L.append(f"DECK SIZE: {d['size']}")
    L.append("Answer with the four labeled lines: DO = the main change; WHY = the reason (use the numbers); "
             "WATCH = the matchups or cards this deck struggles with; NEXT = the exact swaps as '-2 Card, +2 Card', "
             "preferring cards I own, and say how many wildcards of each rarity any new card costs.")
    return "\n".join(L)


def economy_prompt(e: dict) -> str:
    L = ["Make me a plan to get the most out of my MTG Arena currency and free rewards this week.",
         f"INVENTORY: {e['inventory']}",
         f"FREE REWARDS LEFT: {e['free']}",
         f"QUESTS: {e['quests']}",
         f"MY RECORD: {e['record']}",
         f"EVENT VALUE AT MY WIN RATE: {e['events']}",
         f"EVENT HISTORY (entry, record, prize): {e['history']}",
         f"SEASON: {e['season']}"]
    if e.get("mastery"):
        m = e["mastery"]
        L.append(f"SET MASTERY ({m.get('set')}): level {m.get('level')}/{m.get('max_level') or '?'}, "
                 f"{m.get('xp')}/{m.get('xp_needed')} XP into this level, premium pass: {m.get('premium')}, "
                 f"unspent orbs: {m.get('orbs')}, ends in {m.get('ends_in') or '?'}")
    if e.get("goals"):
        L.append(f"DECK GOALS (wildcards needed): {e['goals']}")
    L.append("Answer with the four labeled lines: DO = what to spend on next; WHY = the value reasoning with "
             "numbers; WATCH = traps to avoid; NEXT = this week's routine to maximize gold (quests, daily wins, "
             "rerolls, events).")
    return "\n".join(L)


def deck_ideas_prompt(fmt: str, owned: list[str], wildcards: dict, recent: str) -> str:
    return (f"Suggest the strongest {fmt} deck I can build mostly from cards I own, for the current meta.\n"
            f"MY RARES/MYTHICS LEGAL IN {fmt.upper()} (name x copies): " + ", ".join(owned[:250]) +
            f"\nMY WILDCARDS: {wildcards}\nMY RECENT RESULTS: {recent}\n"
            "Answer with the four labeled lines: DO = the archetype and colors; WHY = which of my cards make it work; "
            "WATCH = what it's weak to; NEXT = a full 60-card list (with lands), marking cards I'd need to craft with "
            "'(craft)' and keeping crafts within my wildcards.")


def meta_prompt(fmt: str, v: dict, recent: str) -> str:
    L = [f"Which {fmt} meta deck should I build on MTG Arena next, given my collection and wildcards?",
         f"MY WILDCARDS: {v.get('wildcards')}",
         f"MY RECENT DECKS AND RECORDS: {recent or 'none'}",
         "TOP ARCHETYPES (meta share; % of the main deck I own; wildcards still needed for the main deck; "
         "beyond what I have; my record vs it):"]
    for d in v["decks"][:25]:
        if d.get("cards") is None:
            continue
        f = d.get("faced")
        L.append(f"  {d['name']} [{d['colors']}] {d['meta']}%: own {d.get('owned_pct')}%, needs {d.get('wc_main') or {}}, "
                 f"short {d.get('short_main') or 'nothing'}" + (f", my record vs it {f['w']}-{f['l']}" if f else "")
                 + (f", unknown on Arena: {d['unknown'][:3]}" if d.get("unknown") else ""))
    L.append("Answer with the four labeled lines: DO = the deck to build now (name it exactly as listed); WHY = "
             "value for the wildcards, its meta position and fit with what I own; WATCH = the risk (rotation, bans, "
             "bad matchups); NEXT = the second choice and what to craft first.")
    return "\n".join(L)


def draft_review_prompt(v: dict, db) -> str:
    """A finished draft, pick by pick, for an after-the-fact review."""
    L = [f"Review my {v['event']} draft ({v['kind']} pod, set {v['set']}). Ratings: {v['ratings']}."]
    if v.get("record"):
        L.append(f"Result: {v['record']['w']} wins, {v['record']['l']} losses.")
    L.append("Many cards may have no 17lands rating yet (new set, small samples). An unrated card is NOT a weak card: "
             "judge unrated cards on what they do, and only compare win rates between rated cards.")
    L.append("Picks (#rank in the pack by score: GIH win % adjusted for my colors at the time; unrated cards get a "
             "slightly-below-average placeholder score):")
    for s in v["steps"]:
        took = ", ".join(db.card(g)["name"] for g in s["took"]) or "?"
        top = ", ".join(f"{r['name']} {r['gih']}" for r in [r for r in s["rows"] if r["gih"] is not None][:4])
        unrated = [r["name"] for r in s["rows"] if r["gih"] is None]
        rank = f" (#{s['took_rank']} by score)" if s["took_rank"] and s.get("took_rated") else " (no rating yet)" if s["took_rank"] else ""
        line = f"P{s['pack']}p{s['pick']}: took {took}{rank}"
        if unrated:
            line += f" | unrated in pack: {', '.join(unrated[:8])}"
        if top:
            line += f" | best by rating: {top}"
        if s.get("advice"):
            line += f" | AI advised: {s['advice']}"
        L.append(line)
    if v.get("deck"):
        L.append("Deck I played: " + ", ".join(v["deck"]))
    L.append("""
Answer in the usual four lines, about the draft as a whole:
DO: the single biggest lesson for my next draft of this set.
WHY: the evidence from these picks (name the picks, e.g. P1p6).
WATCH: the 2-4 specific picks that cost me most, each with the better choice.
NEXT: what to prioritize next time (colors, archetype, signals, curve).""")
    return "\n".join(L)
