"""The running helper: follows Player.log, keeps draft and game state, decides when a decision
deserves advice, asks the AI in the background (newest decision wins), and publishes everything
to the web panel."""
from __future__ import annotations

import copy
import json
import re
import logging
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter, deque
from pathlib import Path

from . import adherence, analysis, economy, llm, prompts
from .learning import Learning
from .cards import CardDB, norm
from .collection import BASIC_NAMES, Collection
from .images import Images
from .library import Library
from .meta import FORMATS as META_FORMATS, Meta
from .autobuild import AutoBuilder
from .decks import Decks
from .downloads import Downloads
from .drafts import DraftSaver, DraftTracker, is_limited, set_from_event
from .economy import Economy
from .games import GameTracker, Snapshotter
from .importer import import_log, import_scry
from .loc import ClientLoc
from .logtail import Tailer, iter_file, unwrap
from .paths import CONFIG, STATE, find_card_db, find_log
from .ratings import Ratings, rate
from .recorder import Recorder, head_ts
from .stats import Stats
from .store import Store

log = logging.getLogger("mtgai")
ROOT = Path(__file__).resolve().parent.parent
SCREEN_WAIT = 6.0  # seconds to wait for Arena to log a human-draft pack before reading the screen

DEFAULTS = {
    "provider": "codex",               # codex | claude | agy | none
    "codex": {"model": None, "effort": "low"},
    "claude": {"model": "sonnet", "effort": "low"},  # low: about a third fewer output tokens, faster
    "agy": {"model": "gemini-3.8-flash-low"},  # see `agy models`
    "host": "127.0.0.1",
    "port": 47380,
    "auto": True,                      # ask the AI automatically at key decisions
    "triggers": {"mulligan": True, "main": True, "attack": True, "block": True, "targets": True,
                 "choices": True, "response": True, "draft": True, "deck": True, "sideboard": True,
                 "review": True, "sealed": True},
    "scry_import": True,               # backfill history from Scry 2's archive when it's installed
    "read_memory": True,               # read the collection from Arena's memory (read-only)
    "db_path": None,                   # default ~/.local/share/mtgai/mtgai.db
    "screenshot_output": None,         # grim output Arena is on, e.g. "DP-2" (None = all outputs)
    "overlay": {"edge": "right", "width": 380, "output": None, "opacity": 0.96, "mode": "overlay"},  # Pop out (None output = screenshot_output); see overlay.DEFAULTS
    "auto_update": {"meta": ["Standard"], "new_card_images": True},  # Settings → Data & downloads
    "auto_screen_draft": True,
    "follow_plan": True,
    "notify": False,                   # desktop notification with the DO line when game/draft advice is ready
    "seventeenlands": {"enabled": False},  # upload games and drafts to 17lands with their official client (Settings)               # attack step / planned targets reuse this turn's advice instead of a new AI call
    "knowledge_dir": str(ROOT / "knowledge"),
    "timeout": 90,
    "hard_effort": "medium",           # lethal or a deadly swing back, concede check, big board (~1 decision in 6)
    "build_effort": "high",            # draft/sealed deck builds: no clock
}


def load_config(path: Path | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    p = path or CONFIG
    if p.is_file():
        user = json.loads(p.read_text())
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    return cfg


def save_config(cfg: dict, path: Path | None = None) -> None:
    p = path or CONFIG
    p.parent.mkdir(parents=True, exist_ok=True)
    keep = {k: cfg[k] for k in ("provider", "codex", "claude", "agy", "auto", "triggers", "screenshot_output",
                                "auto_screen_draft", "port", "overlay", "auto_update", "follow_plan", "notify", "seventeenlands") if k in cfg}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(keep, indent=2))
    tmp.replace(p)


class Hub:
    """Fan-out of panel updates to every connected browser (Server-Sent Events)."""

    def __init__(self):
        self.clients: list[deque] = []
        self.cv = threading.Condition()

    def subscribe(self) -> deque:
        q: deque = deque(maxlen=50)
        with self.cv:
            self.clients.append(q)
        return q

    def unsubscribe(self, q) -> None:
        with self.cv:
            if q in self.clients:
                self.clients.remove(q)

    def publish(self, kind: str, data) -> None:
        msg = json.dumps({"kind": kind, "data": data}, default=str)
        with self.cv:
            for q in self.clients:
                q.append(msg)
            self.cv.notify_all()

    def wait(self, q, timeout: float) -> list[str]:
        with self.cv:
            if not q:
                self.cv.wait(timeout)
            out = list(q)
            q.clear()
        return out


class Job:
    def __init__(self, key, kind: str, label: str, prompt: str = "", image: str | None = None, context=None):
        self.key, self.kind, self.label, self.prompt, self.image = key, kind, label, prompt, image
        self.context = context or {}
        self.cancel = threading.Event()
        self.report = None  # side-lane reports: the reports{} key the answer is stored under


class App:
    def __init__(self, cfg: dict, log_path: Path | None = None, config_path: Path | None = None):
        self.cfg = cfg
        self.config_path = config_path
        self.log_path = Path(log_path) if log_path else find_log()
        dbp = find_card_db()
        if dbp is None:
            raise SystemExit("MTGA card database not found (set MTGA_CARD_DB).")
        self.db = CardDB(dbp)
        self.snap = Snapshotter(self.db)
        self.ratings = Ratings()
        self.ratings.on_ready = lambda s: self.refresh(force=True)
        self.drafts = DraftTracker()
        self.games = GameTracker()
        self.store = Store(cfg.get("db_path"))
        self.recorder = Recorder(self.store)
        self.loc = ClientLoc()
        self.stats = Stats(self.store, self.db, self.loc)
        self.econ = Economy(self.store, self.loc)
        self.coll = Collection(self.db, store=self.store)
        self.coll_note = None
        self.decks = Decks(self.store, self.db, self.loc, self.stats, self.coll)
        self.images = Images(self.db)
        self.lib = Library(self.store, self.db, self.coll, self.stats)
        self.autobuild = AutoBuilder(self.lib, self.coll, self.store)
        self.meta = Meta(self.store, self.lib, self.coll, self.stats,
                         on_update=lambda f: self.hub.publish("data", {"areas": ["meta"], "format": f}))
        self.reports: dict = {}
        self.downloads = Downloads(self)
        self.limited_pools: dict = {}  # draft key / sealed course -> (label, event, set, pool grpIds)
        self.side_q: deque = deque()
        self.side_cv = threading.Condition()
        self.backfill_note = None
        self._data_ver = -1
        self.hub = Hub()
        self.provider = llm.make(cfg)
        self.lock = threading.RLock()
        self.live = False
        self.view = "idle"
        self.state: dict = {}
        self.advice: dict | None = None
        self.history: deque = deque(maxlen=12)
        self.game_advice: dict[str, list[dict]] = {}  # game id -> its finished recommendations (advice tracking)
        self.draft_done_at: dict = {}  # draft key -> when it finished (the Live tab shows its build for a while)
        self.learning = Learning(self)  # lessons from reviews -> a personal playbook in every prompt
        self.done_keys: set = set()
        self._screen_wait: dict = {}  # human-draft pick -> when its pack was first missing from the log
        self._main_hand: dict = {}  # (match, game, "main", turn, phase) -> hand card ids when that advice was asked
        self.current: Job | None = None
        self.next_job: Job | None = None
        self.job_cv = threading.Condition()
        self.last_ctx = None  # what the panel is about: ("game", match, game) or ("draft", key)
        self.screen_busy = False
        self.stop = threading.Event()
        STATE.mkdir(parents=True, exist_ok=True)
        self.advice_log = STATE / "advice.jsonl"
        self._last_pub = 0.0
        self.started = time.time()

    # ── log watching ────────────────────────────────────────────────────────
    def watch(self) -> None:
        while not self.stop.is_set():
            if self.log_path is None or not self.log_path.exists():
                self.log_path = self.log_path if self.log_path and self.log_path.exists() else find_log()
                self.publish_status(note="Waiting for MTGA's Player.log (is Arena installed and Detailed Logs on?)")
                self.stop.wait(3)
                continue
            break
        tail = Tailer(self.log_path, on_reset=self._on_reset)
        log.info("following %s", self.log_path)
        saver = DraftSaver(self.store)
        while not self.stop.is_set():
            entries = tail.read()
            for head, obj in entries:
                try:
                    self.games.feed(head, obj)
                    self.drafts.feed(head, unwrap(obj))
                    saver.note(self.drafts.draft, head_ts(head))
                except Exception:
                    log.exception("bad entry: %s", head[:80])
                try:
                    self.recorder.feed(head, obj)
                except Exception:
                    log.exception("history: bad entry: %s", head[:80])
            if not self.live and tail.at_end():
                self.live = True
                self.recorder.live = True
                log.info("caught up with the log; live")
                threading.Thread(target=self._learning_start, daemon=True, name="learning").start()
                d = self.drafts.draft
                if d is not None and d.complete:
                    self.done_keys.add(("deck", d.key))  # don't re-advise a draft finished before startup
                g = self.games.game
                if g is not None and g.match_id:
                    snap = self.snap.snapshot(self.games)
                    if snap and snap.get("over"):
                        self.done_keys.add((g.match_id, g.game_no, "review"))  # nor review an old game
                try:
                    self.refresh(force=True)
                except Exception:
                    log.exception("refresh failed")
            elif entries and self.live:
                try:  # one bad snapshot must not stop the watcher for the rest of the session
                    self.refresh()
                except Exception:
                    log.exception("refresh failed")
            if not entries:
                self.stop.wait(0.15)

    def _on_reset(self) -> None:
        log.info("Player.log restarted (MTGA relaunched)")
        try:  # an Arena update brings a new card database file; use it without restarting MTGAI
            dbp = find_card_db()
            if dbp is not None and Path(dbp) != Path(self.db.path):
                self.db.reload(dbp)
                with self.lib._lock:
                    self.lib._idx = None  # the deck builder's search index rebuilds with the new cards
                log.info("card database updated: %s", Path(dbp).name)
        except Exception:
            log.exception("card database reload failed; keeping the old one")
        with self.lock:
            self.games = GameTracker()
            self.drafts = DraftTracker()
            self.live = False
            self.recorder.live = False

    # ── state → panel and triggers ──────────────────────────────────────────
    def refresh(self, force: bool = False) -> None:
        with self.lock:
            gch, dch = self.games.changed, self.drafts.changed
            self.games.changed = self.drafts.changed = False
            if not (gch or dch or force):
                return
            g = self.games.game
            d = self.drafts.draft
            game_live = g is not None and not self.games.match_over and g.final is None and g.players
            draft_live = d is not None and not d.complete
            if gch and game_live:
                self.view = "game"
            elif dch and d is not None:
                self.view = "draft"
            elif self.view == "idle":
                self.view = "game" if game_live else "draft" if draft_live else "game" if g is not None \
                    else "draft" if d else "idle"
            state = {"view": self.view, "game": None, "draft": None}
            if g is not None:
                s = self.snap.snapshot(self.games)
                if s:
                    set_code = self.game_set()
                    limited = s.get("format") == "Limited" or is_limited(s.get("event"))
                    s["analysis"] = analysis.game_analysis(self.db, s, self.ratings.get(set_code) if limited else None,
                                                           limited, set_code)
                    m = self.recorder.m
                    if m is not None and m.id == s.get("match_id") and m.deck and m.deck[1]:
                        s["deck_name"] = m.deck[1]
                    if s["analysis"].get("concede"):
                        s["analysis"]["concede"]["stakes"] = self.concede_stakes(s, limited)
                        s["analysis"]["notes"].append("  " + s["analysis"]["concede"]["stakes"])
                    try:
                        pr = self.stats.predict_opponent((s.get("opp_seen") or []) + (s.get("opp_seen_match") or []),
                                                         "Limited" if limited else "Constructed", s.get("event"))
                        if pr["similar"] >= 2:
                            s["analysis"]["predict"] = pr
                    except Exception:
                        log.exception("opponent prediction failed")
                    if not limited:
                        try:
                            arch = self.meta.identify((s.get("opp_seen") or []) + (s.get("opp_seen_match") or []), s.get("event"))
                            if arch:
                                s["analysis"]["archetype"] = arch
                        except Exception:
                            log.exception("archetype match failed")
                    try:
                        s["opp_memory"] = self.opponent_memory((s.get("opp") or {}).get("name"), s.get("match_id"))
                    except Exception:
                        log.exception("opponent memory failed")
                    try:
                        s["log"] = self.live_log(s)
                    except Exception:
                        log.exception("live game log failed")
                    state["game"] = s
            if d is not None:
                state["draft"] = self.draft_view(d)
            sb = self.games.sideboard
            if sb and sb.get("match_id") == (g.match_id if g else None):
                state["sideboard"] = self.sideboard_view(sb)
            sealed = self.drafts.sealed
            if sealed:
                bk = f"limited:{sealed['course']}"
                self.limited_pools[sealed["course"]] = ("Sealed deck build", sealed["event"], sealed["set"], list(sealed["pool"]))
                state["sealed"] = {"event": sealed["event"], "set": sealed["set"], "course": sealed["course"],
                                   "pool": [self.db.card(x)["name"] for x in sealed["pool"]],
                                   "pool_ids": list(sealed["pool"]), "build_key": bk, "build": self.report(bk)}
            state["account"] = self.account()
            self.state = state
            if self.live and self.cfg.get("auto"):
                if state.get("sideboard"):
                    self.maybe_advise_sideboard(state["sideboard"])
                elif self.view == "game" and state["game"]:
                    self.maybe_advise_game(state["game"])
                elif self.view == "draft" and state["draft"]:
                    self.maybe_advise_draft(d, state["draft"])
                if sealed and self.cfg["triggers"].get("sealed"):
                    self.maybe_advise_sealed(sealed)
            self.publish_state()
            self.publish_data()

    def game_set(self) -> str | None:
        ev = self.games.event_id
        s = set_from_event(ev) if ev and is_limited(ev) else None
        if not s and self.drafts.draft and is_limited(ev):
            s = self.drafts.draft.set
        return s

    def draft_view(self, d) -> dict:
        ratings = self.ratings.get(d.set)
        pool = d.pool()
        if not pool and d.event in self.drafts.course_pools:
            pool = self.drafts.course_pools[d.event]
        live = d.live_pack()
        if d.key not in self.draft_done_at:
            self.draft_done_at[d.key] = None if d.complete else 0  # None: it was already over when first seen
        elif d.complete and self.draft_done_at[d.key] == 0:
            self.draft_done_at[d.key] = time.time()  # finished just now
        out = {"event": d.event, "set": d.set, "kind": "Quick Draft (bots)" if d.kind == "bot" else "human pod",
               "complete": d.complete, "done_at": self.draft_done_at.get(d.key), "pool": [self.db.card(x)["name"] for x in pool],
               "pool_summary": analysis.pool_summary(self.db, pool, ratings),
               "ratings_status": self.ratings.status(d.set), "next": d.next_pick(), "pack": None, "pick": None,
               "source": None, "analysis": None, "key": d.key, "pool_ids": list(pool),
               "build_key": f"limited:{d.key}", "build": self.report(f"limited:{d.key}") if d.complete else None}
        if d.complete and pool:
            self.limited_pools[d.key] = ("Deck build", d.event, d.set, list(pool))
        if live:
            pk, pi, cards, src = live
            out.update(pack=pk, pick=pi, source=src,
                       analysis=analysis.draft_pick(self.db, cards, pool, (pk, pi), ratings, d.seen))
        return out

    def concede_stakes(self, s: dict, limited: bool) -> str:
        """What conceding costs or saves here, for the concede check (rank tier, best-of-three)."""
        ev = s.get("event") or ""
        parts = []
        try:
            r = self.econ.rank() or {}
        except Exception:
            r = {}
        tier = r.get("l_class" if limited else "c_class")
        ranked = "Ladder" in ev or "Ranked" in ev or "Premier" in ev or "Trad" in ev or "Quick" in ev or "Sealed" in ev
        if ranked and tier == "Bronze":
            parts.append("You're Bronze, where a loss costs no rank: conceding a lost game only saves time.")
        parts.append("A concession counts as a loss like any other; playing on keeps the chance they misplay or time out.")
        if re.search(r"Bo3|Trad|Traditional", ev) or s.get("game_no", 1) > 1:
            parts.append("Best of three: conceding now also hides the rest of your deck before sideboarding.")
        return " ".join(parts)

    def maybe_advise_game(self, s: dict) -> None:
        if s.get("over") and s.get("result"):
            self.track_game(s)
        if s.get("over") and s.get("result") and self.cfg["triggers"].get("review"):
            key = (s["match_id"], s["game_no"], "review")
            if key not in self.done_keys:
                self.done_keys.add(key)
                self.submit(Job(key, "review", f"Review of game {s['game_no']}", prompts.review_prompt(s, s["analysis"]),
                                context={"turn": s["turn"], "decision": "review", "learn": {
                                    "event": s.get("event"), "format": s.get("format"), "turn": s.get("turn"),
                                    "won": any("Game: you won" in r for r in s.get("result") or []),
                                    "opp": ((s.get("analysis") or {}).get("archetype") or {}).get("name")}}))
            return
        key, label = self.game_trigger(s)
        if key is not None and key in self.done_keys and key[2] == "main":
            key, label = self.main_again(s, key, label)
        if key is None or key in self.done_keys:
            return
        self.done_keys.add(key)
        if key[2] == "main":
            self._main_hand[key[:5]] = {c["id"] for c in s.get("hand", [])}
        if key[2] == "idle":
            # Nothing castable and no land to play: say so, so last turn's answer isn't left on screen.
            # Not after this turn's own advice (you spent your mana on the plan: keep the plan in view).
            if self._turn_plans(s):
                return
            self.set_advice({"label": label, "kind": "game", "status": "done", "started": time.time(), "seconds": 0,
                             "provider": "rule (no AI call)", "context": {"turn": s["turn"], "decision": label,
                                                                          "game": self._game_id(s)},
                             "answer": {"do": "Nothing to cast and no land to play.",
                                        "why": "Arena shows no affordable spell or land drop this phase. Attack advice "
                                               "follows if you have attackers. Press Ask now for a fresh look.",
                                        "raw": "Nothing to cast."}}, final=True)
            return
        if key[2] == "playdraw":
            # Always the same answer, and Arena moves on to the mulligan before an AI could reply: no AI call.
            self.set_advice({"label": label, "kind": "game", "status": "done", "started": time.time(), "seconds": 0,
                             "provider": "rule (no AI call)", "context": {"turn": s["turn"], "decision": label,
                                                                          "game": self._game_id(s)},
                             "answer": {"do": "Play first.", "why": "Going first is worth more than the extra card in "
                                        "nearly every Arena format, Bo1 and Limited included.", "raw": "Play first."}},
                            final=True)
            return
        plan = self.follow_plan(s)
        if plan:
            adv = {"label": label, "kind": "game", "status": "done", "started": time.time(), "seconds": 0,
                   "provider": "this turn's plan (no AI call)", "planned": True,
                   "context": {"turn": s["turn"], "decision": label, "game": self._game_id(s), "track": self._track_ctx(s)},
                   "answer": {"do": plan["do"], "why": f"Already covered by this turn's advice ({plan['src']}). "
                                                        "Press Ask now for a fresh look.", "raw": plan["do"]}}
            self.set_advice(adv, final=True)
            log.info("followed the plan: %s", label)
            return
        self.submit(Job(key, "game", label, prompts.game_prompt(s, s["analysis"], self.turn_advice(s)),
                        context={"turn": s["turn"], "decision": label, "game": self._game_id(s), "track": self._track_ctx(s),
                                 "hard": analysis.hard_spot(s)}))

    def main_again(self, s: dict, key: tuple, label: str):
        """The main-phase advice for this phase is done, but a card came into your hand since (Commune with
        Beavers, a Saga chapter, a returned card): advise again, at most twice a phase, so you don't have to ask."""
        base = key[:5]
        before = self._main_hand.get(base)
        hand = {c["id"] for c in s.get("hand", [])}
        if before is None or not (hand - before):
            return None, None
        n = sum(1 for k in self.done_keys if isinstance(k, tuple) and k[:5] == base and len(k) > 5)
        if n >= 2:
            return None, None
        new = [c["name"] for c in s.get("hand", []) if c["id"] in hand - before]
        return base + ("again", n + 1), f"{label} (new card: {', '.join(new[:2])})"

    @staticmethod
    def _track_ctx(s: dict) -> dict:
        """What advice tracking needs to judge this recommendation later: the decision, your cards, mulligans."""
        p = s.get("pending") or {}
        mine = [o["name"] for o in s["me"]["permanents"] if "power" in o]
        att = [o["name"].split(" (", 1)[0] for o in p.get("options", []) if p.get("type") == "DeclareAttackersReq" and o.get("name")]
        return {"ptype": p.get("type"), "mull": p.get("mulligan_count"), "hand": [o["name"] for o in s.get("hand", [])],
                "creatures": mine, "attackers": [n for n in att if n in mine] or None}

    def track_game(self, s: dict) -> None:
        """Game over: score each recommendation against what you did, and if you conceded, how lost the game
        was at that moment. Both are saved locally for the History tab."""
        gid = self._game_id(s)
        if (s.get("actions") or {}).get("conceded") and not self.store.get(f"concession:{gid}"):
            try:
                c = analysis.concession(s)
                c.update(gid=gid, event=s.get("event"), format=s.get("format"), ts=time.time())
                self.store.put(f"concession:{gid}", c)
                log.info("concession %s: %s (turn %s, %s vs %s life)", gid, c["kind"], c["turn"], c["life"], c["their_life"])
            except Exception:
                log.exception("concession analysis failed")
        if self.store.get(f"adherence:{gid}"):
            return
        with self.lock:
            adv = list(self.game_advice.pop(gid, []))
        if not adv:
            return
        try:
            res = adherence.evaluate(gid, adv, s)
            self.store.put(f"adherence:{gid}", res)
            log.info("advice tracking %s: followed %s of %s checked", gid, res["followed"], res["checked"])
        except Exception:
            log.exception("advice tracking failed")

    def adherence_view(self) -> dict:
        rows = self.store.q("select value from kv where key like 'adherence:%'")
        return adherence.summary([json.loads(r[0]) for r in rows])

    def concessions_view(self) -> dict:
        """Your concessions by how lost the game was, with the recent ones that weren't clearly lost."""
        cs = sorted((json.loads(r[0]) for r in self.store.q("select value from kv where key like 'concession:%'")),
                    key=lambda c: c.get("ts") or 0, reverse=True)
        by = {k: sum(1 for c in cs if c["kind"] == k) for k in ("dead", "behind", "mana", "early", "open")}
        conc = self.store.one("select count(*) from matches where reason='Concede' and won=0")
        return {"n": len(cs), "by": by, "open": [c for c in cs if c["kind"] == "open"][:8],
                "early": [c for c in cs if c["kind"] in ("early", "mana")][:4], "all_time": conc[0] if conc else None}

    @staticmethod
    def _game_id(s: dict) -> str:
        return f"{s.get('match_id')}#{s.get('game_no')}"

    def _turn_plans(self, s: dict) -> list[tuple[str, str]]:
        """(label, DO) of finished advice from earlier in this turn of this game, oldest first."""
        gid = self._game_id(s)
        with self.lock:
            hist = list(self.history)
        out = []
        for a in reversed(hist):
            c = a.get("context") or {}
            do = (a.get("answer") or {}).get("do") if a.get("status") == "done" else None
            if do and a.get("kind") == "game" and c.get("game") == gid and c.get("turn") == s.get("turn"):
                out.append((a["label"], do))
        return out[-4:]

    def turn_advice(self, s: dict) -> list[str]:
        """Finished advice from earlier in this turn, oldest first, so answers stay consistent."""
        return [f"{lab}: {do}" for lab, do in self._turn_plans(s)]

    def follow_plan(self, s: dict) -> dict | None:
        """A decision this turn's advice already answered: the attack step after a main-phase plan that covered
        combat, or a target/choice whose source and pick the plan named. Saves an AI call."""
        if not self.cfg.get("follow_plan", True):
            return None
        if (s.get("analysis") or {}).get("concede"):
            return None  # a likely-lost board deserves a fresh look, not the earlier plan
        p = s.get("pending") or {}
        t = p.get("type")
        plans = self._turn_plans(s)
        if t == "DeclareAttackersReq":
            for lab, do in reversed(plans):
                if lab.startswith(("Precombat", "Asked")) and re.search(r"\b(attack|combat|swing)", do, re.I):
                    return {"do": do, "src": lab}
        elif t == "SelectTargetsReq":
            # Not SelectNReq: those choices are mostly among cards just milled, drawn or revealed, which the
            # earlier plan couldn't see (Overlord's return, Jadzi's discard); a name match there misleads.
            # The AI writes curly apostrophes and short names ("cast Shardmage’s Rescue on Vendor"), and ability
            # sources come as "ability of Spellbook Vendor".
            src = re.sub(r"^ability of ", "", (p.get("source") or "").split(" (", 1)[0]).replace("’", "'")
            names = sorted({o["name"].split(" (", 1)[0] for o in p.get("options", []) if o.get("name")})
            others = [n for n in names if n.replace("’", "'") != src]
            for lab, do in reversed(plans):
                do_n = do.replace("’", "'")
                if not src or not adherence.named(do_n, [src]):
                    continue
                cands = [n.replace("’", "'") for n in others]
                # Look first at the clause that casts the source ("He's Dead, Jim on Dal R'El, then attack with
                # Listener"), so creatures the plan only attacks with don't make it ambiguous.
                hits = []
                for f in adherence.forms([src])[src]:
                    m = re.search(r"(?<![\w-])" + re.escape(f) + r"(?![\w'-])", do_n)
                    if m:
                        clause = re.split(r"[.;]|,\s|\bthen\b", do_n[m.end():], maxsplit=1)[0]
                        hits = adherence.named(clause, cands)
                        break
                if len(hits) != 1:
                    hits = adherence.named(do_n, cands)
                if len(hits) == 1:
                    return {"do": f"{hits[0]}, as planned: {do}", "src": lab}
        return None

    def sideboard_view(self, sb: dict) -> dict:
        names = lambda ids: [self.db.card(x)["name"] for x in ids]
        opp = [self.db.card(x)["name"] for x in self.games.match_seen if "Land" not in self.db.card(x)["type"]]
        g = self.games.game
        won = lost = 0
        if g is not None and g.match_id:
            r = self.store.one("select games_won, games_lost from matches where match_id=?", (g.match_id,))
            if r:
                won, lost = r[0] or 0, r[1] or 0
        from collections import Counter as _C
        group = lambda ids: [f"{n}x {c}" for c, n in sorted(_C(names(ids)).items())]
        return {"match_id": sb["match_id"], "next_game": sb["next_game"], "deck": group(sb["deck"]),
                "side": group(sb["side"]), "opp_cards": opp, "record": f"{won}-{lost}", "event": self.games.event_id}

    def maybe_advise_sideboard(self, v: dict) -> None:
        if not self.cfg["triggers"].get("sideboard"):
            return
        key = ("sideboard", v["match_id"], v["next_game"])
        if key in self.done_keys:
            return
        self.done_keys.add(key)
        pr = self.stats.predict_opponent(v["opp_cards"], "Constructed", v["event"]) if v["opp_cards"] else None
        self.submit(Job(key, "sideboard", f"Sideboarding for game {v['next_game']}",
                        prompts.sideboard_prompt(v["event"] or "Bo3", v["deck"], v["side"], v["opp_cards"], v["record"],
                                                 pr if pr and pr["similar"] >= 2 else None)))

    def maybe_advise_sealed(self, sealed: dict) -> None:
        key = ("sealed", sealed["course"])
        if key in self.done_keys:
            return
        self.done_keys.add(key)
        self.limited_job(sealed["course"], "Sealed deck build", sealed["event"], sealed["set"], sealed["pool"], done_key=key)

    def _learning_start(self) -> None:
        """Seed lessons from earlier reviews on first run, then bring the playbook up to date."""
        try:
            n = self.learning.backfill(self.advice_log)
            if n:
                log.info("learning: seeded %d lessons from earlier reviews", n)
            self.learning.maybe_update()
        except Exception:
            log.exception("learning start failed")

    def latest_pool(self):
        """(label, event, set, pool grpIds) of your most recent draft or sealed pool: the live one, else the saved one."""
        if self.drafts.sealed:
            s = self.drafts.sealed
            return ("Sealed deck build", s["event"], s["set"], list(s["pool"]))
        d = self.drafts.draft
        if d is not None and d.complete and d.pool():
            return ("Deck build", d.event, d.set, list(d.pool()))
        r = self.store.one("select event, set_code, pool from drafts where pool is not null and pool != '[]' order by start desc limit 1")
        if r:
            pool = json.loads(r["pool"] or "[]")
            if len(pool) >= 20:
                return ("Deck build", r["event"], r["set_code"], pool)
        return None

    def limited_job(self, ident: str, label: str, event: str, set_code: str | None, pool: list[int],
                    params: dict | None = None, done_key=None) -> str:
        """Build a 40-card deck from a draft or sealed pool (AI, checked against the pool)."""
        p = self.autobuild.clean({**(params or {}), "format": "Limited"})
        prompt = self.autobuild.limited_prompt(p, list(pool), self.ratings.get(set_code), event,
                                               self.ratings.status(set_code))
        rk = f"limited:{ident}"
        self.limited_pools[ident] = (label, event, set_code, list(pool))
        self.submit(Job(done_key or ("limited", ident, time.time()), "deck", label, prompt,
                        context={"limited": True, "report": rk, "params": p, "pool": list(pool),
                                 "set_hint": f"set {set_code}" if set_code else ""}))
        return rk

    def game_trigger(self, s: dict):
        p = s.get("pending")
        if not p or s.get("over"):
            return None, None
        tr = self.cfg["triggers"]
        base = (s["match_id"], s["game_no"])
        t, turn = p["type"], s["turn"]
        if t == "MulliganReq" and tr["mulligan"]:
            return base + ("mull", p.get("mulligan_count"), p.get("msg_id")), "Mulligan"
        if t == "ChooseStartingPlayerReq" and tr["mulligan"]:
            return base + ("playdraw",), "Play or draw"
        if t == "DeclareAttackersReq" and tr["attack"] and p.get("attackers"):
            return base + ("atk", turn), f"Attacks, turn {turn}"
        if t == "DeclareBlockersReq" and tr["block"] and any(b.get("attackers") for b in p.get("blocks", [])):
            return base + ("blk", turn), f"Blocks, turn {turn}"
        if t == "SelectTargetsReq" and tr["targets"] and len(p.get("options", [])) > 1:
            src = (p.get("source") or "spell").split(" (", 1)[0]
            return base + ("tgt", turn, p.get("source_id")), f"Target for {src}"
        if t in ("GroupReq", "SelectNReq", "SearchReq") and tr["choices"] and p.get("options"):
            src = (p.get("source") or "").split(" (", 1)[0]
            if src.startswith("#"):
                src = ""  # an object the log never described (Cavern of Souls' type choice)
            ctx = p.get("context") or "Choice"
            nice = ctx if ctx in ("Scry", "Surveil", "Search") else "Choose"
            return base + ("choice", p.get("msg_id")), f"{nice} for {src}" if src else nice
        if t == "ActionsAvailableReq":
            opts = [o for o in p.get("options", []) if o.get("affordable", True)]
            casts = [o for o in opts if o["action"] in ("Cast", "CastAdventure", "CastMDFC", "Activate", "PlayMDFC")]
            plays = [o for o in opts if o["action"] in ("Play", "PlayMDFC")]
            if s["active"] == "me" and s["phase"] in ("Main1", "Main2") and tr["main"] and not s["stack"]:
                if casts or (plays and s["phase"] == "Main1"):
                    return base + ("main", turn, s["phase"]), f"{'Precombat' if s['phase'] == 'Main1' else 'Postcombat'} main, turn {turn}"
                if s["phase"] == "Main1":
                    return base + ("idle", turn), f"Precombat main, turn {turn}"
            if s["active"] == "opp" and tr["response"] and casts:
                opp_stack = [x for x in s["stack"] if x["who"] == "opp" and "id" in x]  # spells, not abilities
                attacking = [o for o in s["opp"]["permanents"] if o.get("attacking")]
                if opp_stack:
                    return base + ("resp", turn, opp_stack[0].get("id") or opp_stack[0]["name"]), \
                        f"Respond to {opp_stack[0]['name']}"
                if attacking and s["step"] in ("DeclareBlock", "DeclareAttack"):
                    return base + ("resp-combat", turn), "Opponent attacking: use an instant?"
        return None, None

    def maybe_advise_draft(self, d, view: dict) -> None:
        tr = self.cfg["triggers"]
        if view["analysis"] and tr["draft"]:
            key = ("pick", d.key, view["pack"], view["pick"])
            if key not in self.done_keys:
                self.done_keys.add(key)
                self.submit(Job(key, "pick", f"Pick P{view['pack']}p{view['pick']}", prompts.draft_prompt(view),
                                context={"pack": view["pack"], "pick": view["pick"], "draft": DraftSaver.key(d)}))
        elif d.complete and tr["deck"] and view["pool"]:
            key = ("deck", d.key)
            if key not in self.done_keys:
                self.done_keys.add(key)
                self.limited_job(d.key, "Deck build", d.event, d.set, view["pool_ids"], done_key=key)
        elif not d.complete and d.kind == "human" and not view["analysis"] and self.cfg.get("auto_screen_draft"):
            key = ("screen", d.key, *view["next"])
            if key not in self.done_keys:
                # Arena usually logs the pack a moment later: only read the screen if it still hasn't after a wait.
                if key not in self._screen_wait:
                    self._screen_wait[key] = time.time()
                    threading.Timer(SCREEN_WAIT + 0.5, lambda: self.refresh(force=True)).start()
                if time.time() - self._screen_wait[key] < SCREEN_WAIT:
                    return
                self.done_keys.add(key)
                self.submit(Job(key, "screen", f"Reading pack P{view['next'][0]}p{view['next'][1]} from screen",
                                context={"next": view["next"], "draft": d.key}))

    # ── AI worker ───────────────────────────────────────────────────────────
    def submit(self, job: Job) -> None:
        with self.job_cv:
            if self.current is not None and self.current.kind != "screen":
                self.current.cancel.set()  # the newest decision wins
            self.next_job = job
            self.job_cv.notify()
        log.info("queued: %s", job.label)

    def seventeen(self, action: str, tok: str | None = None) -> dict:
        """Settings → 17lands upload: save the token, enable or disable the uploader."""
        from . import seventeen as sl
        cfg = self.cfg.setdefault("seventeenlands", {})
        if action == "token":
            sl.set_token(tok or "")
            if cfg.get("enabled"):
                sl.stop()
                sl.start(self.log_path)
        elif action == "enable":
            sl.start(self.log_path)
            cfg["enabled"] = True
            save_config(self.cfg, self.config_path)
        elif action == "disable":
            sl.stop()
            cfg["enabled"] = False
            save_config(self.cfg, self.config_path)
        return sl.status(bool(cfg.get("enabled")))

    def _resume_17lands(self) -> None:
        """At startup: keep uploading if it was turned on (the background unit doesn't survive a reboot)."""
        if (self.cfg.get("seventeenlands") or {}).get("enabled"):
            from . import seventeen as sl
            try:
                sl.start(self.log_path)
            except Exception as e:
                log.warning("17lands upload not started: %s", e)

    def set_notify(self, on: bool) -> None:
        self.cfg["notify"] = bool(on)
        save_config(self.cfg, self.config_path)
        self.publish_status()
        if on:
            self.notify("Notifications on", "You'll see the DO line here when advice is ready.")

    def set_follow_plan(self, on: bool) -> None:
        self.cfg["follow_plan"] = bool(on)
        save_config(self.cfg, self.config_path)
        self.publish_status()

    def set_auto_update(self, meta: list | None = None, new_card_images: bool | None = None) -> None:
        from .meta import FORMATS
        au = self.cfg.setdefault("auto_update", {})
        if meta is not None:
            au["meta"] = [f for f in FORMATS if f in meta]
        if new_card_images is not None:
            au["new_card_images"] = bool(new_card_images)
        save_config(self.cfg, self.config_path)

    def overlay(self, action: str = "toggle", mode: str | None = None) -> dict:
        """Pop out ("open": a fresh mini panel), close ("close"), hide/show ("toggle"), or choose how it pops out
        ("mode": "overlay" stays on top of fullscreen Arena; "window" is a normal window you drag anywhere)."""
        from .overlay import toggle
        if action == "mode" and mode in ("overlay", "window"):
            self.cfg.setdefault("overlay", {})["mode"] = mode
            save_config(self.cfg, self.config_path)
            self.publish_status()
            r = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "mtgai-overlay"]).returncode == 0 \
                if shutil.which("systemctl") else False
            return toggle(self.cfg, "open") if r else {"ok": True, "mode": mode}  # reopen it the new way if open
        return toggle(self.cfg, action if action in ("open", "close", "toggle") else "toggle")

    def ask_again(self) -> None:
        """Panel button: advise on whatever is on screen now, even if already advised."""
        with self.job_cv:
            cur = self.current or self.next_job
            if cur is not None and isinstance(cur.key, tuple) and cur.key[0] == "manual" and time.time() - cur.key[1] < 4:
                return  # a second press while the first is still thinking would only cancel it
        with self.lock:
            st = self.state
            if self.view == "game" and st.get("game"):
                s = st["game"]
                self.submit(Job(("manual", time.time()), "game", f"Asked: turn {s['turn']} {s['phase']}",
                                prompts.game_prompt(s, s["analysis"], self.turn_advice(s)),
                                context={"turn": s["turn"], "game": self._game_id(s), "track": self._track_ctx(s),
                                         "hard": analysis.hard_spot(s)}))
            elif self.view == "draft" and st.get("draft"):
                dv = st["draft"]
                if dv.get("analysis"):
                    self.submit(Job(("manual", time.time()), "pick", f"Asked: P{dv['pack']}p{dv['pick']}",
                                    prompts.draft_prompt(dv)))
                elif not dv["complete"]:
                    self.read_screen()

    def read_screen(self) -> None:
        d = self.drafts.draft
        if d is None:
            return
        nxt = d.next_pick()
        self.submit(Job(("screen-manual", time.time()), "screen", f"Reading pack P{nxt[0]}p{nxt[1]} from screen",
                        context={"next": nxt, "draft": d.key}))

    def worker(self) -> None:
        while not self.stop.is_set():
            with self.job_cv:
                while self.next_job is None and not self.stop.is_set():
                    self.job_cv.wait(0.5)
                if self.stop.is_set():
                    return
                job, self.next_job = self.next_job, None
                self.current = job
            try:
                self.run_job(job)
            except Exception:
                log.exception("job failed")
            finally:
                with self.job_cv:
                    self.current = None

    def run_job(self, job: Job) -> None:
        t0 = time.time()
        limited = job.context.get("limited")
        adv = {"label": job.label, "kind": job.kind, "status": "thinking", "started": t0, "provider":
               self.provider.label() + (f" · {self.cfg.get('build_effort', 'high')} effort for the build" if limited else
                                        f" · {self.cfg.get('hard_effort', 'medium')} for a hard spot" if job.context.get("hard") else ""),
               "context": job.context}
        self.set_advice(adv)
        kdir = Path(self.cfg["knowledge_dir"])
        system = (prompts.BUILD_SYSTEM if limited else prompts.SYSTEM) + prompts.knowledge(kdir)
        user = prompts.with_context(job.prompt, prompts.notes(kdir, job.kind, job.prompt + " " + (job.context.get("set_hint") or "")),
                                    self.learning.prompt_text(job.kind, job.prompt))
        if limited:
            self._limited_report(job, {"label": job.label, "status": "thinking", "started": t0})
        try:
            if job.kind == "screen":
                self.screen_job(job, adv)
                return
            llm._usage.value = None
            # Draft/sealed deck builds have no clock: think harder than live advice does.
            # Hard spots (lethal, a deadly swing back, a big board) get medium; the rest stay fast.
            effort = self.cfg.get("build_effort", "high") if limited else \
                self.cfg.get("hard_effort", "medium") if job.context.get("hard") else None
            text = self.provider.ask(system, user, image=job.image, cancel=job.cancel,
                                     timeout=max(self.cfg.get("timeout", 90), 420) if limited else self.cfg.get("timeout", 90),
                                     effort=effort)
            adv.update(status="done", answer=prompts.parse_answer(text), seconds=round(time.time() - t0, 1),
                       usage=llm.last_usage())
            if job.kind == "pick" and job.context.get("draft"):
                k = f"pickadv:{job.context['draft']}"
                saved = self.store.get(k) or {}
                saved[f"{job.context['pack']}-{job.context['pick']}"] = adv["answer"].get("do", "")
                self.store.put(k, saved)
        except llm.Cancelled:
            adv.update(status="superseded", seconds=round(time.time() - t0, 1))
            if isinstance(job.key, tuple) and len(job.key) > 2 and job.key[2] == "main":
                # You acted before the plan arrived (cast an Aura, so a target prompt replaced it). Let the plan
                # fire again when this main phase comes back, from the board as it is then.
                self.done_keys.discard(job.key)
        except Exception as e:
            adv.update(status="error", error=str(e), seconds=round(time.time() - t0, 1))
        self.set_advice(adv, final=True)
        self._log_advice(job, adv)
        if job.kind == "review" and adv.get("status") == "done" and job.context.get("learn"):
            try:
                self.learning.add_game_review(job.context["learn"], adv.get("answer") or {})
            except Exception:
                log.exception("saving the lesson failed")
        if limited:
            rep = {k: adv.get(k) for k in ("label", "status", "answer", "seconds", "provider", "error")}
            rep["at"] = time.strftime("%Y-%m-%d %H:%M")
            if adv.get("status") == "done":
                try:
                    rep["build"] = self.autobuild.parse((adv.get("answer") or {}).get("raw") or "",
                                                        job.context.get("params") or {}, job.context.get("pool") or [])
                except Exception as e:
                    log.exception("limited build parse failed")
                    rep["build"] = {"issues": [f"Couldn't read the deck from the answer: {e}"], "deck": None}
            self._limited_report(job, rep)

    def _limited_report(self, job: Job, rep: dict) -> None:
        key = job.context["report"]
        self.reports[key] = rep
        if rep.get("status") != "thinking":
            self.store.put(f"report:{key}", rep)
        self.hub.publish("report", {"key": key, "report": rep})

    def screen_job(self, job: Job, adv: dict) -> None:
        """Human drafts: screenshot Arena, have the AI read the card names, then rank and advise."""
        t0 = time.time()
        img = self.screenshot()
        if not img:
            adv.update(status="error", error="Screenshot failed (is grim installed and screenshot_output right?)")
            self.set_advice(adv, final=True)
            return
        text = self.provider.ask("You read card names from MTG Arena screenshots.", prompts.PACK_OCR, image=img,
                                 cancel=job.cancel, timeout=self.cfg.get("timeout", 90))
        names = [ln.strip(" -•*\t") for ln in text.splitlines() if ln.strip(" -•*\t")]
        with self.lock:
            d = self.drafts.draft
            if d is None or d.key != job.context.get("draft"):
                return
            if not names or names[0].upper() == "NONE":
                adv.update(status="error", error="No draft pack visible on screen.", seconds=round(time.time() - t0, 1))
                self.set_advice(adv, final=True)
                return
            found = [c for _, c in self.db.search(names, d.set) if c]
            nxt = tuple(job.context["next"])
            d.screen_pack = (nxt[0], nxt[1], [c["id"] for c in found])
            missed = [n for n, c in self.db.search(names, d.set) if not c]
            log.info("screen pack %s: %d cards, missed %s", nxt, len(found), missed)
            self.drafts.changed = True
        adv.update(status="done", answer={"do": f"Read {len(found)} cards from the screen"
                                               + (f" (couldn't match: {', '.join(missed)})" if missed else ""),
                                          "raw": text}, seconds=round(time.time() - t0, 1))
        self.set_advice(adv, final=True)
        self.refresh(force=True)  # ranks the pack and queues the pick advice

    def screenshot(self) -> str | None:
        if not shutil.which("grim"):
            return None
        out = STATE / "screens"
        out.mkdir(parents=True, exist_ok=True)
        path = out / "pack.png"
        cmd = ["grim", "-l", "1"]
        if self.cfg.get("screenshot_output"):
            cmd += ["-o", self.cfg["screenshot_output"]]
        r = subprocess.run(cmd + [str(path)], capture_output=True, timeout=15)
        if r.returncode != 0 and self.cfg.get("screenshot_output"):
            r = subprocess.run(["grim", "-l", "1", str(path)], capture_output=True, timeout=15)
        return str(path) if r.returncode == 0 else None

    def set_advice(self, adv: dict, final: bool = False) -> None:
        with self.lock:
            self.advice = dict(adv)
            if final and adv["status"] in ("done", "error"):
                self.history.appendleft(dict(adv))
            c = adv.get("context") or {}
            if final and adv["status"] == "done" and adv.get("kind") == "game" and c.get("game") and c.get("track"):
                self.game_advice.setdefault(c["game"], []).append(
                    {"label": adv.get("label"), "turn": c.get("turn"), "do": (adv.get("answer") or {}).get("do"),
                     "ctx": c["track"], "planned": bool(adv.get("planned"))})
        self.hub.publish("advice", {"advice": self.advice, "history": list(self.history)})
        if final and adv["status"] == "done" and adv.get("kind") in ("game", "pick") and self.cfg.get("notify") \
                and not str(adv.get("label", "")).startswith("Review"):
            self.notify(adv.get("label") or "Advice", (adv.get("answer") or {}).get("do") or "")

    _notify_id = None

    def notify(self, title: str, body: str) -> None:
        """Desktop notification (notify-send), replacing the previous one so they don't pile up."""
        exe = shutil.which("notify-send")
        if not exe or not body:
            return

        def run():
            cmd = [exe, "-a", "MTGAI", "-u", "low", "-t", "9000", "-p"]
            if self._notify_id:
                cmd += ["-r", str(self._notify_id)]
            try:
                out = subprocess.run(cmd + [f"MTGAI · {title}", body[:300]], capture_output=True, text=True, timeout=5)
                self._notify_id = int(out.stdout.strip() or 0) or None
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        threading.Thread(target=run, daemon=True).start()

    ADVICE_LOG_MAX = 20 * 1024 * 1024

    def _log_advice(self, job: Job, adv: dict) -> None:
        try:
            if self.advice_log.is_file() and self.advice_log.stat().st_size > self.ADVICE_LOG_MAX:
                self.advice_log.replace(self.advice_log.with_name(self.advice_log.name + ".1"))  # keep one old file
            with open(self.advice_log, "a") as fh:
                fh.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "label": job.label, "prompt": job.prompt,
                                     "status": adv["status"], "answer": (adv.get("answer") or {}).get("raw"),
                                     "error": adv.get("error"), "seconds": adv.get("seconds"),
                                     "provider": adv["provider"], "usage": adv.get("usage")}) + "\n")
        except OSError:
            pass

    # ── side lane: reports you ask for (deck review, economy plan, deck ideas) ─
    def submit_side(self, job: Job) -> None:
        with self.side_cv:
            if any(j.report == job.report for j in self.side_q):
                return
            self.side_q.append(job)
            self.side_cv.notify()
        self.reports[job.report] = {"label": job.label, "status": "queued", "started": time.time()}
        self.hub.publish("report", {"key": job.report, "report": self.reports[job.report]})

    def side_worker(self) -> None:
        while not self.stop.is_set():
            with self.side_cv:
                while not self.side_q and not self.stop.is_set():
                    self.side_cv.wait(0.5)
                if self.stop.is_set():
                    return
                job = self.side_q.popleft()
            t0 = time.time()
            rep = {"label": job.label, "status": "thinking", "started": t0, "provider": self.provider.label()}
            self.reports[job.report] = rep
            self.hub.publish("report", {"key": job.report, "report": rep})
            system = job.context.get("system") or prompts.SYSTEM
            user = job.prompt
            if not job.context.get("no_knowledge"):
                kdir = Path(self.cfg["knowledge_dir"])
                system += prompts.knowledge(kdir)
                user = prompts.with_context(job.prompt, prompts.notes(kdir, "report", job.prompt), self.learning.prompt_text())
            try:
                llm._usage.value = None
                text = self.provider.ask(system, user, cancel=job.cancel, timeout=max(self.cfg.get("timeout", 90), 180))
                rep.update(status="done", answer=prompts.parse_answer(text), seconds=round(time.time() - t0, 1),
                           at=time.strftime("%Y-%m-%d %H:%M"), usage=llm.last_usage())
            except llm.Cancelled:
                rep.update(status="superseded")
            except Exception as e:
                rep.update(status="error", error=str(e))
            if rep.get("status") == "done" and job.report == "autobuild":
                try:
                    rep["build"] = self.autobuild.parse(rep["answer"].get("raw") or "", job.context.get("params") or {},
                                                        job.context.get("pool"))
                except Exception as e:
                    log.exception("autobuild parse failed")
                    rep["build"] = {"issues": [f"Couldn't read the deck from the answer: {e}"], "deck": None, "upgrades": []}
            if rep.get("status") == "done" and job.report.startswith(("deck:", "ideas:")):
                try:
                    rep["checks"] = self.check_cards(rep["answer"].get("raw") or "", job.report)
                except Exception:
                    log.exception("card check failed")
            if rep.get("status") == "done":
                try:
                    if job.report == "playbook":
                        self.learning.finish(rep, job.context.get("through") or time.time())
                    elif job.report.startswith("draftreview:"):
                        self.learning.add_draft_review(job.label.split(": ", 1)[-1], rep.get("answer") or {})
                except Exception:
                    log.exception("learning update failed")
            self.reports[job.report] = rep
            self.store.put(f"report:{job.report}", rep)
            self.hub.publish("report", {"key": job.report, "report": rep})
            self._log_advice(job, rep)
            if job.report == "playbook":
                self.hub.publish("data", {"areas": ["history"]})

    def check_cards(self, text: str, key: str) -> list[dict]:
        """Cards the AI suggests adding: do they exist, do you own them, are they legal in the format?"""
        import re
        names = []
        for m in re.finditer(r"\+\s?(\d+)x?\s+([A-Z][^,;.()\n]+?)(?=\s*(?:[,;.()\n]|$|\s-\d|\s\+\d))", text):
            names.append((int(m.group(1)), m.group(2).strip()))
        if key.startswith("ideas:"):
            for m in re.finditer(r"(?:^|[,:]\s*)(\d)x?\s+([A-Z][^,;()\n]+?)(?=\s*(?:\(craft\))?\s*(?:,|;|$|\n))", text):
                names.append((int(m.group(1)), m.group(2).strip()))
        if not names:
            return []
        fmt_name = key.split(":", 1)[1] if key.startswith("ideas:") else None
        if key.startswith("deck:"):
            r = self.store.one("select format from decks where deck_id=?", (key[5:],))
            fmt_name = r[0] if r else None
        if key.startswith("build:"):
            b = self.lib.get_build(key[6:])
            fmt_name = b["format"] if b else None
        fm = self.decks.fmt(fmt_name)
        self.coll.refresh()
        out, seen = [], set()
        from .collection import legal
        for n, raw in names:
            (_, c), = self.db.search([raw])
            if c is None:
                out.append({"name": raw, "found": False})
                continue
            if c["name"] in seen or "Basic" in c["type"]:
                continue
            seen.add(c["name"])
            owned = self.coll.owned(c["name"]) if self.coll.available else None
            out.append({"name": c["name"], "found": True, "want": n, "owned": owned, "rarity": c["rarity"],
                        "legal": (not legal(self.db, [c["id"]], fm)) if fm else None})
        return out

    def report(self, key: str) -> dict | None:
        return self.reports.get(key) or self.store.get(f"report:{key}")

    def ask_report(self, kind: str, arg: str | None = None) -> str | None:
        if kind == "deck" and arg:
            ctx = self.decks.review_context(arg)
            if not ctx:
                return None
            key = f"deck:{arg}"
            self.submit_side(self._side_job(key, f"Deck review: {ctx['name']}", prompts.deck_review_prompt(ctx)))
            return key
        if kind == "build" and arg:
            b = self.lib.get_build(arg)
            if not b:
                return None
            ctx = self.build_review_context(b)
            key = f"build:{arg}"
            self.submit_side(self._side_job(key, f"Deck review: {b['name']}", prompts.deck_review_prompt(ctx)))
            return key
        if kind == "limited":
            a = arg if isinstance(arg, dict) else {}
            src = self.limited_pools.get(str(a.get("ident")))
            if not src:
                return None
            label, event, set_code, pool = src
            return self.limited_job(str(a.get("ident")), label, event, set_code, pool, params=a)
        if kind == "autobuild":
            p = self.autobuild.clean(arg if isinstance(arg, dict) else {})
            if p["format"] == "Limited":
                # Limited means your latest draft or sealed pool and a 40-card deck, not your whole collection.
                src = self.latest_pool()
                if not src:
                    self.reports["autobuild"] = {"label": "AI deck build", "status": "error",
                                                 "error": "No draft or sealed pool yet: draft (or open Sealed) first."}
                    self.hub.publish("report", {"key": "autobuild", "report": self.reports["autobuild"]})
                    return "autobuild"
                label, event, set_code, pool = src
                job = self._side_job("autobuild", f"AI deck build: 40 cards from your {event} pool",
                                     self.autobuild.limited_prompt(p, list(pool), self.ratings.get(set_code), event,
                                                                   self.ratings.status(set_code)))
                job.context = {"params": p, "system": prompts.BUILD_SYSTEM, "pool": list(pool)}
                self.reports.pop("autobuild", None)
                self.submit_side(job)
                return "autobuild"
            job = self._side_job("autobuild", f"AI deck build: {p['format']} {p['colors'] or 'any colors'}",
                                 self.autobuild.prompt(p))
            job.context = {"params": p, "system": prompts.BUILD_SYSTEM}
            self.reports.pop("autobuild", None)
            self.submit_side(job)
            return "autobuild"
        if kind == "draftreview" and arg:
            v = self.draft_replay(str(arg))
            if not v:
                return None
            key = f"draftreview:{arg}"
            self.submit_side(self._side_job(key, f"Draft review: {v['event']}", prompts.draft_review_prompt(v, self.db)))
            return key
        if kind == "meta":
            fmt = arg or "Standard"
            v = self.meta.view(fmt)
            if not v["decks"]:
                return None
            sm = self.stats.summary()
            recent = "; ".join(f"{d['key']} {d['w']}-{d['l']}" for d in sm["by_deck"][:5])
            key = f"meta:{fmt}"
            self.submit_side(self._side_job(key, f"Which {fmt} meta deck to build", prompts.meta_prompt(fmt, v, recent)))
            return key
        if kind == "economy":
            self.submit_side(self._side_job("economy", "Gold & gems plan", prompts.economy_prompt(self.economy_context())))
            return "economy"
        if kind == "ideas":
            fmt = arg or "Standard"
            fm = (self.store.get("formats") or {}).get(fmt)
            self.coll.refresh()
            if not fm or not self.coll.available:
                return None
            owned = [f"{c['name']} x{c['owned']}" for c in self.coll.owned_in(fm["sets"], "RM")]
            inv = self.econ.inventory() or {}
            wc = {"rare": inv.get("wc_r"), "mythic": inv.get("wc_m"), "uncommon": inv.get("wc_u"), "common": inv.get("wc_c")}
            sm = self.stats.summary()
            recent = "; ".join(f"{d['key']} {d['w']}-{d['l']}" for d in sm["by_deck"][:5])
            key = f"ideas:{fmt}"
            self.submit_side(self._side_job(key, f"Deck ideas: {fmt}", prompts.deck_ideas_prompt(fmt, owned, wc, recent)))
            return key
        return None

    def build_review_context(self, b: dict) -> dict:
        """A deck-builder deck in the shape deck_review_prompt expects (no match history yet)."""
        a = self.lib.analyze(b)
        group = lambda xs: sorted(((self.db.card(g)["name"], n) for g, n in xs), key=lambda kv: kv[0])
        ctx = {"name": b["name"], "format": b["format"], "record": "new deck, not played yet", "on_play": "-",
               "on_draw": "-", "curve": a["curve"], "list": group(b["main"] + b["command"]), "side": group(b["side"]),
               "illegal": a["illegal"]}
        inv = self.econ.inventory() or {}
        ctx["wildcards"] = {"common": inv.get("wc_c"), "uncommon": inv.get("wc_u"), "rare": inv.get("wc_r"),
                            "mythic": inv.get("wc_m")}
        fm = self.lib.fmt(b["format"])
        if self.coll.available and fm:
            cols = "".join(c for c in "WUBRG" if any(c in self.db.card(g)["colors"] for g, _ in b["main"]))
            in_deck = {n for n, _ in ctx["list"]}
            seen, opts = set(), []
            for c in self.coll.owned_in(fm["sets"], "RM", cols or None):
                if c["name"] not in in_deck and c["name"] not in seen and "Basic" not in c["type"]:
                    seen.add(c["name"])
                    opts.append(f"{c['name']} {c['cost']} x{c['owned']}")
            ctx["owned_options"] = opts
        if a["missing"] and a["missing"]["cards"]:
            ctx["missing"] = [f"{m['need']}x {m['name']} ({m['rarity']})" for m in a["missing"]["cards"]]
        ctx["size"] = f"{a['count']} cards (target {a['size']})"
        return ctx

    # ── draft history and replay ─────────────────────────────────────────────
    def _draft_course(self, event: str, start: str | None):
        """The event entry a saved draft belongs to (repeat runs of a Quick Draft share the event name)."""
        rows = self.store.q("select wins, losses, joined, deck_main from courses where event=? order by joined", (event,))
        best = None
        for r in rows:
            if not start or not r["joined"] or r["joined"] <= start or best is None:
                best = r
        return best

    def drafts_list(self) -> list[dict]:
        out = []
        for r in self.store.q("select draft_key, event, set_code, kind, start, picks from drafts order by start desc"):
            c = self._draft_course(r["event"], r["start"])
            out.append({"key": r["draft_key"], "event": self.loc.event_title(r["event"]), "set": r["set_code"],
                        "kind": r["kind"], "start": r["start"], "picks": len(json.loads(r["picks"] or "[]")),
                        "record": {"w": c["wins"], "l": c["losses"]} if c else None,
                        "review": (self.report(f"draftreview:{r['draft_key']}") or {}).get("status")})
        return out

    def draft_replay(self, key: str) -> dict | None:
        r = self.store.one("select * from drafts where draft_key=?", (key,))
        if not r:
            return None
        ratings = self.ratings.get(r["set_code"]) if r["set_code"] else None
        advice = self.store.get(f"pickadv:{key}") or {}
        pool, seen, steps = [], {}, []
        top1 = top3 = followed = advised_n = 0
        for p in json.loads(r["picks"] or "[]"):
            pk, pi, pack, took = p["pack"], p["pick"], p["seen"], p["took"]
            step = {"pack": pk, "pick": pi, "took": took, "rows": [], "took_rank": None,
                    "advice": advice.get(f"{pk}-{pi}"), "advised": None}
            if pack:
                seen[(pk, pi)] = pack
                a = analysis.draft_pick(self.db, pack, pool, (pk, pi), ratings, seen)
                step["rows"] = [{"id": x["id"], "name": x["name"], "score": x["score"], "gih": x["gih"], "est": x.get("est"), "fit": x["fit"]}
                                for x in a["rows"]]
                step["lane"] = a["lane"]
                names = [x["name"] for x in a["rows"]]
                for i, x in enumerate(a["rows"]):
                    if x["id"] in took:
                        step["took_rank"], step["took_rated"] = i + 1, x["gih"] is not None and not x.get("est")
                        break
                if step["took_rank"] and step.get("took_rated"):
                    top1 += step["took_rank"] == 1
                    top3 += step["took_rank"] <= 3
                if step["advice"]:
                    step["advised"] = next((n for n in names if n in step["advice"]), None)
                    if step["advised"]:
                        advised_n += 1
                        followed += any(self.db.card(g)["name"] == step["advised"] for g in took)
            pool += took
            steps.append(step)
        ranked = sum(1 for s in steps if s["took_rank"] and s.get("took_rated"))
        c = self._draft_course(r["event"], r["start"])
        build = None
        for bk in (f"limited:{r['event']}", f"limited:{key.split('#')[0]}"):
            rep_ = self.report(bk)
            if rep_ and rep_.get("status") == "done":
                build = (rep_.get("build") or {}).get("deck")
                break
        played = Counter(self.db.card(g)["name"] for g in json.loads(c["deck_main"] or "[]")) if c else None
        return {"key": key, "event": self.loc.event_title(r["event"]), "event_id": r["event"], "set": r["set_code"],
                "kind": r["kind"], "start": r["start"], "steps": steps, "pool": pool,
                "ratings": self.ratings.status(r["set_code"]) if r["set_code"] else "no set",
                "summary": {"picks": len(steps), "ranked": ranked, "top1": top1, "top3": top3,
                            "advised": advised_n, "followed": followed},
                "record": {"w": c["wins"], "l": c["losses"]} if c else None,
                "deck": [f"{n} {nm}" for nm, n in sorted(played.items())] if played else None,
                "ai_build": build["name"] if build else None,
                "review": self.report(f"draftreview:{key}")}

    def _side_job(self, key, label, prompt) -> Job:
        j = Job(("side", key, time.time()), "report", label, prompt)
        j.report = key
        return j

    # ── account, history and economy views ──────────────────────────────────
    def account(self) -> dict:
        def build():
            inv = self.econ.inventory() or {}
            per = self.econ.periodic() or {}
            q = self.econ.quests()
            return {"gold": inv.get("gold"), "gems": inv.get("gems"), "wc": [inv.get("wc_c"), inv.get("wc_u"),
                    inv.get("wc_r"), inv.get("wc_m")], "vault": inv.get("vault"),
                    "daily_left": (per.get("daily") or {}).get("left"), "daily_gold": (per.get("daily") or {}).get("gold_left"),
                    "weekly_left": (per.get("weekly") or {}).get("left"), "quests": len(q["quests"]),
                    "quest_gold": q["gold_left"], "tokens": {k: v for k, v in (inv.get("tokens") or {}).items()
                                                              if k in ("DraftToken", "SealedToken") and v}}
        return self.stats.cached("account", build)

    def economy_context(self) -> dict:
        e = self.economy()
        inv = e["inventory"] or {}
        per = e["periodic"] or {}
        sm = self.stats.summary()
        lim = next((x for x in sm["by_format"] if x["key"] == "Limited"), None)
        return {
            "inventory": {k: inv.get(k) for k in ("gold", "gems", "wc_c", "wc_u", "wc_r", "wc_m", "vault", "wc_track",
                                                  "tokens", "boosters")},
            "free": {"daily_wins_left": (per.get("daily") or {}).get("left"),
                     "daily_gold_left": (per.get("daily") or {}).get("gold_left"),
                     "weekly_wins_left": (per.get("weekly") or {}).get("left"),
                     "daily_reset_in": per.get("daily_reset_in"), "weekly_reset_in": per.get("weekly_reset_in")},
            "quests": [f"{q['text'] or q['title']} {q['progress']}/{q['goal']} for {q['gold']} gold" for q in
                       e["quests"]["quests"]] + (["can reroll one quest today"] if e["quests"].get("can_swap") else []),
            "record": {"overall": sm["total"], "limited": lim, "trend_7d": e["trend"]["gold_earned"]},
            "events": [{k: x[k] for k in ("event", "entry_gold", "entry_gems", "ev_gems", "ev_packs", "gem_return_pct")}
                       for x in e["plan"]["events"]],
            "history": [f"{c['title']} {c['wins']}-{c['losses']} paid {c['entry_fee']} {c['entry_currency']} won "
                        f"{c['prize_gems'] or 0} gems" for c in e["courses"][:10]],
            "season": e["season"], "goals": e.get("goals"), "mastery": e.get("mastery"),
        }

    def economy(self) -> dict:
        def build():
            inv = self.econ.inventory()
            sm = self.stats.summary()
            lim = next((x for x in sm["by_format"] if x["key"] == "Limited"), None)
            self.coll.refresh()
            return {"inventory": inv, "trend": self.econ.trend(7), "periodic": self.econ.periodic(),
                    "quests": self.econ.quests(), "courses": self.econ.courses()[:40], "roi": self.econ.roi(),
                    "season": self.econ.season(), "rank": self.econ.rank(),
                    "plan": self.econ.plan(lim["wr"] if lim else None, lim["n"] if lim else 0, inv),
                    "token_plan": self.token_plan(inv, lim),
                    "mastery": self.mastery(inv),
                    "goals": self.deck_goals()}
        return self.stats.cached("economy", build)

    def token_plan(self, inv: dict | None, lim: dict | None) -> list[dict]:
        """Economy → which event each entry token is best spent on (newest set, your win rate, rank)."""
        from .ratings import quality
        latest = self.downloads._latest_sets()
        s = latest[-1] if latest else None
        rated = None
        if s:
            r = self.ratings.get(s)
            if r:
                q = quality(r)
                rated = (q[0], len(r.get("cards") or {}), q[1])
        tier = (self.econ.rank() or {}).get("l_class")
        return economy.token_plan(inv, lim["wr"] if lim else None, lim["n"] if lim else 0, s, rated, tier)

    def mastery(self, inv: dict | None = None) -> dict | None:
        """Set mastery: level/XP/season end from Arena's memory, premium from the log, orbs from inventory."""
        mem = self.store.get("mastery") or {}
        lg = self.store.get("mastery_log") or {}
        if not mem and not lg:
            return None
        inv = inv if inv is not None else (self.econ.inventory() or {})
        track = mem.get("track") or ""
        tokens = inv.get("tokens") or {}
        orbs = sum(v for k, v in tokens.items() if k.endswith("_Orb") and (not track or k.startswith(track)))
        level = mem.get("level") or lg.get("level")
        out = {"track": track, "set": track.replace("BattlePass_", ""), "level": level, "xp": mem.get("xp"),
               "xp_needed": mem.get("xp_needed"), "max_level": mem.get("max_level"), "expires": mem.get("expires"),
               "premium": lg.get("premium"), "orbs": orbs, "as_of": mem.get("ts") or self.store.get_ts("mastery_log"),
               "source": "Arena memory" if mem else "log (no XP)"}
        if out["expires"]:
            from .economy import until
            out["ends_in"] = until(out["expires"])
        return out

    def deck_goals(self) -> list[dict]:
        """Wildcards needed to finish your recently played decks (when the collection is known)."""
        if not self.coll.available:
            return []
        out = []
        for d in self.decks.listing()[:15]:
            r = self.store.one("select main, side from decks where deck_id=?", (d["id"],))
            miss = self.coll.missing(json.loads(r[0] or "[]")) if r else None
            if miss and miss["cards"]:
                out.append({"deck": d["name"], "wildcards": miss["wildcards"],
                            "cards": [f"{c['need']}x {c['name']}" for c in miss["cards"]][:10]})
        return out

    def pack_advice(self, sets: list[str]) -> dict | None:
        """Which set's packs are most likely to give you a rare/mythic your decks (and the Standard meta decks
        you own 60%+ of) are missing."""
        if not self.coll.available:
            return None
        lists = [json.loads(r[0] or "[]") for r in self.store.q("select main from decks where deleted=0 order by last_played desc limit 15")]
        for b in self.lib.list_builds():
            d = self.lib.get_build(b["id"]) or {}
            lists.append([int(g) for g, n in d.get("main") or [] for _ in range(int(n))])
        near = []
        data = self.store.get("meta:Standard")
        if data:
            for d in self.meta._index("Standard", data)["decks"]:
                gids = [c["id"] for c in d["main"].values() for _ in range(c["n"])]
                nonbasic = sum(c["n"] for c in d["main"].values() if norm(c["name"]) not in BASIC_NAMES)
                short = sum(c["need"] for c in self.coll.missing(gids)["cards"])
                if nonbasic and short / nonbasic <= 0.4:
                    lists.append(gids)
                    near.append(d["a"]["name"])
        wanted: dict[str, int] = {}
        for gids in lists:
            for c in self.coll.missing(gids)["cards"]:
                if c["rarity"] in "RM":
                    k = norm(c["name"])
                    wanted[k] = max(wanted.get(k, 0), c["need"])
        return {"sets": self.coll.pack_value(sets, wanted)[:8], "meta_decks": near, "wanted": len(wanted)}

    def craft_plan(self, fmt: str = "Standard") -> dict | None:
        """What to spend wildcards on: the meta deck you're fewest rare/mythic wildcards from (with what you own
        now), and the mythics the top decks share, for mythic wildcards that would otherwise sit idle."""
        data = self.store.get(f"meta:{fmt}")
        if not self.coll.available or not data:
            return None
        inv = self.econ.inventory() or {}
        have = {"common": inv.get("wc_c") or 0, "uncommon": inv.get("wc_u") or 0, "rare": inv.get("wc_r") or 0,
                "mythic": inv.get("wc_m") or 0}
        fm = self.lib.fmt(META_FORMATS[fmt][1])
        rows = []
        for a in (data.get("decks") or [])[:30]:
            if not a.get("list"):
                continue
            pr = self.meta.price(a["list"], have, fm)
            if pr.get("illegal"):
                continue
            sh = pr.get("short_main") or {}
            rows.append({"name": a["name"], "id": a["id"], "colors": a.get("colors"), "meta": a.get("meta"),
                         "need": pr.get("wc_main") or {}, "short": sh, "owned_pct": pr.get("owned_pct"),
                         "gap": (sh.get("rare") or 0) + (sh.get("mythic") or 0) + 0.25 * (sh.get("uncommon") or 0),
                         "missing": [m for m in pr.get("missing") or [] if m["rarity"] in "RM"]})
        if not rows:
            return None
        rows.sort(key=lambda r: (r["gap"], -(r["meta"] or 0)))
        now = [r for r in rows if r["gap"] == 0]
        # Mythics the top-10 decks are missing, weighted by meta share.
        top = sorted(rows, key=lambda r: -(r["meta"] or 0))[:10]
        myth: dict[str, dict] = {}
        for r in top:
            for m in r["missing"]:
                if m["rarity"] == "M":
                    x = myth.setdefault(m["name"], {"name": m["name"], "need": 0, "decks": [], "share": 0.0})
                    x["need"] = max(x["need"], m["need"])
                    x["decks"].append(r["name"])
                    x["share"] += r["meta"] or 0
        mythics = sorted(myth.values(), key=lambda x: -x["share"])[:5]
        best = rows[0]
        return {"format": fmt, "wildcards": have, "now": [{k: r[k] for k in ("name", "id", "meta", "need")} for r in now[:3]],
                "closest": [{**{k: r[k] for k in ("name", "id", "colors", "meta", "need", "short", "owned_pct")},
                             "mythics_missing": [m for m in r["missing"] if m["rarity"] == "M"]} for r in rows[:4]],
                "best": best["name"], "mythics": mythics,
                "rare_bound": have["rare"] < 3 and have["mythic"] >= 5}

    def collection_view(self) -> dict:
        def build():
            self.coll.refresh()
            fm = (self.store.get("formats") or {}).get("Standard") or {}
            sets = [x for x in fm.get("sets") or [] if self.db.set_cards(x)]
            inv = self.econ.inventory() or {}
            return {"available": self.coll.available, "source": self.coll.source, "meta": self.coll.meta,
                    "note": self.coll_note,
                    "wildcards": {"common": inv.get("wc_c"), "uncommon": inv.get("wc_u"), "rare": inv.get("wc_r"),
                                  "mythic": inv.get("wc_m")},
                    "sets": self.coll.set_completion(list(reversed(sets))) if self.coll.available else [],
                    "goals": self.deck_goals(), "packs": self.pack_advice(sets), "craft": self.craft_plan()}
        return self.stats.cached("collection", build)

    def _timeline_view(self, events) -> list[dict]:
        """[[turn, who, kind, grpId], ...] → [{turn, events: [{who, kind, name, grp}]}], skipping milled lands."""
        turns: dict[int, list] = {}
        for t, who, kind, grp in events or []:
            c = self.db.card(grp)
            if "Land" in c["type"] and kind in ("milled", "discarded"):
                continue
            turns.setdefault(int(t), []).append({"who": who, "kind": kind, "name": c["name"], "grp": grp})
        return [{"turn": t, "events": ev} for t, ev in sorted(turns.items())]

    def live_log(self, s: dict) -> dict | None:
        """The game in progress, from the recorder: timeline so far and life by turn (Live → Game log)."""
        m = self.recorder.m
        if m is None or m.id != s.get("match_id") or not m.cur or m.cur not in m.games:
            return None
        g, me = m.games[m.cur], self.recorder.my_seat
        who = lambda seat: "me" if seat == me else "opp"
        return {"timeline": self._timeline_view([[t, who(seat), k, gid] for t, seat, k, gid in list(g.log)]),
                "life": {who(seat): [list(p) for p in pts] for seat, pts in list(g.life.items())}, "turns": g.turns}

    def match_detail(self, mid: str) -> dict | None:
        """One match for the History drill-down: each game's timeline (turn by turn, both sides) and life totals,
        the cards each side showed, and the opponent's likely archetype."""
        m = next((r for r in self.stats.match_rows() if r["id"] == mid), None)
        if m is None:
            return None
        logs = {r["game_no"]: json.loads(r["log"] or "{}")
                for r in self.store.q("select game_no, log from gamelogs where match_id=?", (mid,))}
        card = lambda g: self.db.card(g)
        games = []
        for g in m["games"]:
            lg = logs.get(g["no"]) or {}
            games.append({**g, "timeline": self._timeline_view(lg.get("events")),
                          "life": lg.get("life") or {}, "has_log": bool(lg)})
        row = self.store.one("select deck_cards from matches where match_id=?", (mid,))
        mine = sorted({card(x)["name"] for x in json.loads(row[0] or "[]")} if row else set())
        arch = None
        try:
            arch = self.meta.identify(m["opp_cards"], m["event"]) if not m["limited"] else None
        except Exception:
            log.exception("archetype for match %s failed", mid)
        try:
            om = self.opponent_memory(m["opp"], mid)
        except Exception:
            om = None
        return {**m, "games": games, "my_cards": mine, "archetype": arch, "opp_memory": om}

    BOT_NAMES = {"Sparky"}

    def opponent_memory(self, name: str | None, current: str | None = None) -> dict | None:
        """Your past matches against this player (by Arena name): record, the decks they ran and the cards they
        showed. None for a first meeting or Arena's practice bot."""
        if not name or name in self.BOT_NAMES:
            return None
        key = (self.store.version, name, current)
        if self._om_cache[0] == key:
            return self._om_cache[1]
        past = [m for m in self.stats.match_rows() if m["opp"] == name and m["id"] != current]
        out = None
        if past:
            self.matchups()  # fills the archetype cache
            arch = {m["id"]: a for m, a, _ in self._mu_cache[1] or []}
            seen: Counter = Counter()
            for m in past:
                seen.update(m["opp_cards"])
            out = {"name": name, "n": len(past), "w": sum(1 for m in past if m["won"] is True),
                   "l": sum(1 for m in past if m["won"] is False), "last": past[0]["start"],
                   "cards": [c for c, _ in seen.most_common(30)],
                   "matches": [{"id": m["id"], "start": m["start"], "event": m["event_title"] or m["event"],
                                "won": m["won"], "games": f"{m['games_won'] or 0}-{m['games_lost'] or 0}",
                                "deck": m["deck"], "archetype": arch.get(m["id"]), "colors": m["opp_colors"],
                                "cards": m["opp_cards"][:12]} for m in past[:6]]}
        self._om_cache = (key, out)
        return out

    _om_cache: tuple = (None, None)

    def matches_csv(self) -> str:
        """Every recorded match, one row per game, for spreadsheets (History → Export)."""
        import csv
        import io
        self.matchups()  # fills the archetype cache for the current data
        names = {m["id"]: a for m, a, _ in self._mu_cache[1] or []}
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["match_id", "start_utc", "event", "format", "deck", "my_colors", "opponent_deck", "opponent_colors",
                    "match_result", "games_won", "games_lost", "reason", "game", "on_play", "mulligans", "turns",
                    "game_result", "opponent_cards"])
        for m in self.stats.match_rows():
            res = lambda x: "" if x is None else "won" if x else "lost"
            for g in m["games"] or [{}]:
                w.writerow([m["id"], m["start"], m["event_title"], "Limited" if m["limited"] else (m["format"] or ""),
                            m["deck"] or "", m["my_colors"], names.get(m["id"]) or "", m["opp_colors"], res(m["won"]),
                            m["games_won"], m["games_lost"], m["reason"] or "", g.get("no", ""),
                            "" if g.get("on_play") is None else ("play" if g["on_play"] else "draw"),
                            g.get("mulligans", ""), g.get("turns", ""), res(g.get("won")), "; ".join(m["opp_cards"])])
        return out.getvalue()

    _mu_cache: tuple = (None, None)

    def matchups(self, deck_id: str | None = None) -> dict:
        """Your record against each meta archetype, naming opponents from the cards they showed (Constructed only)."""
        ver = self.store.version
        if self._mu_cache[0] != ver:
            named = []
            for m in self.stats.match_rows():
                if m["limited"] or m["won"] is None:
                    continue
                try:
                    a = self.meta.identify(m["opp_cards"], m["event"]) if len(m["opp_cards"]) >= 2 else None
                except Exception:
                    a = None
                named.append((m, a["name"] if a else None, a.get("colors") if a else None))
            self._mu_cache = (ver, named)
        named = self._mu_cache[1]
        if deck_id:
            row = self.store.one("select name from decks where deck_id=?", (deck_id,))
            dname = self.stats.loc.deck_name(row[0]) if row and row[0] else None
            named = [x for x in named if x[0]["deck_id"] == deck_id or (dname and x[0]["deck"] == dname)]
        groups: dict = {}
        for m, name, cols in named:
            if name:
                g = groups.setdefault(name, {"key": name, "w": 0, "l": 0, "colors": cols or "", "last": ""})
                g["w" if m["won"] else "l"] += 1
                g["last"] = max(g["last"], m["start"] or "")
        rows = []
        for g in groups.values():
            n = g["w"] + g["l"]
            rows.append({**g, "n": n, "wr": round(100 * g["w"] / n, 1)})
        rows.sort(key=lambda r: (-r["n"], r["key"]))
        return {"rows": rows, "named": sum(1 for x in named if x[1]), "total": len(named)}

    def history_view(self) -> dict:
        return {"summary": self.stats.summary(), "insights": self.stats.insights(), "drafts": self.stats.drafts(),
                "draft_replays": self.drafts_list(), "ranks": self.stats.rank_history(), "matches": self.stats.match_rows()[:300], "note": self.backfill_note,
                "advice_tracking": self.adherence_view(), "concessions": self.concessions_view(),
                "learning": self.learning.view(), "matchups": self.matchups()}

    def publish_data(self) -> None:
        """Tell the panel's history/deck/economy tabs to refetch when the database changed."""
        if self.store.version != self._data_ver and self.recorder.changed:
            self._data_ver = self.store.version
            areas = sorted(self.recorder.changed)
            self.recorder.changed.clear()
            self.hub.publish("data", {"areas": areas})

    def warm_images(self) -> None:
        """Fetch pictures for the cards in your decks once, slowly, so the panel shows them instantly."""
        self.stop.wait(20)
        ids = set()
        for r in self.store.q("select main, side, command from decks where deleted=0 order by last_played desc"):
            for col in r:
                ids.update(json.loads(col or "[]"))
        todo = [g for g in ids if not (self.images.dir / f"{g}_0.jpg").is_file()]
        for g in todo[:1500]:
            if self.stop.is_set():
                return
            try:
                self.images.path(int(g))
            except Exception:
                pass
        if todo:
            self.images.save()
            log.info("card images ready for %d deck cards", len(todo))

    def read_collection_now(self, pid=None) -> str:
        """Read the collection and set mastery from Arena's memory once (read-only)."""
        from . import memreader
        if not self.cfg.get("read_memory", True):
            raise RuntimeError("reading Arena's memory is turned off (read_memory: false)")
        pid = pid or memreader.find_mtga_pid()
        if not pid:
            raise RuntimeError("Arena isn't running")
        c = memreader.read_collection(pid)
        cards = {str(k): v for k, v in c["cards"].items()}
        before = (self.store.get("collection") or {}).get("cards")
        if before:  # new cards since the last read (packs, crafts, drafts): fetch their pictures
            fresh = {self.db.card(int(g))["name"] for g, n in cards.items() if n and not before.get(g)}
            if fresh:
                self.downloads.new_cards(sorted(fresh))
        if cards != before:
            self.store.put("collection", {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()), "cards": cards})
            self.recorder.changed.add("collection")
        self.coll.mem_checked = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
        self.coll.loaded_at = 0
        for k in ("collection", "economy", "card_usage"):
            self.stats._cache.pop(k, None)
        try:
            ms = memreader.read_mastery(pid)
            ms.pop("pid", None)
            if {k: v for k, v in (self.store.get("mastery") or {}).items() if k != "ts"} != ms:
                self.store.put("mastery", {**ms, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
                self.recorder.changed.add("economy")
        except Exception as e:
            log.info("couldn't read mastery from Arena: %s", e)
        self.coll_note = f"collection read from Arena: {len(cards)} cards"
        log.info(self.coll_note)
        return self.coll_note

    def collection_poller(self) -> None:
        """Every few minutes while Arena runs, read the collection from its memory (read-only)."""
        from . import memreader
        last_pid = None
        while not self.stop.is_set():
            wait = 300
            if self.cfg.get("read_memory", True):
                pid = memreader.find_mtga_pid()
                if pid:
                    if pid != last_pid:
                        last_pid = pid
                        self.stop.wait(60)  # give Arena time to log in and load the collection
                    try:
                        self.read_collection_now(pid)
                    except Exception as e:
                        self.coll_note = f"couldn't read the collection from Arena: {e}"
                        log.info(self.coll_note)
                        wait = 120
                else:
                    last_pid = None
            self.stop.wait(wait)

    def backfill_drafts(self, path: Path) -> None:
        """Save the drafts in an old log for replay (once per file version)."""
        try:
            st = path.stat()
        except FileNotFoundError:
            return
        key, sig = f"draft_import:{path.name}", [st.st_ino, st.st_size, int(st.st_mtime)]
        if self.store.get(key) == sig:
            return
        dt, saver = DraftTracker(), DraftSaver(self.store)
        for head, obj in iter_file(path):
            try:
                dt.feed(head, unwrap(obj))
                saver.note(dt.draft, head_ts(head))
            except Exception:
                log.exception("draft backfill: bad entry %s", head[:80])
        self.store.put(key, sig)

    def backfill_pick_advice(self) -> None:
        """Older drafts: recover per-pick AI advice from the advice log (local times) by the draft's time window."""
        import calendar
        import re as _re
        rows = [r for r in self.store.q("select draft_key, start, picks from drafts")
                if r["start"] and not self.store.get(f"pickadv:{r['draft_key']}")]
        if not rows or not self.advice_log.exists():
            return
        found = {r["draft_key"]: {} for r in rows}
        spans = []
        for r in rows:
            t0 = calendar.timegm(time.strptime(r["start"], "%Y-%m-%dT%H:%M:%SZ"))
            spans.append((t0 - 120, t0 + 3 * 3600, r["draft_key"], {(p["pack"], p["pick"]) for p in json.loads(r["picks"])}))
        with open(self.advice_log) as fh:
            for line in fh:
                if '"Pick P' not in line:
                    continue
                try:
                    e = json.loads(line)
                    ts = time.mktime(time.strptime(e["t"], "%Y-%m-%d %H:%M:%S"))
                except (ValueError, KeyError):
                    continue
                m = _re.match(r"Pick P(\d)p(\d+)$", e.get("label", ""))
                if not m or e.get("status") != "done":
                    continue
                key = (int(m.group(1)), int(m.group(2)))
                ans = e.get("answer")
                do = (ans if isinstance(ans, dict) else prompts.parse_answer(ans or "")).get("do")
                for lo, hi, dk, steps in spans:
                    if lo <= ts <= hi and key in steps and do:
                        found[dk][f"{key[0]}-{key[1]}"] = do
        for dk, adv in found.items():
            if adv:
                self.store.put(f"pickadv:{dk}", adv)

    def backfill(self) -> None:
        t0 = time.time()
        rec = Recorder(self.store)
        n = 0
        try:
            if self.cfg.get("scry_import"):
                n += import_scry(rec)
            if self.log_path:
                prev = self.log_path.with_name("Player-prev.log")
                # Game timelines (match detail) are newer than earlier imports: read the old log once more for them.
                again = self.store.get("gamelogs_backfill") != 1
                n += import_log(rec, prev, force=again)
                if again:
                    self.store.put("gamelogs_backfill", 1)
                self.backfill_drafts(prev)
            self.backfill_pick_advice()
        except Exception:
            log.exception("history backfill failed")
        self.backfill_note = f"history: {n} archived entries read in {time.time() - t0:.1f}s" if n else None
        log.info("history backfill: %d entries in %.1fs", n, time.time() - t0)
        self.recorder.changed.update({"matches", "decks", "economy"})
        self.store.version += 1
        self.publish_data()

    # ── panel ───────────────────────────────────────────────────────────────
    def status(self) -> dict:
        return {"log": str(self.log_path) if self.log_path else None, "live": self.live, "provider": self.cfg["provider"],
                "provider_label": self.provider.label(), "auto": self.cfg.get("auto"), "triggers": self.cfg["triggers"],
                "follow_plan": self.cfg.get("follow_plan", True), "notify": bool(self.cfg.get("notify")),
                "overlay_mode": (self.cfg.get("overlay") or {}).get("mode") or "overlay",
                "view": self.view, "version": self.version()}

    def version(self) -> str:
        """Changes when MTGAI restarts or the panel file changes, so open pages know to reload."""
        try:
            mt = int((Path(__file__).parent / "web" / "panel.html").stat().st_mtime)
        except OSError:
            mt = 0
        return f"{int(self.started)}-{mt}"

    def publish_status(self, note: str | None = None) -> None:
        st = self.status()
        if note:
            st["note"] = note
        self.hub.publish("status", st)

    def publish_state(self) -> None:
        self.hub.publish("state", self.state)

    def _today_form(self) -> dict | None:
        """Matches since local midnight: record and time spent in them."""
        from datetime import datetime
        day = datetime.now().date()
        w = l = 0
        secs = 0.0
        for m in self.stats.match_rows():
            try:
                st = datetime.fromisoformat((m["start"] or "").replace("Z", "+00:00")).astimezone()
            except ValueError:
                continue
            if st.date() != day:
                continue
            if m["won"] is not None:
                w, l = w + bool(m["won"]), l + (not m["won"])
            try:
                en = datetime.fromisoformat((m["end"] or "").replace("Z", "+00:00")).astimezone()
                secs += max(0.0, min(3 * 3600, (en - st).total_seconds()))
            except ValueError:
                pass
        return {"w": w, "l": l, "minutes": round(secs / 60)} if w + l else None

    def home(self) -> dict:
        """The Live tab between games: season, rewards left, tokens, form, playbook and data freshness."""
        def build():
            e = self.economy()
            sm = self.stats.summary()
            meta = []
            for f in self.downloads.auto_formats() or ["Standard"]:
                d = self.store.get(f"meta:{f}") or {}
                meta.append({"format": f, "fetched": d.get("fetched"), "decks": len(d.get("decks") or []),
                             "top": [x.get("name") for x in (d.get("decks") or [])[:3]]})
            sets = self.downloads._latest_sets()
            rated = []
            for s in sets[-2:][::-1]:
                r = self.ratings.get(s)
                if r:
                    from .ratings import quality
                    q = quality(r)
                    rated.append({"set": s, "rated": q[0], "cards": len(r.get("cards") or {}), "games": q[1]})
            at = self.adherence_view()
            cv = self.concessions_view()
            try:
                goals = self.econ.season_goals()
            except Exception:
                log.exception("season goals failed")
                goals = []
            return {"season": e.get("season"), "rank": e.get("rank"), "mastery": e.get("mastery"), "season_goals": goals,
                    "periodic": e.get("periodic"), "quests": e.get("quests"), "token_plan": e.get("token_plan"),
                    "form": {"last10": sm.get("last10"), "total": sm.get("total"), "streak": sm.get("streak"),
                             "today": self._today_form()},
                    "best_deck": next((i for i in self.stats.insights() if i["title"] == "Best deck lately"), None),
                    "advice": {"followed": at.get("followed"), "checked": at.get("checked")},
                    "concessions": {"n": cv.get("n"), "open": (cv.get("by") or {}).get("open")},
                    "playbook": self.learning.view(), "meta": meta, "ratings": rated,
                    "notice": self.store.get("notice")}
        return self.stats.cached("home", build)

    def full(self) -> dict:
        with self.lock:
            return {"status": self.status(), "state": self.state, "advice": self.advice, "history": list(self.history),
                    "reports": self.reports}

    def set_trigger(self, name: str, on: bool) -> None:
        with self.lock:
            if name in self.cfg["triggers"]:
                self.cfg["triggers"][name] = bool(on)
                save_config(self.cfg, self.config_path)
        self.publish_status()

    def set_provider(self, name: str) -> None:
        with self.lock:
            self.cfg["provider"] = name
            self.provider = llm.make(self.cfg)
            save_config(self.cfg, self.config_path)
        self.publish_status()

    def set_auto(self, on: bool) -> None:
        with self.lock:
            self.cfg["auto"] = bool(on)
            save_config(self.cfg, self.config_path)
        self.publish_status()

    def run(self) -> None:
        threading.Thread(target=self.backfill, daemon=True, name="backfill").start()
        threading.Thread(target=self._resume_17lands, daemon=True, name="17lands").start()
        threading.Thread(target=self.lib.index, daemon=True, name="card-index").start()
        threading.Thread(target=self.warm_images, daemon=True, name="images").start()
        threading.Thread(target=self.watch, daemon=True, name="watch").start()
        threading.Thread(target=self.worker, daemon=True, name="worker").start()
        threading.Thread(target=self.side_worker, daemon=True, name="side").start()
        threading.Thread(target=self.collection_poller, daemon=True, name="collection").start()
        threading.Thread(target=self.downloads.worker, daemon=True, name="downloads").start()
        threading.Thread(target=self.downloads.scheduler, daemon=True, name="auto-update").start()
