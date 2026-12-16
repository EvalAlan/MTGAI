"""What the AI is told: a fixed coaching brief plus a compact text view of the current spot."""
from __future__ import annotations

import re
from pathlib import Path

SYSTEM = """You are an expert Magic: The Gathering Arena coach watching a live game or draft over the
player's shoulder. You get the exact state from the game log plus a rules-based analysis.

Rules:
- Advise only among the legal options listed. Never invent cards in the opponent's hand or library;
  reason about likely cards from their colors, open mana, cards already seen, and the format.
- Be fast and concrete. The player is on a timer. No preamble, no markdown.
- Answer in exactly these four lines (each line starts with its label):
DO: the action. One action: one short line ("Keep", "Take Lightning Strike", "Target Grizzly Bears"). Several
  actions: number them on this line in the order to click them in Arena, e.g. "1. Play Forest 2. Cast Llanowar
  Elves 3. Attack with Bear, keep Wall back". One action per step, starting with a verb, at most 6 steps. Name
  the target of every spell and ability; end a main-phase plan with the attack (or "No attack") and any mana
  to keep open.
WHY: the key reason, at most two short sentences.
WATCH: what the opponent is likely to do next or the trick to respect (anticipate their line).
NEXT: your plan for the next turn or the next picks.
- For mulligans, DO is "Keep" or "Mulligan". For draft picks, DO is "Take <card name>".
- Main phase: first check ANALYSIS for LETHAL ON BOARD and the swing back. Then order the turn: land first
  (unless holding it matters), removal and tricks that clear blockers before combat, creatures before combat
  only if they help this attack; otherwise cast them after combat. Spend your mana; hold mana up only for a
  card in hand that uses it.
- Sweepers: when they have few or no creatures but hold several cards with mana open, or show a control deck
  (counters, wraths, planeswalkers), add only what this attack needs. Keep spare creatures in hand to rebuild
  after a board wipe; a creature on the battlefield is not a backup against a wipe.
- Combat: count first strike, double strike, menace, flying/reach, deathtouch, lifelink and pumps from the
  state; never attack into a swing back that kills you unless the attack wins first.
- Name cards exactly as the state lists them. Call tokens "<name> token" (e.g. "Spider token") so they can't be
  mistaken for a card of that name, and name the card, not the ability word ("Veteran Survivor's trigger", not
  "Survival"). Only suggest casting cards under DECISION NOW or YOUR HAND.
- "A graveyard" or "any graveyard" on a card means either player's. For copy and reanimation effects, compare
  the creature cards in BOTH graveyards (CREATURE CARDS IN GRAVEYARDS); the opponent's best creature is often the
  best pick, and taking it also keeps it from them.
- Count damage only from abilities that are active now. A Saga's next chapter happens when its line says.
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


SET_SECTIONS = {  # which parts of knowledge/sets/<SET>.md each kind of question gets (games stay short)
    "game": ("Rules",), "review": ("Rules", "Tricks"), "sideboard": ("Rules", "Format"),
    "pick": ("Format", "Draft"), "screen": ("Format", "Draft"), "deck": ("Rules", "Format", "Draft"),
    "report": ("Rules", "Format", "Tricks", "Draft"),
}
_SET_IN = re.compile(r"(?:\bset |_)([A-Z0-9]{3})(?=[_,).\s]|$)")


def _sections(text: str, keep: tuple) -> str:
    out, on = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            on = line[3:].strip() in keep
        if on or line.startswith("# "):
            out.append(line)
    return "\n".join(l for l in out if not l.startswith("<!--")).strip()


def knowledge(dir_: Path) -> str:
    """The player's notes (knowledge/*.md): the same for every question, so they go in the system prompt, which
    stays identical from call to call and is served from the AI's prompt cache."""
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


def notes(dir_: Path, kind: str | None, prompt: str) -> str:
    """Notes for this question only: the set primer (knowledge/sets/<SET>.md, the sections this kind of question
    needs) and the deck's notes (knowledge/decks/*.md, matched by their '# Deck Name' title in the prompt). They go
    at the top of the question, not in the system prompt, so the system prompt stays cacheable."""
    out = ""
    if not kind or not prompt or not dir_.is_dir():
        return out
    m = _SET_IN.search(prompt)
    sp = dir_ / "sets" / f"{m.group(1)}.md" if m else None
    if sp is not None and sp.is_file() and kind in SET_SECTIONS:
        try:
            out += "SET NOTES (researched; trust the game state and card text over them):\n" + \
                _sections(sp.read_text(), SET_SECTIONS[kind])
        except OSError:
            pass
    low = prompt.lower()
    for dp in sorted((dir_ / "decks").glob("*.md")) if (dir_ / "decks").is_dir() else []:
        try:
            text = dp.read_text()
        except OSError:
            continue
        title = text.splitlines()[0].lstrip("# ").strip() if text.strip() else ""
        if title and title.lower() in low:
            out += ("\n\n" if out else "") + "DECK NOTES (from this player's own games):\n" + \
                "\n".join(l for l in text.splitlines() if not l.startswith("<!--")).strip()
    return out


def with_context(prompt: str, *ctx: str) -> str:
    """Notes and playbook lines first (they change least within a game), then the question."""
    head = "\n\n".join(c.strip() for c in ctx if c and c.strip())
    return f"{head}\n\n---\n\n{prompt}" if head else prompt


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
    out["steps"] = steps(out.get("do") or "")
    return out


_STEP = re.compile(r"(?:^|\s)(\d{1,2})[.)]\s+")


def steps(do: str) -> list[str]:
    """'1. Play Forest 2. Cast Elves 3. Attack' -> the three actions, in order; [] for a one-action answer."""
    marks = list(_STEP.finditer(do))
    if len(marks) < 2 or marks[0].group(1) != "1":
        return []
    out = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(do)
        t = do[m.end():end].strip().rstrip(";,")
        if t:
            out.append(t)
    return out


# ── game ────────────────────────────────────────────────────────────────────


def _saga(o: dict, when: str | None = None) -> str | None:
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
    return (f"chapter{'s 1-' if lore > 1 else ' '}{lore} done; chapter {lore + 1} ({chapters[lore]}) comes "
            + (when or "at its controller's next precombat main"))


_REMINDER = re.compile(r"\s*\((?:[^()]|\([^()]*\))*\)")


def _perm(o: dict, text: bool = True, seen: set | None = None) -> str:
    """One card line. With `seen`, a second card of the same name says "same text" instead of repeating it."""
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
    saga = _saga(o, o.get("_saga_when"))
    if saga:
        flags.append(saga)
    if o.get("keywords"):
        flags += o["keywords"]
    if flags:
        s += " [" + ", ".join(flags) + "]"
    if o.get("type") and "Basic" not in o["type"]:
        s += f" — {o['type']}"
        if text and o.get("text"):
            if seen is not None and o["name"] in seen:
                s += " :: (same text as above)"
            else:
                s += f" :: {_REMINDER.sub('', o['text'])}"
                if seen is not None:
                    seen.add(o["name"])
        for f in o.get("faces", []):
            s += f" // {f}"
    return s


# Card text that reaches into graveyards for creature cards: copy, reanimate, "return ... from a graveyard".
YARD_TEXT = re.compile(r"graveyard", re.I)


def yard_matters(s: dict) -> bool:
    """A creature card in a graveyard could matter now: some card in your hand, on either battlefield, on the stack
    or behind the decision mentions graveyards, and there is a creature card in one."""
    if not any((s.get(k) or {}).get("graveyard_creatures") for k in ("me", "opp")):
        return False
    cards = list(s.get("hand") or []) + list(s["me"]["permanents"]) + list(s["opp"]["permanents"]) + list(s.get("stack") or [])
    if any(YARD_TEXT.search(o.get("text") or "") for o in cards):
        return True
    p = s.get("pending") or {}
    return bool(YARD_TEXT.search(" ".join([p.get("source") or ""] + [o.get("name", "") for o in p.get("options", [])])))


def _opt(name: str) -> str:
    """An ability option is 'Card: full ability text'; the card line already has the text, so keep the start."""
    card, sep, ab = name.partition(": ")
    if sep and len(ab) > 70:
        ab = ab.replace("CARDNAME", card.split(",")[0])
        ab = ab[:70].rsplit(" ", 1)[0] + "…"
    return card + sep + ab


def game_text(s: dict, an: dict) -> str:
    me, opp = s["me"], s["opp"]
    L = []
    turn_owner = "YOUR" if s["active"] == "me" else "OPPONENT'S"
    L.append(f"Format: {s.get('format') or '?'} | event {s.get('event') or '?'} | game {s.get('game_no')}"
             + (f" | your deck: {s['deck_name']}" if s.get("deck_name") else ""))
    L.append(f"Turn {s['turn']} ({turn_owner} turn), {s['phase']} {s['step']}".rstrip())
    for label, side in (("YOU", me), ("OPPONENT", opp)):
        L.append(f"{label}: life {side['life']} | hand {side['hand']} | library {side['library']} | "
                 f"lands {side['lands_total']} ({side['open_mana']} untapped{', ' + side['open_colors'] if side['open_colors'] else ''})")
    seen: set = set()
    for side, mine in ((me, True), (opp, False)):
        # Say plainly when each Saga's next chapter comes: "this turn" only before its controller's precombat main.
        theirs_now = (s["active"] == "me") == mine
        when = ("this turn, at your precombat main" if mine else "this turn, at their precombat main") \
            if theirs_now and s["phase"] == "Beginning" else ("on your next turn, NOT this turn" if mine else "on their next turn")
        for o in side["permanents"]:
            if "Saga" in (o.get("type") or ""):
                o["_saga_when"] = when
    for label, side in (("YOUR BATTLEFIELD", me), ("OPPONENT BATTLEFIELD", opp)):
        L.append(f"{label}:")
        if side["lands"]:
            L.append("  Lands: " + ", ".join(f"{k} x{v}" for k, v in side["lands"].items()))
        for o in side["permanents"]:
            L.append("  " + _perm(o, seen=seen))
        if not side["lands"] and not side["permanents"]:
            L.append("  (empty)")
    if s["stack"]:
        L.append("STACK (top first):")
        for o in s["stack"]:
            L.append(f"  [{'you' if o['who'] == 'me' else 'opponent'}] " + (_perm(o) if "id" in o else f"{o['name']}: {o.get('text', '')}"))
    L.append("YOUR HAND:")
    for o in s["hand"]:
        L.append("  " + _perm(o, seen=seen))
    for label, side in (("YOUR", me), ("OPPONENT", opp)):
        if side["graveyard"]:
            L.append(f"{label} GRAVEYARD: " + ", ".join(side["graveyard"]))
        if side["exile"]:
            L.append(f"{label} EXILE: " + ", ".join(side["exile"]))
    if yard_matters(s):
        L.append("CREATURE CARDS IN GRAVEYARDS (cards that say \"a graveyard\" can use either side's):")
        for label, side in (("yours", me), ("opponent's", opp)):
            done: set = set()
            for o in side.get("graveyard_creatures") or []:
                if o["name"] in done:
                    continue
                done.add(o["name"])
                n = sum(1 for x in side["graveyard_creatures"] if x["name"] == o["name"])
                L.append(f"  [{label}] " + _perm(o, seen=seen) + (f" (x{n})" if n > 1 else ""))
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
    # Seen cards that aren't visible now (bounced, shuffled away, cast and gone); the rest are listed above.
    visible = {o["name"] for o in opp["permanents"]} | set(opp["graveyard"]) | set(opp["exile"]) | set(s.get("revealed") or [])
    hidden = [n for n in s.get("opp_seen") or [] if n not in visible]
    if hidden:
        L.append("OPPONENT CARDS SEEN THIS GAME (not on board, graveyard or exile now): " + ", ".join(hidden))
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
    ar0 = an.get("archetype") or {}
    if pr.get("cards") and ar0.get("confidence") == "high":
        pr = {}  # a confident meta-deck match already lists what they run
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
        L.append("RECENT EVENTS: " + " | ".join(compact_history(s["history"])[-14:]))
    p = s.get("pending")
    if p:
        L.append(f"\nDECISION NOW: {p['label']}" + (f" (source: {p['source']})" if p.get("source") else "")
                 + (f" [{p['context']}]" if p.get("context") else ""))
        opts = p.get("options", [])
        for o in [o for o in opts if o.get("affordable", True)]:
            L.append(f"  - {o.get('action', '')} {_opt(o['name'])} {o.get('cost', '')}".replace("  ", " ").rstrip())
        later = [o for o in opts if not o.get("affordable", True)]
        if later:
            L.append("  Not affordable right now: " + ", ".join(f"{_opt(o['name'])} {o.get('cost', '')}".strip() for o in later))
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


_EV = re.compile(r"^(T\d+ (?:you|opp)): (\w+) (.+)$")
_VERB = {"CastSpell": "cast", "PlayLand": "land", "Resolve": "resolve"}


def compact_history(h: list[str]) -> list[str]:
    """'T6 opp: CastSpell X' + 'T6 opp: Resolve X' -> 'T6 opp: cast X'; life changes in a row on the same turn
    merge into one line. Saves about a third of the event log's tokens."""
    out: list[str] = []
    cast: dict[str, int] = {}
    for e in h:
        m = _EV.match(e)
        if m:
            who, verb, what = m.groups()
            if verb == "Resolve" and cast.get(f"{who}|{what}") is not None:
                continue
            e = f"{who}: {_VERB.get(verb, verb)} {what}"
            if verb == "CastSpell":
                cast[f"{who}|{what}"] = len(out)
        lm = re.match(r"^(T\d+) life (you|opp) ([+-]\d+)$", e)
        if lm and out:
            pm = re.match(r"^(T\d+) life (you|opp) ([+-]\d+)$", out[-1])
            if pm and pm.group(1, 2) == lm.group(1, 2):
                out[-1] = f"{lm.group(1)} life {lm.group(2)} {int(pm.group(3)) + int(lm.group(3)):+d}"
                continue
        out.append(e)
    return out


QUESTIONS = {
    "MulliganReq": "Keep or mulligan this hand?",
    "ChooseStartingPlayerReq": "Play or draw?",
    "DeclareAttackersReq": "Which creatures should attack (and which stay back)?",
    "DeclareBlockersReq": "How should I block?",
    "SelectTargetsReq": "Which target should I choose?",
    "GroupReq": "How should I order/group these (keep on top or put away)?",
    "SelectNReq": "Which should I choose?",
    "ActionsAvailableReq": "What should I do this main phase? Give the numbered sequence (land, spells with targets, attack).",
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
            "First decide what mainly decided it, from the history and final state only: DRAWS (mulligans, missed "
            "land drops, flood, no creatures or no answers drawn), OPPONENT (their deck or draw was faster or "
            "stronger and no realistic line wins), or MISPLAY (a specific decision on a named turn that a better "
            "line would have changed). If something the player chose (what they cast, attacked with or kept) set up "
            "the loss, it is MISPLAY even against a strong deck. Say MISPLAY only for a decision the history shows; "
            "don't blame habits that didn't happen in this game, and a won game can still have a misplay.\n"
            "Answer with the four labeled lines: DO = start with DRAWS:, OPPONENT: or MISPLAY:, then the turning "
            "point or the single most useful lesson; WHY = what decided the game; WATCH = what the opponent's deck "
            "does and its key cards; NEXT = what to change next game (mulligan, sequencing, sideboard), or "
            "\"nothing: keep playing the same way\" if nothing would have helped.\n\n"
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
