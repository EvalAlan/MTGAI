"""Self-learning: MTGAI keeps the lesson from every game review and draft review, and every few games asks the AI
to condense them, with your advice-tracking and concession numbers, into a short personal playbook. The
playbook is added to every later prompt, so the advice adapts to how you play and what keeps beating you.

Stored locally (kv `lessons`, `playbook`); the playbook can be read and reset in the History tab."""
from __future__ import annotations

import logging
import re
import time

log = logging.getLogger("mtgai.learning")
MAX_LESSONS = 300
EVERY = 5           # new lessons between playbook updates
PLAYBOOK_CHARS = 1600

SYSTEM = """You are an expert Magic: The Gathering Arena coach keeping a short personal playbook for one player.
You get the current playbook, the lessons from their recent game and draft reviews, and numbers on how they play.
Rewrite the playbook: keep what still holds, merge duplicates, drop what one game doesn't support, add what the
new lessons show more than once. Game lessons start with what decided the game: DRAWS and OPPONENT are not
the player's mistakes, so don't turn them into play rules (they can inform mulligans or matchup notes); build PLAY
rules from MISPLAY lessons. Be concrete and about THIS player (their habits, their decks, what beats them),
not generic Magic advice.
Answer with exactly these sections, each with at most 5 short bullet lines starting with "- ":
PLAY:
DRAFT:
DECKS:
Then one line starting "CHANGED:" saying in a few words what you changed. No other text."""


class Learning:
    def __init__(self, app):
        self.app = app

    # ── collecting ──────────────────────────────────────────────────────────
    def lessons(self) -> list[dict]:
        return self.app.store.get("lessons") or []

    def _add(self, item: dict) -> None:
        ls = self.lessons()
        ls.append(item)
        self.app.store.put("lessons", ls[-MAX_LESSONS:])
        self.maybe_update()

    def add_game_review(self, ctx: dict, answer: dict) -> None:
        """ctx: event, format, won, opp (archetype name) and turn, saved with the review job."""
        if not answer or not (answer.get("do") or answer.get("next")):
            return
        self._add({"ts": time.time(), "kind": "game", "event": ctx.get("event"), "format": ctx.get("format"),
                   "won": bool(ctx.get("won")), "turn": ctx.get("turn"), "opp": ctx.get("opp"),
                   "lesson": answer.get("do"), "why": answer.get("why"), "next": answer.get("next")})

    def add_draft_review(self, event: str, answer: dict) -> None:
        if not answer or not answer.get("do"):
            return
        self._add({"ts": time.time(), "kind": "draft", "event": event, "lesson": answer.get("do"),
                   "why": answer.get("why"), "next": answer.get("next")})

    def backfill(self, advice_log) -> int:
        """First run: seed lessons from earlier game reviews in the advice log and saved draft reviews."""
        if self.lessons():
            return 0
        import json
        out = []
        try:
            lines = advice_log.read_text().splitlines() if advice_log.is_file() else []
        except OSError:
            lines = []
        from .prompts import parse_answer
        for ln in lines:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if not str(r.get("label", "")).startswith("Review of game") or r.get("status") != "done" or not r.get("answer"):
                continue
            a, p = parse_answer(r["answer"]), r.get("prompt") or ""
            m = re.search(r"Format: (\S+) \| event (\S+)", p)
            ts = time.mktime(time.strptime(r["t"], "%Y-%m-%d %H:%M:%S")) if r.get("t") else time.time()
            if a.get("do"):
                out.append({"ts": ts, "kind": "game", "event": m.group(2) if m else None, "format": m.group(1) if m else None,
                            "won": "Game: you won" in p[:200], "opp": None, "lesson": a.get("do"), "why": a.get("why"),
                            "next": a.get("next")})
        for r in self.app.store.q("select key, value, ts from kv where key like 'report:draftreview:%'"):
            rep = json.loads(r[1] or "{}")
            a = rep.get("answer") or {}
            if a.get("do"):
                out.append({"ts": time.time() - 60, "kind": "draft", "event": (rep.get("label") or "").split(": ", 1)[-1],
                            "lesson": a.get("do"), "why": a.get("why"), "next": a.get("next")})
        out.sort(key=lambda x: x["ts"])
        if out:
            self.app.store.put("lessons", out[-MAX_LESSONS:])
        return len(out)

    # ── the playbook ────────────────────────────────────────────────────────
    def playbook(self) -> dict | None:
        return self.app.store.get("playbook")

    def prompt_text(self, kind: str | None = None, prompt: str = "") -> str:
        """The playbook as it goes into a coaching prompt: for game decisions the PLAY lessons plus the lessons that
        name a card or deck in this game; for draft picks and Limited builds the DRAFT lessons plus matching ones."""
        pb = self.playbook()
        if not pb or not pb.get("text") or kind == "review":
            return ""  # reviews judge the game on its own, or they echo the playbook's lessons back into it
        text = relevant(pb["text"], kind, prompt) if kind else pb["text"]
        if not text:
            return ""
        return ("THIS PLAYER'S PLAYBOOK (learned from their own games; apply it when it fits the spot, never over "
                "the legal options or the board):\n" + text[:PLAYBOOK_CHARS])

    def pending(self) -> int:
        pb = self.playbook() or {}
        return sum(1 for x in self.lessons() if x["ts"] > (pb.get("through") or 0))

    def maybe_update(self, force: bool = False) -> bool:
        n = self.pending()
        if not n or (n < EVERY and not force) or self.app.reports.get("playbook", {}).get("status") == "thinking":
            return False
        job = self.app._side_job("playbook", "Updating your playbook from recent games", self.update_prompt())
        job.context = {"system": SYSTEM, "no_knowledge": True, "through": max(x["ts"] for x in self.lessons())}
        self.app.submit_side(job)
        return True

    def update_prompt(self) -> str:
        app = self.app
        pb = self.playbook() or {}
        new = [x for x in self.lessons() if x["ts"] > (pb.get("through") or 0)][-40:]
        L = ["CURRENT PLAYBOOK:", pb.get("text") or "(empty: this is the first one)", "", "NEW LESSONS (oldest first):"]
        for x in new:
            head = f"[{x['kind']}{', won' if x.get('won') else ', lost' if x['kind'] == 'game' else ''}" \
                   f"{', vs ' + x['opp'] if x.get('opp') else ''}, {x.get('event') or ''}]"
            L.append(f"- {head} {x.get('lesson') or ''} | why: {x.get('why') or ''} | next: {x.get('next') or ''}")
        try:
            at = app.adherence_view()
            if at.get("checked"):
                L += ["", f"ADVICE FOLLOWED: {at['followed']} of {at['checked']} checked recommendations; by decision: "
                      + ", ".join(f"{k['kind']} {round(100 * k['followed'] / k['n'])}% of {k['n']}" for k in at["kinds"])
                      + "; record when following 80%+ of advice: {}-{}, otherwise: {}-{}.".format(
                          at["bands"]["mostly"]["won"], at["bands"]["mostly"]["games"] - at["bands"]["mostly"]["won"],
                          at["bands"]["some"]["won"] + at["bands"]["rarely"]["won"],
                          at["bands"]["some"]["games"] + at["bands"]["rarely"]["games"]
                          - at["bands"]["some"]["won"] - at["bands"]["rarely"]["won"])]
            cv = app.concessions_view()
            if cv.get("n"):
                L.append(f"CONCESSIONS CHECKED: {cv['n']} ({', '.join(f'{k} {v}' for k, v in cv['by'].items() if v)}).")
            ins = app.stats.insights()
            if ins:
                L.append("RECORD NOTES: " + " | ".join(f"{i['title']}: {i['text']}" for i in ins[:6]))
        except Exception:
            log.exception("playbook context failed")
        return "\n".join(L)

    def finish(self, rep: dict, through: float) -> None:
        """Side job done: keep the new playbook if it parsed."""
        text = (rep.get("answer") or {}).get("raw") or ""
        body = re.split(r"^\s*CHANGED:", text, flags=re.M | re.I)
        changed = body[1].strip() if len(body) > 1 else ""
        body = body[0].strip()
        if not re.search(r"^\s*PLAY:", body, re.M | re.I):
            log.warning("playbook update didn't parse; kept the old one")
            rep["error"] = "The answer didn't have the PLAY/DRAFT/DECKS sections; kept the old playbook."
            return
        old = self.playbook() or {}
        self.app.store.put("playbook", {"text": body[:PLAYBOOK_CHARS * 2], "changed": changed, "at": time.time(),
                                        "through": through, "version": (old.get("version") or 0) + 1,
                                        "lessons": len(self.lessons())})
        log.info("playbook updated (v%s): %s", (old.get("version") or 0) + 1, changed)

    def reset(self) -> None:
        self.app.store.put("playbook", {"text": "", "at": time.time(), "through": 0, "version": 0})

    def view(self) -> dict:
        pb = self.playbook() or {}
        ls = self.lessons()
        return {"playbook": pb.get("text") or "", "changed": pb.get("changed"), "at": pb.get("at"),
                "version": pb.get("version") or 0, "lessons": len(ls), "pending": self.pending(), "every": EVERY,
                "recent": [{k: x.get(k) for k in ("kind", "event", "won", "opp", "lesson", "ts")} for x in ls[-6:]][::-1],
                "status": (self.app.reports.get("playbook") or {}).get("status")}


def sections(text: str) -> dict[str, list[str]]:
    out, cur = {}, None
    for line in (text or "").splitlines():
        m = re.match(r"\s*(PLAY|DRAFT|DECKS):\s*(.*)$", line, re.I)
        if m:
            cur = m.group(1).upper()
            out[cur] = [m.group(2)] if m.group(2).strip() else []
        elif cur and line.strip().startswith(("-", "•", "*")):
            out[cur].append(line.strip().lstrip("-•* ").strip())
    return out


_STOP = {"Against", "Before", "After", "Keep", "When", "With", "Without", "Then", "Into", "Your", "Their", "This",
         "That", "Only", "Play", "Aim", "Save", "Take", "Kill", "Stop", "Make", "Leave", "Check", "Count", "Use", "Mono",
         "Aura", "Creature", "Enchantment", "Artifact", "Equipment", "Saga", "Vehicle", "Token", "Land", "Instant",
         "Sorcery", "Planeswalker"}
_SECTION = re.compile(r"^([A-Z]{3,}):\s*$")


def _names(line: str) -> set[str]:
    """Capitalized words in a lesson that aren't just a sentence's first word: card, deck and archetype names."""
    out = set()
    for sent in re.split(r"(?<=[.;:!?])\s+|^-\s*", line):
        words = re.findall(r"[A-Z][\w'’-]{3,}", sent)
        first = re.match(r"\s*([A-Z][\w'’-]*)", sent)
        for w in words:
            if (first and w == first.group(1)) or w in _STOP:
                continue
            out.add(w.replace("’", "'"))
    return out


def relevant(text: str, kind: str, prompt: str) -> str:
    """Only the playbook lines that apply: whole PLAY (game) or DRAFT (pick/build) section, plus any other lesson
    naming something in this prompt. Drops CHANGED. Cuts the playbook's tokens by about half in a game."""
    want = {"game": "PLAY", "review": "PLAY", "sideboard": "PLAY", "pick": "DRAFT", "screen": "DRAFT", "deck": "DRAFT"}.get(kind)
    if want is None:
        return text
    body = prompt.replace("’", "'")
    strict = want == "PLAY"  # game lessons name one deck's cards; draft lessons apply to any pick
    out, sec, kept = [], None, []
    for line in text.splitlines():
        if line.strip().startswith("CHANGED:"):
            break
        m = _SECTION.match(line.strip())
        if m:
            if kept:
                out += [f"{sec}:"] + kept
            sec, kept = m.group(1), []
            continue
        if not line.strip() or sec in (None, "CHANGED"):
            continue
        # Sentence by sentence: general advice stays in its own section; a sentence naming cards or decks stays
        # only if they're in this game (one name for its own section, two elsewhere so a passing mention of one of
        # your cards doesn't pull in another deck's lesson).
        keep = []
        for sent in re.split(r"(?<=[.;!?])\s+", line.strip().lstrip("-• ").strip()):
            names = _names(sent)
            hits = sum(1 for n in names if n in body)
            if sec == want and (not names or hits or not strict):
                keep.append(sent)
            elif names and hits >= min(2, len(names)):
                keep.append(sent)
        if keep:
            kept.append("- " + " ".join(keep))
    if kept:
        out += [f"{sec}:"] + kept
    return "\n".join(out)

