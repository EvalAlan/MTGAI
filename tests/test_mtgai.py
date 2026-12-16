"""Tests: python3 -m unittest discover -s tests -v

Game replays use logs exported from Scry 2 (tools/scry_export.py) into tests/fixtures/; they hold
player names, so they're git-ignored and those tests skip when the files are missing. Tests that need
MTGA's card database skip when it isn't installed."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("XDG_STATE_HOME", tempfile.mkdtemp(prefix="mtgai-test-state-"))
os.environ["XDG_DATA_HOME"] = tempfile.mkdtemp(prefix="mtgai-test-data-")

from mtgai import analysis, economy, prompts  # noqa: E402
from mtgai.recorder import Recorder, api_name, head_ts, ticks_ts  # noqa: E402
from mtgai.store import Store  # noqa: E402
from mtgai.drafts import DraftTracker, set_from_event  # noqa: E402
from mtgai.logtail import EntryParser, Tailer, iter_file, unwrap  # noqa: E402
from mtgai.paths import find_card_db  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
HAVE_DB = find_card_db() is not None


def bot_status(event, pk, pi, pack, picked=()):
    payload = {"Result": "Success", "EventName": event, "DraftStatus": "PickNext", "PackNumber": pk, "PickNumber": pi,
               "NumCardsToPick": 1, "DraftPack": [str(x) for x in pack], "PickedCards": [str(x) for x in picked]}
    return f"[UnityCrossThreadLogger]<== BotDraft_DraftStatus(abc)\n" + json.dumps(
        {"CurrentModule": "BotDraft", "Payload": json.dumps(payload)}) + "\n"


def bot_pick(event, pk, pi, card):
    req = {"EventName": event, "PickInfo": {"EventName": event, "CardIds": [str(card)], "PackNumber": pk, "PickNumber": pi}}
    return "[UnityCrossThreadLogger]==> BotDraft_DraftPick " + json.dumps({"id": "x", "request": json.dumps(req)}) + "\n"


class _FakeTypesDB:
    """Just enough card database for Snapshotter.obj."""
    def card(self, gid):
        return {"name": "Nog, Ambitious Cadet", "cost": "{B}{G}", "type": "Legendary Creature — Ferengi Rogue",
                "text": "Menace / {1}: If Nog is a Rogue, he becomes a Ferengi Scout.", "keywords": ["Menace"]}

    def q(self, sql, args=()):
        if "Abilities" in sql:
            return [({10: 1, 11: 2}[args[0]],)]
        return [("Legendary",), ("Creature",), ("Ferengi",), ("Scout",), ("Rogue",), ("El-Aurian",)]

    def loc(self, i):
        return {1: "{1}: If CARDNAME is a Rogue, he becomes a Ferengi Scout.", 2: "Whenever this creature attacks, scry 1."}[i]


class LogTail(unittest.TestCase):
    def test_multiline_and_inline_json(self):
        p = EntryParser()
        out = []
        for line in ["[UnityCrossThreadLogger]Match to X: GreToClientEvent\n", '{ "a": 1,\n', '"b": [2] }\n',
                     '[UnityCrossThreadLogger]==> Foo {"c": 3}\n', "[UnityCrossThreadLogger]no json here\n"]:
            out += p.feed_line(line)
        out += p.poll()
        self.assertEqual([o for _, o in out], [{"a": 1, "b": [2]}, {"c": 3}])

    def test_entry_emitted_without_waiting_for_next_line(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "Player.log"
            f.write_text("")
            t = Tailer(f)
            self.assertEqual(t.read(), [])
            with open(f, "a") as fh:
                fh.write('[UnityCrossThreadLogger]x\n{"k": ')
            self.assertEqual(t.read(), [])
            with open(f, "a") as fh:
                fh.write("1}")  # no trailing newline yet
            self.assertEqual([o for _, o in t.read()], [{"k": 1}])

    def test_restart_detected(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "Player.log"
            f.write_text('[UnityCrossThreadLogger]a {"n": 1}\n' * 3)
            resets = []
            t = Tailer(f, on_reset=lambda: resets.append(1))
            self.assertEqual(len(t.read()), 3)
            f.rename(Path(td) / "Player-prev.log")
            f.write_text('[UnityCrossThreadLogger]a {"n": 2}\n')
            self.assertEqual([o for _, o in t.read()], [{"n": 2}])
            self.assertEqual(resets, [1])

    def test_unwrap(self):
        self.assertEqual(unwrap({"Payload": json.dumps({"x": 1})}), {"x": 1})


class Drafting(unittest.TestCase):
    EV = "QuickDraft_FRA_20261027"

    def test_set_from_event(self):
        self.assertEqual(set_from_event(self.EV), "FRA")
        self.assertEqual(set_from_event("PremierDraft_MID_20250101"), "MID")

    def test_quick_draft_flow(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "Player.log"
            f.write_text(bot_status(self.EV, 0, 0, range(100, 114)) + bot_pick(self.EV, 0, 0, 105)
                         + bot_status(self.EV, 0, 1, range(200, 213), [105]))
            dt = DraftTracker()
            for h, o in iter_file(f):
                dt.feed(h, unwrap(o))
            d = dt.draft
            self.assertEqual(d.set, "FRA")
            self.assertEqual(d.picked, {(1, 1): [105]})
            self.assertEqual(d.live_pack()[:2], (1, 2))
            self.assertEqual(len(d.live_pack()[2]), 13)
            from mtgai.drafts import DraftSaver
            st = Store(Path(td) / "t.db")
            sv = DraftSaver(st)
            sv.note(d, "2026-11-27T00:00:00Z")
            sv.note(d, "2026-11-28T00:00:00Z")  # same draft, nothing new: no rewrite
            rows = st.q("select draft_key, start, picks from drafts")
            self.assertEqual(len(rows), 1)
            self.assertTrue(rows[0]["draft_key"].startswith(self.EV + "#"))
            self.assertEqual(rows[0]["start"], "2026-11-27T00:00:00Z")
            picks = json.loads(rows[0]["picks"])
            self.assertEqual([(x["pack"], x["pick"], x["took"]) for x in picks], [(1, 1, [105]), (1, 2, [])])

    def test_human_draft_needs_screen(self):
        dt = DraftTracker()
        dt.feed("", {"PickGrpId": 7, "CardsInPack": [7, 8, 9], "PackNumber": 0, "PickNumber": 0,
                     "EventId": "PremierDraft_FRA_1", "DraftId": "d1"})
        d = dt.draft
        self.assertEqual(d.kind, "human")
        self.assertIsNone(d.live_pack())
        self.assertEqual(d.next_pick(), (1, 2))
        d.screen_pack = (1, 2, [10, 11])
        self.assertEqual(d.live_pack(), (1, 2, [10, 11], "screen"))


class Combat(unittest.TestCase):
    def c(self, p, t, *kw, **extra):
        return {"name": f"{p}/{t}", "power": p, "toughness": t, "keywords": list(kw), **extra}

    def test_fight(self):
        self.assertEqual(analysis.fight(self.c(3, 3), self.c(2, 2)), (False, True))
        self.assertEqual(analysis.fight(self.c(2, 2), self.c(2, 2)), (True, True))
        self.assertEqual(analysis.fight(self.c(2, 2, "First strike"), self.c(2, 2)), (False, True))
        self.assertEqual(analysis.fight(self.c(1, 5), self.c(1, 1, "Deathtouch")), (True, True))
        self.assertEqual(analysis.fight(self.c(5, 5, "Indestructible"), self.c(6, 6)), (False, False))

    def test_flying_needs_reach(self):
        self.assertFalse(analysis.can_block(self.c(2, 2), self.c(1, 1, "Flying")))
        self.assertTrue(analysis.can_block(self.c(2, 2, "Reach"), self.c(1, 1, "Flying")))
        self.assertFalse(analysis.can_block(self.c(2, 2, tapped=True), self.c(1, 1)))

    def test_parse_answer(self):
        a = prompts.parse_answer("**DO:** Attack with both\nWHY: they're tapped out\nWATCH: nothing\nNEXT: cast the 4-drop")
        self.assertEqual(a["do"], "Attack with both")
        self.assertEqual(a["next"], "cast the 4-drop")
        self.assertEqual(a["steps"], [])

    def test_steps(self):
        a = prompts.parse_answer("DO: 1. Play Forest 2. Cast Elves on nothing 3) Attack with Bear, keep Wall back\nWHY: x")
        self.assertEqual(a["steps"], ["Play Forest", "Cast Elves on nothing", "Attack with Bear, keep Wall back"])
        self.assertEqual(prompts.parse_answer("DO:\n1. Play Forest\n2. Pass\nWHY: x")["steps"], ["Play Forest", "Pass"])
        self.assertEqual(prompts.steps("Attack with 2 creatures"), [])
        self.assertEqual(prompts.steps("Keep"), [])

    def test_compact_history(self):
        h = ["T5 you: CastSpell Bear", "T5 you: Resolve Bear", "T5 life opp -4", "T5 life opp -1",
             "T6 opp: CastSpell Shock", "T6 opp: PlayLand Mountain"]
        self.assertEqual(prompts.compact_history(h),
                         ["T5 you: cast Bear", "T5 life opp -5", "T6 opp: cast Shock", "T6 opp: land Mountain"])

    def test_option_ability_shortened(self):
        long = "Unexplored Territory: {1}, {T}, Sacrifice CARDNAME: Search your library for a basic land card, put it onto the battlefield tapped"
        out = prompts._opt(long)
        self.assertTrue(out.startswith("Unexplored Territory: {1}, {T}, Sacrifice Unexplored Territory"))
        self.assertTrue(out.endswith("…") and len(out) < len(long))
        self.assertEqual(prompts._opt("Bat'leth: Equip {2}"), "Bat'leth: Equip {2}")

    def test_same_card_text_once(self):
        seen = set()
        o = {"name": "Bear", "type": "Creature — Bear", "power": 2, "toughness": 2, "text": "Vigilance (It doesn't tap.)"}
        self.assertTrue(prompts._perm(o, seen=seen).endswith(":: Vigilance"))  # reminder text dropped
        self.assertTrue(prompts._perm(o, seen=seen).endswith("(same text as above)"))

    def test_notes_by_kind(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            k = Path(d)
            (k / "player.md").write_text("I like green.")
            (k / "sets").mkdir()
            (k / "sets" / "ABC.md").write_text("# ABC\n## Rules\nrule-x\n## Draft\ndraft-y\n")
            (k / "decks").mkdir()
            (k / "decks" / "d.md").write_text("# Mono-Green Stompy\n- deck-z\n")
            self.assertIn("I like green.", prompts.knowledge(k))
            g = prompts.notes(k, "game", "event PremierDraft_ABC_2026 | your deck: Mono-Green Stompy")
            self.assertIn("rule-x", g)
            self.assertNotIn("draft-y", g)
            self.assertIn("deck-z", g)
            self.assertIn("draft-y", prompts.notes(k, "pick", "Draft pick: x (set ABC, human)"))
            self.assertEqual(prompts.notes(k, "game", "event Ladder | your deck: Other"), "")
            self.assertTrue(prompts.with_context("Q?", g).endswith("---\n\nQ?"))


@unittest.skipUnless(HAVE_DB, "MTGA card database not installed")
class ConcedeCheck(unittest.TestCase):
    @staticmethod
    def state(mine, theirs, life=5, their_life=20, active="me", phase="Main1", step=""):
        cr = lambda i, p, t, **k: {"id": i, "name": f"C{i}", "power": p, "toughness": t, "keywords": k.pop("kw", []), **k}
        side = lambda L, life: {"life": life, "hand": 1, "open_mana": 0, "permanents": [cr(*x[:3], **(x[3] if len(x) > 3 else {})) for x in L]}
        return {"me": side(mine, life), "opp": side(theirs, their_life), "active": active, "phase": phase, "step": step,
                "pending": {"type": "ActionsAvailableReq"}}

    def test_dead_on_board(self):
        s = self.state([(1, 1, 1)], [(10, 3, 3), (11, 3, 3), (12, 2, 2)])
        c = analysis.concede_check(s)
        self.assertIsNotNone(c)
        self.assertEqual(c["through"], 5)  # the 1/1 chumps a 3/3: 3 + 2 get through
        self.assertIn("Concede check", c["note"])

    def test_enough_blockers(self):
        self.assertIsNone(analysis.concede_check(self.state([(1, 1, 1), (2, 1, 1)], [(10, 3, 3), (11, 3, 3), (12, 2, 2)])))

    def test_fliers_get_past_ground_blockers(self):
        fly = {"kw": ["Flying"]}
        s = self.state([(1, 2, 2), (2, 2, 2)], [(10, 3, 3, fly), (11, 2, 2, fly)])
        self.assertEqual(analysis.concede_check(s)["through"], 5)

    def test_not_when_you_win_first(self):
        s = self.state([(1, 6, 6)], [(10, 3, 3), (11, 3, 3)], life=5, their_life=6)
        self.assertIsNone(analysis.concede_check(s))  # your 6/6 blocks one: only 3 gets through
        s = self.state([(1, 6, 6)], [(10, 3, 3, {"tapped": True}), (11, 3, 3, {"tapped": True})], life=5, their_life=6)
        self.assertIsNone(analysis.concede_check(s))

    def test_their_combat_over(self):
        s = self.state([], [(10, 9, 9)], active="opp", phase="Main2")
        self.assertIsNone(analysis.concede_check(s))

    def test_prompt_rule(self):
        self.assertIn("Concede check", prompts.SYSTEM)

    def test_concession_kinds(self):
        c = lambda *a, **k: analysis.concession(dict(self.state(*a, **k), over=True, turn=8))
        self.assertEqual(c([(1, 1, 1)], [(10, 3, 3), (11, 3, 3), (12, 2, 2)])["kind"], "dead")
        self.assertEqual(c([(1, 2, 2)], [(10, 2, 2)], life=15, their_life=15)["kind"], "open")
        far = c([(1, 1, 1)], [(10, 4, 4), (11, 4, 4)], life=7, their_life=20)  # 4 a turn gets through: 2 attacks
        self.assertEqual((far["kind"], far["their_clock"]), ("behind", 2))
        self.assertEqual(analysis.concession(dict(self.state([], [(10, 2, 2)], life=20), turn=2))["kind"], "early")
        screwed = dict(self.state([], [(10, 2, 2)], life=20), turn=10)
        screwed["me"]["lands_total"], screwed["opp"]["lands_total"] = 3, 8
        self.assertEqual(analysis.concession(screwed)["kind"], "mana")

    CAPTAIN = ("At the beginning of combat on your turn, target creature you control gets +1/+0 until end of turn. "
               "Then that creature gains menace until end of turn if creatures you control have total power 8 or greater.")
    UNA = ("Whenever you attack while creatures you control have total power 8 or greater, target attacking creature "
           "gets +2/+0 and gains first strike until end of turn.")

    def test_combat_boosts_from_text(self):
        side = {"permanents": [{"id": 1, "name": "Captain", "power": 2, "toughness": 3, "text": self.CAPTAIN},
                               {"id": 2, "name": "Una", "power": 4, "toughness": 5, "text": self.UNA},
                               {"id": 3, "name": "Kirk", "power": 3, "toughness": 3, "text": ""}]}
        b = analysis.combat_boosts(side)
        self.assertEqual([(x["source"], x["power"], x["gains"]) for x in b],
                         [("Captain", 1, ["menace"]), ("Una", 2, ["first strike"])])
        side["permanents"][2]["power"] = 1  # total power 7: the 'power 8 or greater' boosts are off
        self.assertEqual(analysis.combat_boosts(side), [])

    def test_menace_needs_two_blockers(self):
        att = [{"id": 1, "name": "A", "power": 7, "toughness": 5, "keywords": ["Menace"]}]
        one = [{"id": 9, "name": "B", "power": 2, "toughness": 4, "keywords": []}]
        self.assertEqual(analysis._through(att, one), 7)
        self.assertEqual(analysis._through(att, one + [dict(one[0], id=10)]), 0)

    def _an(self, s):
        for side in (s["me"], s["opp"]):
            side.setdefault("open_colors", "")
        s.setdefault("hand", [])
        from mtgai.cards import CardDB
        if not hasattr(ConcedeCheck, "_db"):
            ConcedeCheck._db = CardDB(find_card_db())
        return analysis.game_analysis(ConcedeCheck._db, s, None, False, None)

    def test_lethal_on_board_and_swing_back(self):
        s = self.state([(1, 3, 3), (2, 3, 3)], [(10, 1, 1)], life=20, their_life=3)
        notes = " ".join(self._an(s)["notes"])
        self.assertIn("LETHAL ON BOARD", notes)  # one chump: 3 still gets through
        s = self.state([(1, 3, 3), (2, 2, 2, {"sick": True})], [(10, 1, 1), (11, 5, 5, {"kw": ["Flying"]})],
                       life=5, their_life=20)
        an = self._an(s)
        self.assertEqual(an["alpha"]["back"], 5)  # the sick 2/2 stays home but can't block the flyer
        self.assertIn("WHICH WOULD KILL YOU", " ".join(an["notes"]))
        s["opp"]["permanents"][1]["keywords"] = []
        s["me"]["life"] = 20
        self.assertNotIn("WHICH WOULD KILL YOU", " ".join(self._an(s)["notes"]))

    def test_hard_spot(self):
        s = self.state([(1, 3, 3)], [(10, 1, 1)], life=20, their_life=20)
        s["analysis"] = self._an(s)
        self.assertFalse(analysis.hard_spot(s))
        s = self.state([(1, 3, 3)], [(10, 9, 9)], life=5, their_life=20)
        s["analysis"] = self._an(s)
        self.assertTrue(analysis.hard_spot(s))

    def test_boosts_make_concede_check_fire(self):
        # Game 1 of the TRK Premier run: Vash alone vs Captain, Kirk and Una at 7 life.
        s = self.state([(1, 2, 4)], [(10, 2, 3, {"text": self.CAPTAIN}), (11, 3, 3), (12, 4, 5, {"text": self.UNA})],
                       life=7, their_life=4, phase="Main2")
        c = analysis.concede_check(s)
        self.assertIsNotNone(c)
        self.assertGreaterEqual(c["through"], 7)

    def test_resolved_boosts_not_counted_twice(self):
        # Their turn, combat: the Captain's beginning-of-combat pump already shows in the 4/3 on the board.
        theirs = [(10, 5, 3, {"text": self.CAPTAIN, "attacking": True}), (11, 4, 3, {"attacking": True})]
        s = self.state([(1, 2, 4)], theirs, life=7, active="opp", phase="Combat", step="DeclareBlock")
        self.assertEqual(analysis.pending_boosts(s), [])
        s["phase"], s["step"] = "Main1", ""
        for o in s["opp"]["permanents"]:
            o.pop("attacking")
        self.assertTrue(analysis.pending_boosts(s))  # before combat it's still to come
        s["phase"], s["step"], s["stack"] = "Combat", "BeginCombat", [{"who": "opp", "name": "ability of C10"}]
        self.assertTrue(analysis.pending_boosts(s))  # on the stack: not in the numbers yet

    BATTLER = ("Trample / Ward {2} / This creature enters with five -1/-1 counters on it. / Whenever another creature you "
               "control enters while this creature has a -1/-1 counter on it, remove a -1/-1 counter from this creature.")
    LIEUTENANT = ("Whenever this creature or another Kithkin you control enters, target creature you control gets +1/+1 "
                  "and gains trample until end of turn.")

    def test_swing_back_counts_creatures_that_grow_when_others_enter(self):
        # Kithkin game, turn 9: 7 power on board looked safe at 11 life; two creatures from hand made it 13 trample.
        theirs = [(10, 2, 2, {"text": self.BATTLER, "counters": ["4 -1/-1"], "keywords": ["Trample"]}),
                  (11, 4, 4, {"text": self.BATTLER, "counters": ["2 -1/-1"], "keywords": ["Trample"]}),
                  (12, 1, 1), (13, 2, 2, {"text": self.LIEUTENANT})]
        s = self.state([], theirs, life=11)
        s["opp"]["hand"] = 2
        now, more, why = analysis.swing_back(s, s["opp"]["permanents"], [], [])
        self.assertEqual(now, 9)
        self.assertGreaterEqual(more, 11)
        self.assertIn("get bigger whenever a creature enters", why)
        s["opp"]["hand"] = 0
        self.assertEqual(analysis.swing_back(s, s["opp"]["permanents"], [], [])[1], 9)


class AdviceTracking(unittest.TestCase):
    def item(self, do, ptype, turn=5, **ctx):
        return {"do": do, "turn": turn, "label": "x", "ctx": {"ptype": ptype, **ctx}}

    def test_named_skips_negated(self):
        from mtgai import adherence
        self.assertCountEqual(adherence.named("Attack with Bear and Hawk, keep Wall back", ["Bear", "Hawk", "Wall"]), ["Bear", "Hawk"])
        self.assertEqual(adherence.named("Don't cast Shock; play Forest", ["Shock", "Forest"]), ["Forest"])
        self.assertEqual(adherence.named("Bookworm blocks Taster", ["Oblivious Bookworm", "Town Greeter"]), ["Oblivious Bookworm"])
        self.assertEqual(adherence.named("Cast Vash, keep Drednok back", ["Vash, Freelance Archaeologist", "Relentless Drednok"]),
                         ["Vash, Freelance Archaeologist"])
        self.assertEqual(adherence.named("Activate Armus on Cerritos, cast Astute Terraformer",
                                         ["Armus, Skin of Evil", "Astute Terraformer"], cast=True), ["Astute Terraformer"])

    def test_checks(self):
        from mtgai.adherence import check
        act = {"attacks": {"5": ["Bear"]}, "blocks": {"6": []}, "casts": {"5": ["Forest", "Shock"]}, "opening": 6,
               "conceded": False}
        cr = {"creatures": ["Bear", "Hawk", "Wall"]}
        self.assertEqual(check(self.item("Attack with Bear and Hawk", "DeclareAttackersReq", **cr), act)[0], "partly")
        self.assertEqual(check(self.item("Attack with Bear, keep Hawk and Wall back", "DeclareAttackersReq", **cr), act)[0], "followed")
        self.assertEqual(check(self.item("Attack with everything, keep Wall back", "DeclareAttackersReq",
                                         **cr, attackers=["Bear", "Hawk"]), act)[0], "partly")
        self.assertEqual(check(self.item("No attacks this turn", "DeclareAttackersReq", **cr), act)[0], "not")
        self.assertEqual(check(self.item("Cast Giant, then pass without attacking.", "DeclareAttackersReq", **cr), act)[0], "not")
        self.assertEqual(check(self.item("Cast Giant, then pass without attacking.", "DeclareAttackersReq", turn=6, **cr), act)[0], "followed")
        self.assertEqual(check(self.item("No blocks.", "DeclareBlockersReq", turn=6, **cr), act)[0], "followed")
        self.assertEqual(check(self.item("Play Forest, cast Shock on their 2-drop", "ActionsAvailableReq",
                                         hand=["Forest", "Shock", "Giant"]), act)[0], "followed")
        self.assertEqual(check(self.item("Cast Giant", "ActionsAvailableReq", hand=["Giant"]), act)[0], "not")
        self.assertEqual(check(self.item("Keep", "MulliganReq", mull=0), act), ("not", "mulliganed"))
        self.assertEqual(check(self.item("Mulligan", "MulliganReq", mull=0), act)[0], "followed")
        self.assertEqual(check(self.item("Concede", "ActionsAvailableReq"), act)[0], "not")
        self.assertEqual(check(self.item("Target the Bear", "SelectTargetsReq"), act)[0], "unchecked")

    def test_summary(self):
        from mtgai import adherence
        g = lambda won, f, c: {"gid": "g", "event": "e", "won": won, "checked": c, "followed": f, "partly": 0, "ts": 1,
                               "items": [{"label": "Attacks, turn 3", "status": "followed", "turn": 3, "do": "", "did": ""}] * f}
        s = adherence.summary([g(True, 5, 5), g(False, 1, 4)])
        self.assertEqual((s["games"], s["checked"], s["followed"]), (2, 9, 6))
        self.assertEqual(s["bands"]["mostly"], {"games": 1, "won": 1})
        self.assertEqual(s["bands"]["rarely"], {"games": 1, "won": 0})


class LearningTests(unittest.TestCase):
    def test_finish_and_prompt(self):
        from mtgai.learning import Learning, sections

        class Store(dict):
            def get(self, k, d=None): return dict.get(self, k, d)
            def put(self, k, v): self[k] = v

        class FakeApp:
            store, reports = Store(), {}
        L = Learning(FakeApp())
        L.finish({"answer": {"raw": "PLAY:\n- Count the crackback\nDRAFT:\n- Stay open\nDECKS:\n- Auras is best\nCHANGED: first"}}, 5.0)
        self.assertIn("Count the crackback", L.prompt_text())
        self.assertEqual(sections(L.playbook()["text"])["DRAFT"], ["Stay open"])
        L.finish({"answer": {"raw": "nonsense"}}, 9.0)  # unparsable: the old playbook stays
        self.assertEqual(L.playbook()["version"], 1)
        self.assertEqual(L.prompt_text("review"), "")  # reviews judge the game alone, so they can't echo the playbook

    def test_review_prompt_asks_for_the_cause(self):
        from unittest import mock
        with mock.patch.object(prompts, "game_text", lambda s, an: "STATE"):
            p = prompts.review_prompt({"result": ["you lost"]}, {})
        for word in ("DRAWS:", "OPPONENT:", "MISPLAY:"):
            self.assertIn(word, p)
        self.assertTrue(p.endswith("STATE"))
        self.assertIn("Sweepers:", prompts.SYSTEM)


class SetWatch(unittest.TestCase):
    def test_new_set_queues_ratings_and_meta(self):
        from unittest import mock
        from mtgai.downloads import Downloads

        class Store(dict):
            def get(self, k, d=None): return dict.get(self, k, d)
            def put(self, k, v): self[k] = v

        class DB:
            path = Path("/x/Raw_CardDatabase_1.mtga")
            sets = ["TRK", "FRA"]
            def q(self, sql, args=()): return [(s, 300) for s in self.sets]

        class Hub:
            def publish(self, *a): pass

        app = type("A", (), {"store": Store(), "db": DB(), "hub": Hub(), "state": {}, "cfg": {"auto_update": {"meta": ["Standard"]}}})()
        d = Downloads(app)
        with mock.patch("mtgai.paths.find_card_db", return_value=DB.path), mock.patch.object(d, "submit") as sub:
            self.assertEqual(d.watch_sets(), [])          # first run only remembers
            app.db.sets = ["TRK", "FRA", "ZZZ"]
            self.assertEqual(d.watch_sets(), ["ZZZ"])
            sub.assert_called_with(["ratings:ZZZ", "meta:Standard"])
            self.assertEqual(app.store["notice"]["sets"], ["ZZZ"])
            self.assertEqual(d.watch_sets(), [])          # announced once


class Replays(unittest.TestCase):
    def run_fixture(self, name):
        from mtgai.app import App, load_config
        path = FIX / name
        if not path.is_file():
            self.skipTest(f"{name} missing (export it with tools/scry_export.py)")
        cfg = load_config(Path("/nonexistent"))
        cfg["provider"] = "none"
        app = App(cfg, path)
        app.live = True
        jobs = []
        app.submit = jobs.append
        for h, o in iter_file(path):
            app.games.feed(h, o)
            app.drafts.feed(h, unwrap(o))
            app.refresh()
        return app, jobs

    def test_limited_match(self):
        app, jobs = self.run_fixture("match_fra_quickdraft.log")
        labels = [j.label for j in jobs]
        self.assertEqual(labels[0], "Mulligan")
        self.assertTrue(any(lb.startswith("Blocks") for lb in labels))
        self.assertTrue(any(lb.startswith("Attacks") for lb in labels))
        self.assertTrue(app.state["game"]["result"])
        blk = next(j for j in jobs if j.label.startswith("Blocks"))
        self.assertIn("attacking you", blk.prompt)
        self.assertIn("DECISION NOW: declare blockers", blk.prompt)
        self.assertEqual(len(labels), len(set(j.key for j in jobs)))
        lib = app.state["game"]["library"]
        self.assertEqual(lib["deck_size"], 40)
        self.assertEqual(lib["size"], lib["tracked"])
        self.assertEqual(sum(g["n"] for g in lib["groups"]), lib["tracked"])
        self.assertTrue(any("YOUR LIBRARY" in j.prompt for j in jobs if j.kind == "game"))
        act = app.state["game"]["actions"]  # advice tracking's record of what you did
        self.assertTrue(act["attacks"] and act["casts"])
        self.assertIn(act["opening"], range(4, 8))
        lost = any("Game: you lost" in r for r in app.state["game"]["result"])
        self.assertEqual(act["conceded"], lost)  # this recorded game ended in a concession

    def test_constructed_match(self):
        app, jobs = self.run_fixture("match_play_constructed.log")
        self.assertEqual(jobs[0].label, "Mulligan")
        main = next(j for j in jobs if j.label.startswith("Precombat"))
        self.assertIn("YOUR HAND:", main.prompt)
        self.assertTrue(all(j.context.get("game", "").endswith("#1") for j in jobs if j.kind == "game"))
        s = app.state["game"]
        self.assertIn("YOUR EARLIER ADVICE THIS TURN", prompts.game_prompt(s, s["analysis"], ["Precombat main: attack"]))
        self.assertNotIn("YOUR EARLIER ADVICE", prompts.game_prompt(s, s["analysis"], []))

    def test_bo3_sideboarding(self):
        from mtgai.app import App, load_config
        from mtgai.cards import CardDB
        db = CardDB(find_card_db())
        ids = [c["id"] for c in db.set_cards("FRA") if "Land" not in c["type"]][:8]
        mid = "bo3-match"
        lines = [
            "[UnityCrossThreadLogger]x\n" + room(mid).replace('"Play"', '"Traditional_Ladder"'),
            "[UnityCrossThreadLogger]x\n" + gre({"type": "GREMessageType_ConnectResp", "systemSeatIds": [1],
                                                 "connectResp": {"deckMessage": {"deckCards": ids[:4], "sideboardCards": ids[4:6]}}}),
            "[UnityCrossThreadLogger]x\n" + gre({"type": "GREMessageType_GameStateMessage", "systemSeatIds": [1], "gameStateMessage": {
                "type": "GameStateType_Full", "gameStateId": 5,
                "gameInfo": {"matchID": mid, "gameNumber": 1, "stage": "GameStage_GameOver", "superFormat": "SuperFormat_Constructed",
                             "results": [{"scope": "MatchScope_Game", "winningTeamId": 2}]},
                "players": [{"systemSeatNumber": 1, "teamId": 1, "lifeTotal": 0}, {"systemSeatNumber": 2, "teamId": 2, "lifeTotal": 9}],
                "turnInfo": {"turnNumber": 9, "activePlayer": 2},
                "zones": [{"zoneId": 28, "type": "ZoneType_Battlefield", "objectInstanceIds": [300]}],
                "gameObjects": [{"instanceId": 300, "grpId": ids[7], "ownerSeatId": 2, "controllerSeatId": 2, "zoneId": 28,
                                 "type": "GameObjectType_Card", "cardTypes": ["CardType_Creature"]}]}}),
            "[UnityCrossThreadLogger]x\n" + gre({"type": "GREMessageType_SubmitDeckReq", "systemSeatIds": [1], "msgId": 40,
                                                 "submitDeckReq": {"deck": {"deckCards": ids[:4], "sideboardCards": ids[4:6]}}}),
        ]
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "Player.log"
            f.write_text("\n".join(lines) + "\n")
            cfg = load_config(Path("/nonexistent"))
            cfg["provider"] = "none"
            app = App(cfg, f)
            app.live = True
            jobs = []
            app.submit = jobs.append
            for h, o in iter_file(f):
                app.games.feed(h, o)
                app.drafts.feed(h, unwrap(o))
                app.refresh()
            labels = [j.label for j in jobs]
            self.assertIn("Sideboarding for game 2", labels)
            sb = next(j for j in jobs if j.kind == "sideboard")
            self.assertIn(db.card(ids[7])["name"], sb.prompt)  # the card the opponent showed in game 1
            self.assertIn("SIDEBOARD: 1x", sb.prompt)

    def test_quick_draft_advice(self):
        from mtgai.app import App, load_config
        from mtgai.cards import CardDB
        db = CardDB(find_card_db())
        fra = [c["id"] for c in db.set_cards("FRA") if c["rarity"] in "CU" and "Basic" not in c["type"]]
        if len(fra) < 30:
            self.skipTest("FRA not in card database")
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "Player.log"
            ev = "QuickDraft_FRA_20261027"
            f.write_text(bot_status(ev, 0, 0, fra[:14]))
            cfg = load_config(Path("/nonexistent"))
            cfg["provider"] = "none"
            app = App(cfg, f)
            app.live = True
            jobs = []
            app.submit = jobs.append
            for h, o in iter_file(f):
                app.drafts.feed(h, unwrap(o))
            app.refresh()
            self.assertEqual(app.view, "draft")
            self.assertEqual([j.label for j in jobs], ["Pick P1p1"])
            self.assertIn("PACK (ranked", jobs[0].prompt)
            self.assertEqual(len(app.state["draft"]["analysis"]["rows"]), 14)


def gre(*msgs, ts=1795763280809):
    return json.dumps({"timestamp": str(ts), "greToClientEvent": {"greToClientMessages": list(msgs)}})


def room(mid, final=None, ts=1795763280809):
    info = {"gameRoomConfig": {"matchId": mid, "reservedPlayers": [
        {"systemSeatId": 1, "teamId": 1, "playerName": "Me", "eventId": "Play"},
        {"systemSeatId": 2, "teamId": 2, "playerName": "Them", "eventId": "Play"}]}}
    if final:
        info["finalMatchResult"] = {"resultList": final}
    return json.dumps({"timestamp": str(ts), "matchGameRoomStateChangedEvent": {"gameRoomInfo": info}})


class History(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.td.name) / "h.db")
        self.rec = Recorder(self.store)

    def tearDown(self):
        self.td.cleanup()

    def feed(self, head, obj):
        self.rec.feed(head, json.loads(obj) if isinstance(obj, str) else obj)

    def test_names_and_times(self):
        self.assertEqual(api_name("11/27/2026 8:29:19 AM\n<== StartHook(abc)"), "StartHook")
        self.assertEqual(api_name("==> DeckUpsertDeckV3 {"), "DeckUpsertDeck")
        self.assertEqual(head_ts("11/27/2026 8:29:19 PM\n<== X"), "2026-11-27T20:29:19Z")
        self.assertEqual(ticks_ts("1795763280809"), "2026-11-27T07:08:00Z")  # Unix ms
        self.assertEqual(ticks_ts("639313644505833236"), "2026-11-27T08:20:50Z")  # .NET ticks

    def test_match_record(self):
        mid = "m-1"
        self.feed("x", gre({"type": "GREMessageType_ConnectResp", "systemSeatIds": [1],
                            "connectResp": {"deckMessage": {"deckCards": [1, 1, 2], "sideboardCards": []}}}))
        self.feed("x", room(mid))
        self.feed("x", gre({"type": "GREMessageType_MulliganReq", "systemSeatIds": [1], "msgId": 5}))
        self.feed("x", gre({"type": "GREMessageType_MulliganReq", "systemSeatIds": [1], "msgId": 6}))
        self.feed("x", gre({"type": "GREMessageType_GameStateMessage", "systemSeatIds": [1], "gameStateMessage": {
            "gameInfo": {"matchID": mid, "gameNumber": 1, "superFormat": "SuperFormat_Constructed"},
            "players": [{"systemSeatNumber": 1, "teamId": 1}, {"systemSeatNumber": 2, "teamId": 2}],
            "turnInfo": {"turnNumber": 2, "activePlayer": 2},
            "zones": [{"zoneId": 28, "type": "ZoneType_Battlefield"}],
            "gameObjects": [{"instanceId": 300, "grpId": 77, "ownerSeatId": 2, "zoneId": 28, "type": "GameObjectType_Card"}]}}))
        res = [{"scope": "MatchScope_Game", "winningTeamId": 1}, {"scope": "MatchScope_Match", "winningTeamId": 1,
                                                                   "reason": "ResultReason_Concede"}]
        self.feed("x", room(mid, res))
        m = self.store.one("select * from matches where match_id=?", (mid,))
        g = self.store.one("select * from games where match_id=?", (mid,))
        self.assertEqual((m["won"], m["games_won"], m["opp_name"], m["format"], m["reason"]), (1, 1, "Them", "Constructed", "Concede"))
        self.assertEqual(m["start"], "2026-11-27T07:08:00Z")
        self.assertEqual((g["on_play"], g["mulligans"], g["turns"], g["opp_cards"]), (1, 1, 2, "[77]"))

    def test_inventory_courses_and_rewards(self):
        inv = {"Gold": 6775, "Gems": 410, "WildCardCommons": 1, "WildCardUnCommons": 2, "WildCardRares": 3,
               "WildCardMythics": 4, "TotalVaultProgress": 722, "WcTrackPosition": 7, "Boosters": [], "CustomTokens": {}}
        self.feed("11/27/2026 8:00:00 AM\n<== StartHook(a)", {"InventoryInfo": inv, "DeckSummaries": [
            {"DeckId": "d1", "Name": "Auras", "Attributes": [{"name": "Format", "value": "Standard"}]}],
            "DecksInternal": {"d1": {"MainDeck": [{"cardId": 5, "quantity": 4}], "Sideboard": []}}})
        self.feed("11/27/2026 8:01:00 AM\n<== StartHook(b)", {"InventoryInfo": inv})  # unchanged: no new row
        self.assertEqual(self.store.one("select count(*) from inventory")[0], 1)
        self.assertEqual(self.store.one("select main from decks where deck_id='d1'")[0], "[5,5,5,5]")
        self.feed("11/27/2026 9:00:00 AM\n==> EventJoin {", {"id": "1", "request": json.dumps(
            {"EventName": "QuickDraft_FRA_1", "EntryCurrencyType": "Gems", "EntryCurrencyPaid": 750})})
        self.feed("11/27/2026 9:00:01 AM\n<== EventJoin(c)", {"Course": {"CourseId": "c1", "InternalEventName":
                  "QuickDraft_FRA_1", "CurrentModule": "BotDraft"}, "InventoryInfo": {**inv, "Gems": 0, "Changes": [
                      {"Source": "EventPayEntry", "SourceId": "c1", "InventoryGems": -750}]}})
        self.feed("11/27/2026 11:00:00 AM\n<== EventClaimPrize(d)", {"Course": {"CourseId": "c1", "InternalEventName":
                  "QuickDraft_FRA_1", "CurrentModule": "Complete", "CurrentWins": 4, "CurrentLosses": 3},
                  "InventoryInfo": {**inv, "Gems": 450, "Changes": [{"Source": "EventReward", "SourceId": "c1",
                                                                       "InventoryGems": 450}]}})
        c = self.store.one("select * from courses where course_id='c1'")
        self.assertEqual((c["entry_currency"], c["entry_fee"], c["wins"], c["prize_gems"]), ("Gems", 750, 4, 450))

    def test_event_math(self):
        d = economy.bo1_distribution(0.5)
        self.assertAlmostEqual(sum(d.values()), 1.0, places=6)
        self.assertAlmostEqual(sum(economy.bo3_distribution(0.6).values()), 1.0, places=6)
        hi, lo = economy.event_ev("Premier Draft", 0.65), economy.event_ev("Premier Draft", 0.45)
        self.assertGreater(hi["ev_gems"], lo["ev_gems"])
        self.assertGreater(hi["avg_wins"], lo["avg_wins"])

    def test_bo3_uses_match_win_rate(self):
        self.assertAlmostEqual(economy.bo3_match_wr(0.5), 0.5)
        self.assertLess(economy.bo3_match_wr(0.25), 0.25)
        self.assertEqual(economy.event_ev("Traditional Draft", 0.25)["win_rate"], 16)
        self.assertAlmostEqual(economy.bo1_losses(0.01), 3, places=3)   # never reaches 7 wins
        self.assertLess(economy.bo1_losses(0.99), 0.1)                  # almost always 7-0

    def test_token_plan(self):
        inv = {"tokens": {"DraftToken": 2}}
        low = economy.token_plan(inv, 25.0, 12, "TRK", (79, 336, 4145), "Bronze")[0]
        self.assertEqual((low["best"], low["set"], low["count"]), ("Premier Draft", "TRK", 2))
        self.assertTrue(any("79 of its 336" in r for r in low["reasons"]))
        self.assertTrue(any("Bronze" in r for r in low["reasons"]))
        self.assertEqual(economy.token_plan(inv, 62.0, 30, "TRK", None, "Gold")[0]["best"], "Traditional Draft")
        self.assertEqual(economy.token_plan({"tokens": {}}, 50.0, 30, "TRK", None, None), [])


@unittest.skipUnless(HAVE_DB, "MTGA card database not installed")
class Advice(unittest.TestCase):
    def test_sideboard_and_review_prompts(self):
        p = prompts.sideboard_prompt("Traditional_Ladder", ["4x Bear"], ["2x Wall"], ["Shock"], "0-1", None)
        self.assertIn("SIDEBOARD: 2x Wall", p)
        self.assertIn("Score so far: 0-1", p)

    def test_opponent_prediction(self):
        from mtgai.cards import CardDB
        from mtgai.loc import ClientLoc
        from mtgai.stats import Stats
        db = CardDB(find_card_db())
        ids = [c["id"] for c in db.set_cards("FRA") if "Land" not in c["type"]][:6]
        with tempfile.TemporaryDirectory() as td:
            st = Store(Path(td) / "p.db")
            for i in range(3):
                st.x("insert into matches(match_id, format, event) values(?, 'Constructed', 'Play')", (f"m{i}",))
                st.x("insert into games(match_id, game_no, opp_cards, won) values(?, 1, ?, 1)",
                     (f"m{i}", json.dumps(ids[:4] if i < 2 else ids[2:6])))
            s = Stats(st, db, ClientLoc())
            n = [db.card(x)["name"] for x in ids]
            pr = s.predict_opponent(n[:2], "Constructed", "Play")
            self.assertEqual(pr["similar"], 2)
            self.assertEqual({c["name"] for c in pr["cards"]}, set(n[2:4]))


class MemReader(unittest.TestCase):
    def test_root_domain_export_on_arenas_mono(self):
        """The reader finds mono_get_root_domain and its mov/ret prologue in Arena's own Mono DLL."""
        import glob
        import struct
        from mtgai import memreader
        from mtgai.paths import steam_libraries
        dlls = [p for lib in steam_libraries() for p in glob.glob(
            str(lib / "steamapps/common/MTGA/MonoBleedingEdge/EmbedRuntime/mono-2.0-bdwgc.dll"))]
        if not dlls:
            self.skipTest("MTGA not installed")
        data = Path(dlls[0]).read_bytes()
        pe = struct.unpack_from("<i", data, 0x3C)[0]
        nsec, optsz = struct.unpack_from("<H", data, pe + 6)[0], struct.unpack_from("<H", data, pe + 20)[0]
        img = bytearray(struct.unpack_from("<I", data, pe + 24 + 56)[0])
        img[:0x1000] = data[:0x1000]
        for i in range(nsec):  # map the sections the way the loader does
            vsz, va, rsz, rp = struct.unpack_from("<IIII", data, pe + 24 + optsz + 40 * i + 8)
            img[va:va + min(rsz, vsz)] = data[rp:rp + min(rsz, vsz)]
        base = 0x10000000

        class FakeMem(memreader.Mem):
            def __init__(self):
                pass

            def read(self, addr, n):
                return bytes(img[addr - base:addr - base + n])

        m = FakeMem()
        rva = memreader.export_rva(m, base, "mono_get_root_domain")
        self.assertIsNotNone(rva)
        body = m.read(base + rva, 8)
        self.assertEqual((body[:3], body[7]), (b"\x48\x8b\x05", 0xC3))


class MetaPages(unittest.TestCase):
    TILE = """<div class='archetype-tile' id='1'><div aria-label='colors: blue red' class='x'></div>
<span class='deck-price-online'><a href="/archetype/standard-izzet-x-woe#online">Izzet &amp; Things</a></span>
<ul><li>Card A</li><li>Card B</li></ul><div class='archetype-tile-statistics'>
<div class='archetype-tile-statistic-name'>
META%
</div>
<div class='archetype-tile-statistic-value'>
5.4%
<span class='archetype-tile-statistic-value-extra-data'>
(176)
</span></div></div></div>"""

    def test_metagame_and_archetype(self):
        from mtgai.meta import parse_archetype, parse_metagame
        a = parse_metagame("<html>" + self.TILE + "</html>")
        self.assertEqual(a, [{"id": "standard-izzet-x-woe", "url": "https://www.mtggoldfish.com/archetype/standard-izzet-x-woe",
                              "name": "Izzet & Things", "colors": "UR", "meta": 5.4, "count": 176,
                              "key_cards": ["Card A", "Card B"]}])
        page = '<input type="hidden" name="deck_input[deck]" id="deck_input_deck" value="4 Opt\n20 Island\nsideboard\n2 Negate\n" />'
        self.assertEqual(parse_archetype(page), "4 Opt\n20 Island\n\nSideboard\n2 Negate\n")


class Providers(unittest.TestCase):
    def test_make(self):
        from mtgai import llm
        self.assertIsInstance(llm.make({"provider": "agy"}), llm.Antigravity)
        a = llm.make({"provider": "agy", "agy": {"model": "claude-sonnet-4-6"}})
        self.assertEqual(a.label(), "Antigravity claude-sonnet-4-6")
        self.assertEqual(llm.make({"provider": "agy"}).model, "gemini-3.8-flash-low")
        self.assertIsInstance(llm.make({"provider": "none"}), llm.DryRun)


class Mastery(unittest.TestCase):
    def test_graph_state_from_log(self):
        st = Store(Path(tempfile.mkdtemp()) / "m.db")
        rec = Recorder(st)
        nodes = {f"LevelTrack_Level_{i}": {"Status": "Completed" if i <= 15 else "Available"} for i in range(1, 17)}
        nodes.update({f"LevelTrack_Level_{i}_Reward": {"Status": "Completed", "TierRewardNodeState":
                      {"CurrentTiers": ["basic", "premium"]}} for i in range(1, 16)})
        rec.feed("<== GraphGetGraphState(abc)", {"NodeStates": nodes, "MilestoneStates": {}})
        self.assertEqual(st.get("mastery_log"), {"level": 16, "premium": True})
        rec.feed("<== GraphGetGraphState(def)", {"NodeStates": {"SkipNPEV2": {"Status": "Completed"}}})
        self.assertEqual(st.get("mastery_log"), {"level": 16, "premium": True})  # other graphs are ignored


@unittest.skipUnless(HAVE_DB, "MTGA card database not installed")
class DeckTracking(unittest.TestCase):
    def test_bo3_sideboarding_updates_the_deck(self):
        from mtgai.games import GameTracker
        tr = GameTracker()
        msg = lambda m: {"greToClientEvent": {"greToClientMessages": [m]}}
        tr.feed("x", msg({"type": "GREMessageType_ConnectResp", "systemSeatIds": [1],
                          "connectResp": {"deckMessage": {"deckCards": [1, 1, 2], "sideboardCards": [3]}}}))
        self.assertEqual(tr.deck, [1, 1, 2])
        tr.feed("x", msg({"type": "GREMessageType_SubmitDeckReq", "systemSeatIds": [1], "msgId": 9,
                          "submitDeckReq": {"deck": {"deckCards": [1, 1, 2], "sideboardCards": [3]}}}))
        self.assertEqual(tr.deck, [1, 1, 2])  # until you answer, the game-1 deck stands
        tr.feed("x", {"clientToMatchServiceMessageType": "ClientToMatchServiceMessageType_ClientToGREMessage",
                      "payload": {"type": "ClientMessageType_SubmitDeckResp", "respId": 9,
                                  "submitDeckResp": {"deck": {"deckCards": [1, 3, 2], "sideboardCards": [1]}}}})
        self.assertEqual(tr.deck, [1, 3, 2])  # swapped one copy of 1 for the sideboard card 3


class Answers(unittest.TestCase):
    def test_removal_text(self):
        from mtgai.cards import is_removal
        r = lambda text, type_="Instant": is_removal({"type": type_, "text": text})
        self.assertTrue(r("Destroy target creature. Surveil 1."))
        self.assertTrue(r("Khaaan deals twice X damage to target creature."))
        self.assertTrue(r("Each opponent sacrifices a nontoken creature of their choice."))
        self.assertTrue(r("Enchanted creature gets -4/-0, can't block.", "Enchantment — Aura"))
        self.assertFalse(r("Exile target creature card with mana value 3 or less from your graveyard."))
        self.assertFalse(r("Exile up to one other target nonland permanent you control. Return it."))
        self.assertFalse(r("Draw two cards."))

    def test_last_removal_warning(self):
        from mtgai import analysis
        cards = {1: {"name": "He's Dead, Jim", "type": "Instant", "text": "Destroy target creature."},
                 2: {"name": "Bear", "type": "Creature", "text": ""}}
        db = type("DB", (), {"card": lambda self, g: cards.get(g, {"name": "?", "type": "", "text": ""})})()
        opp = {"permanents": [{"name": "D-7 Raider", "power": 3, "toughness": 3, "keywords": ["Flying"]},
                              {"name": "Token Grunt", "power": 2, "toughness": 1, "keywords": []}]}
        s = {"active": "me", "hand": [{"name": "Bear", "grpId": 2}], "opp": opp,
             "library": {"answers": {"n": 1, "next": 4.0, "two": 8.0, "deck": 3, "names": ["Plasma Cascade"]}},
             "pending": {"type": "SelectTargetsReq", "source": "He's Dead, Jim", "source_grp": 1}}
        a = analysis.answers(db, s, None)
        self.assertTrue(a["last"])
        self.assertEqual(a["threats"][0]["name"], "D-7 Raider")  # the flyer outranks the bigger-looking token
        self.assertIn("last removal", a["note"])
        s2 = {**s, "hand": [{"name": "He's Dead, Jim", "grpId": 1}], "pending": {"type": "ActionsAvailableReq"}}
        self.assertNotIn("last", analysis.answers(db, s2, None))
        self.assertIsNone(analysis.answers(db, {**s2, "active": "opp"}, None))  # only on your own decisions

    def test_either_graveyard(self):
        """Superior Spider-Man copies a creature card from either graveyard: the opponent's 5/5 must be on the list."""
        from mtgai import analysis, prompts
        spidey = {"name": "Superior Spider-Man", "cost": "{2}{U}{B}", "power": 4, "toughness": 4, "keywords": [],
                  "type": "Legendary Creature — Spider Human Hero",
                  "text": "Mind Swap — You may have Superior Spider-Man enter as a copy of any creature card in a graveyard."}
        cr = lambda n, p, t, **k: {"name": n, "power": p, "toughness": t, "type": "Creature", "text": "", "keywords": [], **k}
        side = lambda yard, **k: {"life": 20, "hand": 3, "library": 40, "lands_total": 4, "open_mana": 4,
                                  "open_colors": "", "lands": {}, "permanents": [], "exile": [],
                                  "graveyard": [o["name"] for o in yard], "graveyard_creatures": yard, **k}
        s = {"turn": 7, "active": "me", "phase": "Main1", "step": "", "stack": [], "hand": [spidey],
             "me": side([cr("Ouroboroid", 1, 3), cr("Town Greeter", 1, 1), cr("Town Greeter", 1, 1)]),
             "opp": side([cr("Amalia Benavides Aguirre", 5, 5, keywords=["Ward"])]),
             "pending": {"type": "ActionsAvailableReq", "label": "choose an action", "options": []}}
        note = analysis.graveyard_reach(s)
        self.assertIn("EITHER graveyard", note)
        self.assertIn("Opponent's: Amalia Benavides Aguirre 5/5 [Ward]", note)
        text = prompts.game_text(s, {"notes": [note]})
        self.assertIn("CREATURE CARDS IN GRAVEYARDS", text)
        self.assertIn("[opponent's] Amalia Benavides Aguirre 5/5", text)
        self.assertIn("[yours] Town Greeter 1/1 — Creature (x2)", text)
        # Nothing in play cares about graveyards: no note, no section.
        s2 = {**s, "hand": [cr("Bear", 2, 2)]}
        self.assertIsNone(analysis.graveyard_reach(s2))
        self.assertNotIn("CREATURE CARDS IN GRAVEYARDS", prompts.game_text(s2, {"notes": []}))


class SeasonGoals(unittest.TestCase):
    def test_goals(self):
        from mtgai.economy import season_goal
        r = lambda **k: {"season": 95, "c_class": "Bronze", "c_level": 4, "c_step": 0, "c_won": 0, "c_lost": 0,
                         "l_class": "Bronze", "l_level": 1, "l_step": 0, "l_won": 4, "l_lost": 8, **k}
        self.assertEqual(season_goal([r()], "c", 40)["kind"], "qualify")  # no ranked games yet
        rows = [r(), r(l_step=2, l_won=5), r(l_class="Silver", l_level=4, l_won=6)]
        g = season_goal(rows, "l", 40)
        self.assertEqual(g["kind"], "locked")
        self.assertIn("Silver is locked in", g["text"])
        g = season_goal(rows[:2], "l", 40)  # Bronze 1, 2 of 4 steps, 2 steps a win (measured): one more win
        self.assertEqual((g["wins"], g["next"]), (1, "Silver"))
        g = season_goal([r(c_won=3, c_lost=2, c_level=1, c_step=2)], "c", 40)  # 4 steps at 2 a win
        self.assertEqual(g["wins"], 2)
        self.assertIn("500 gold", g["text"])


class Notify(unittest.TestCase):
    def test_only_finished_decisions(self):
        import threading
        from collections import deque
        from mtgai.app import App
        fake = type("F", (), {})()
        fake.lock, fake.history, fake.game_advice, fake.advice = threading.Lock(), deque(maxlen=12), {}, None
        fake.hub = type("H", (), {"publish": lambda *a: None})()
        sent = []
        fake.notify = lambda title, body: sent.append((title, body))
        done = {"label": "Precombat main, turn 3", "kind": "game", "status": "done", "answer": {"do": "Cast Bear."}}
        fake.cfg = {"notify": False}
        App.set_advice(fake, done, final=True)
        self.assertEqual(sent, [])  # off by default
        fake.cfg = {"notify": True}
        App.set_advice(fake, {**done, "status": "thinking"})
        App.set_advice(fake, {**done, "label": "Review of game 1"}, final=True)
        App.set_advice(fake, done, final=True)
        self.assertEqual(sent, [("Precombat main, turn 3", "Cast Bear.")])


class AdviceLog(unittest.TestCase):
    def test_rotates(self):
        from mtgai.app import App
        fake = type("F", (), {})()
        fake.advice_log = Path(tempfile.mkdtemp()) / "advice.jsonl"
        fake.ADVICE_LOG_MAX = 100
        fake.advice_log.write_text("x" * 200)
        job = type("J", (), {"label": "L", "prompt": "p"})()
        App._log_advice(fake, job, {"status": "done", "answer": {"raw": "DO: x"}, "provider": "t"})
        self.assertEqual(fake.advice_log.with_name("advice.jsonl.1").read_text(), "x" * 200)
        self.assertEqual(json.loads(fake.advice_log.read_text())["label"], "L")


class Odds(unittest.TestCase):
    def test_hypergeometric(self):
        from mtgai import odds
        self.assertAlmostEqual(odds.at_least(60, 24, 7, 1), 1 - (36 * 35 * 34 * 33 * 32 * 31 * 30) / (60 * 59 * 58 * 57 * 56 * 55 * 54))
        self.assertEqual(odds.at_least(10, 0, 3, 1), 0.0)
        self.assertEqual(odds.at_least(10, 5, 3, 0), 1.0)
        self.assertAlmostEqual(sum(odds.between(40, 17, 7, k, k) for k in range(8)), 1.0)

    def test_land_counts(self):
        from mtgai import odds
        self.assertEqual(odds.recommended_lands(60, 3.0), 25)
        self.assertEqual(odds.recommended_lands(40, 3.0), 17)
        self.assertIsNone(odds.recommended_lands(100, 3.0))
        k = odds.keep_odds(3, 33, 14)
        self.assertEqual(k["t3_play"], 100)  # three lands in hand already
        self.assertLess(odds.keep_odds(1, 33, 16)["t3_play"], 30)

    def test_rank_history(self):
        from mtgai.stats import Stats
        st = Store(Path(tempfile.mkdtemp()) / "t.db")
        st.x("insert into ranks(ts, season, c_class, c_level, c_step, l_class, l_level, l_step) values"
             "('2026-11-01T00:00:00Z', 95, 'Bronze', 4, 0, 'Silver', 2, 3)")
        r = Stats(st, None, None).rank_history()
        self.assertEqual(r["season"], 95)
        self.assertEqual(r["points"][0]["l"]["label"], "Silver 2 · 3 pips")
        self.assertAlmostEqual(r["points"][0]["l"]["v"], 4 + 2 + 3 / 6, places=2)


class Aetherhub(unittest.TestCase):
    ROW = """<tbody class="ae-tbody-deckrow">
<tr class="ae-deck-row" data-color="wr" data-title="Boros" onclick="x">
<td><a class="ae-decklink" href="/Metagame/Historic-BO1/Deck/boros-1439878"><div class="ae-cardimg lazy"
 data-src="https://aetherhub.b-cdn.net/images/cards/mtg-FDN/Abiding%20Grace.123.jpg?quality=60"></div></a></td>
<td><b class="d-none d-md-block">1,031 matches</b></td></tr>
<tr><td><span class="percent-metagame">3.5% of Metagame</span></td></tr></tbody>"""

    def test_parse(self):
        from mtgai.meta import aetherhub_list, parse_aetherhub
        a = parse_aetherhub("x" + self.ROW + self.ROW.replace("boros-1439878", "boros-1439999").replace("Abiding%20Grace.123", "Sear"))
        self.assertEqual([x["name"] for x in a], ["Boros (Abiding Grace)", "Boros (Sear)"])
        self.assertEqual((a[0]["colors"], a[0]["meta"], a[0]["count"], a[0]["deck_id"]), ("WR", 3.5, 1031, "1439878"))
        self.assertEqual(aetherhub_list("4 A\r\n2 B\r\n\r\n1 C\r\n"), "4 A\n2 B\n\nSideboard\n1 C\n")
        self.assertIsNone(aetherhub_list("<html>not a list</html>"))
        self.assertEqual(aetherhub_list("1 A\n8 Forest\n\n1 Cmdr\n", commander=True), "Commander\n1 Cmdr\n\nDeck\n1 A\n8 Forest\n")


class RatingsSave(unittest.TestCase):
    def test_refresh_never_downgrades(self):
        import mtgai.ratings as R
        old_cache, old_path = R.CACHE, R.ratings_path
        try:
            R.CACHE = Path(tempfile.mkdtemp())
            R.ratings_path = lambda s: R.CACHE / f"ratings_{s}.json"
            full = {"meta": {"games": 297964}, "cards": {"a": {"gih_wr": 55.0}, "b": {"gih_wr": 60.1}}}
            thin = {"meta": {"games": 844, "kind": "card_ratings"}, "cards": {"a": {"gih_wr": None}, "b": {"gih_wr": None}}}
            R._save("FRA", full)
            self.assertEqual(R.quality(R._save("FRA", thin)), (2, 297964))
            self.assertEqual(json.loads(R.ratings_path("FRA").read_text())["meta"]["games"], 297964)
            more = {"meta": {"games": 300000}, "cards": {**full["cards"], "c": {"gih_wr": 50.0}}}
            self.assertEqual(R.quality(R._save("FRA", more)), (3, 300000))
        finally:
            R.CACHE, R.ratings_path = old_cache, old_path


class SeventeenLands(unittest.TestCase):
    def test_token_file(self):
        import stat
        from mtgai import seventeen as sl
        good = "1b4e28ba-2fa1-41d2-883f-0016d3cca427"
        self.assertEqual(sl.valid_token(" " + good + " "), good)
        self.assertIsNone(sl.valid_token("not-a-token"))
        old = sl.INI
        try:
            sl.INI = Path(tempfile.mkdtemp()) / ".mtga_follower.ini"
            self.assertIsNone(sl.token())
            with self.assertRaises(ValueError):
                sl.set_token("nope")
            sl.set_token(good)
            self.assertEqual(sl.token(), good)
            self.assertEqual(stat.S_IMODE(sl.INI.stat().st_mode), 0o600)
            st = sl.status(False)
            self.assertEqual(st["token_hint"], "…a427")
            self.assertNotIn(good, json.dumps(st))  # the full token never leaves the file
        finally:
            sl.INI = old


class DownloadJobs(unittest.TestCase):
    def test_valid_jobs_and_labels(self):
        from mtgai.downloads import Downloads
        for j in ("meta:Historic", "ratings:TRK", "images:owned", "images:meta", "images:decks", "collection"):
            self.assertTrue(Downloads._valid(j), j)
            self.assertTrue(Downloads.label(j))
        for j in ("meta:Pauper", "ratings:../x", "images:all", "rm -rf", ""):
            self.assertFalse(Downloads._valid(j), j)


class MetaIdentify(unittest.TestCase):
    def test_event_format(self):
        from mtgai.meta import event_format
        self.assertEqual(event_format("Play"), "Standard")
        self.assertEqual(event_format("Traditional_Ladder"), "Standard")
        self.assertEqual(event_format("Historic_Ladder"), "Historic")
        self.assertIsNone(event_format("QuickDraft_TRK_20261119"))
        self.assertEqual(event_format("Play_Brawl_Historic"), "Historic Brawl")
        self.assertEqual(event_format("Play_Brawl"), "Brawl")

    def test_identify(self):
        from mtgai.cards import CardDB
        from mtgai.collection import Collection
        from mtgai.library import Library
        from mtgai.meta import Meta
        db = CardDB(find_card_db())
        store = Store(Path(tempfile.mkdtemp()) / "t.db")
        coll = Collection(db, path=Path("/nonexistent"), store=store)
        coll.loaded_at = 1e18
        lib = Library(store, db, coll)
        a = "4 Llanowar Elves\n4 Healer's Hawk\n4 Duress\n10 Forest\n"
        b = "4 Llanowar Elves\n4 Shock\n4 Opt\n10 Island\n"
        store.put("meta:Standard", {"fetched": 1, "decks": [
            {"id": "a", "name": "Deck A", "colors": "WG", "meta": 9.0, "url": "u", "list": a},
            {"id": "b", "name": "Deck B", "colors": "UR", "meta": 5.0, "url": "u", "list": b}]})
        m = Meta(store, lib, coll)
        r = m.identify(["Shock", "Opt", "Llanowar Elves"], "Play")
        self.assertEqual(r["name"], "Deck B")
        self.assertEqual(r["confidence"], "high")
        self.assertNotIn("Shock", [c["name"] for c in r["expect"]])
        self.assertIsNone(m.identify(["Llanowar Elves"], "Play"))           # one card: too little to go on
        self.assertIsNone(m.identify(["Shock", "Opt"], "QuickDraft_X_1"))  # Limited: no meta lists


class Builder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mtgai.cards import CardDB
        from mtgai.collection import Collection
        from mtgai.library import Library
        cls.db = CardDB(find_card_db())
        cls.store = Store(Path(tempfile.mkdtemp()) / "t.db")
        coll = Collection(cls.db, path=Path("/nonexistent"), store=cls.store)
        coll.loaded_at = 1e18  # no collection: ownership unknown
        cls.lib = Library(cls.store, cls.db, coll)

    def test_import_export_roundtrip(self):
        text = "Deck\n4 Healer's Hawk (FDN) 142\n20 Plains\n2 Llanowar Elves\n1 Not A Real Card Qq\n\nSideboard\n2 Duress\n"
        p = self.lib.parse(text)
        self.assertEqual(p["unknown"], ["1 Not A Real Card Qq"])
        names = {self.db.card(g)["name"]: n for g, n in p["main"]}
        self.assertEqual(names, {"Healer's Hawk": 4, "Plains": 20, "Llanowar Elves": 2})
        self.assertEqual([(self.db.card(g)["name"], n) for g, n in p["side"]], [("Duress", 2)])
        out = self.lib.export(p)
        self.assertIn("4 Healer's Hawk (FDN) 142", out)
        self.assertTrue(out.startswith("Deck\n") and "\n\nSideboard\n2 Duress" in out)
        again = self.lib.parse(out)
        self.assertEqual(sorted(again["main"]), sorted(p["main"]))

    def test_analyze_and_save(self):
        p = self.lib.parse("6 Healer's Hawk\n10 Plains")
        a = self.lib.analyze({"format": "Standard", **p})
        self.assertEqual(a["count"], 16)
        self.assertEqual(a["too_many"], ["Healer's Hawk"])  # basics are exempt
        self.assertEqual(a["curve"]["lands"], 10)
        b = self.lib.save_build({"name": "T", "format": "Standard", **p})
        self.assertEqual(self.lib.get_build(b["id"])["main"], [[g, n] for g, n in p["main"]])
        self.lib.delete_build(b["id"])
        self.assertIsNone(self.lib.get_build(b["id"]))

    def test_autobuild_parse(self):
        from mtgai.autobuild import AutoBuilder
        ab = AutoBuilder(self.lib, self.lib.coll, self.store)
        p = ab.clean({"format": "Standard", "colors": "w", "strategy": "aggro", "wildcards": 99})
        self.assertEqual((p["colors"], p["wildcards"], p["curve"]), ("W", 40, "any"))
        text = ("NAME: Hawks\nDECK:\n4 Healer's Hawk\n4x Llanowar Elves\n1 Not A Card Qq\nUPGRADES:\n"
                "+2 Duress (C), -1 Healer's Hawk, -1 Llanowar Elves: test\nDO: attack\nWHY: because")
        r = ab.parse(text, p)
        d = r["deck"]
        self.assertEqual(d["name"], "Hawks")
        self.assertEqual(sum(n for _, n in d["main"]), 60)  # topped up with basics
        self.assertTrue(any("Not A Card" in x for x in r["issues"]))
        u = r["upgrades"][0]
        self.assertEqual((u["add"]["name"], u["add"]["n"]), ("Duress", 2))
        self.assertEqual([x["name"] for x in u["removes"]], ["Healer's Hawk", "Llanowar Elves"])
        loose = ab._loose_list("DO: Deck — 20 Plains; 4 each Healer's Hawk and Duress; 2 Llanowar Elves.")
        self.assertEqual(loose, [(20, "Plains"), (4, "Healer's Hawk"), (4, "Duress"), (2, "Llanowar Elves")])

    def test_limited_parse(self):
        from mtgai.autobuild import AutoBuilder
        ab = AutoBuilder(self.lib, self.lib.coll, self.store)
        hawk, elves, duress = (self.lib.by_name(n)["id"] for n in ("Healer's Hawk", "Llanowar Elves", "Duress"))
        pool = [hawk, hawk, elves, duress]
        p = ab.clean({"format": "Limited"})
        r = ab.parse("NAME: T\nDECK:\n3 Healer's Hawk\n1 Llanowar Elves\n16 Plains\nDO: go", p, pool)
        self.assertEqual(r["deck"]["format"], "Limited")
        self.assertEqual(sum(n for _, n in r["deck"]["main"]), 40)  # topped up to 40 with basics
        self.assertTrue(any("aren't in your pool" in x and "3× Healer's Hawk" in x for x in r["issues"]))
        self.assertEqual(sorted(self.lib.db.card(g)["name"] for g, _ in r["deck"]["side"]), ["Duress"])
        self.assertEqual(r["upgrades"], [])
        a = self.lib.analyze({"format": "Limited", **r["deck"]})
        self.assertEqual((a["size"], a["too_many"], a["illegal"]), (40, [], []))
        self.assertIn("Healer's Hawk", ab.limited_prompt(p, pool, None, "QuickDraft_X", "no ratings"))

    def test_identity_and_off_color(self):
        e = {"colors": "W", "cost": "{1}{W}", "text": "{2}{U}, {T}: Draw a card."}
        self.assertEqual(self.lib.identity(e), {"W", "U"})
        shock = self.lib.by_name("Shock")["id"]
        hawk = self.lib.by_name("Healer's Hawk")["id"]
        a = self.lib.analyze({"format": "Brawl", "main": [[shock, 1], [hawk, 1]], "command": [[hawk, 1]]})
        self.assertEqual(a["off_color"], ["Shock"])

    def test_search(self):
        r = self.lib.search({"q": "lifelink flying", "colors": "W", "type": "Creature", "cmc": "1", "owned": ""})
        self.assertIn("Healer's Hawk", [c["name"] for c in r["cards"]])
        for c in r["cards"]:
            self.assertTrue(set(c["colors"]) <= {"W"})
            self.assertEqual(c["cmc"], 1)


class TurnMemory(unittest.TestCase):
    def test_earlier_advice_same_turn_only(self):
        import threading
        from collections import deque
        from mtgai.app import App
        fake = type("F", (), {})()
        fake.lock, fake.history, fake._game_id = threading.Lock(), deque(maxlen=12), App._game_id
        fake._turn_plans = lambda s: App._turn_plans(fake, s)
        s = {"match_id": "m", "game_no": 1, "turn": 13}
        def adv(label, turn, game="m#1", status="done"):
            return {"label": label, "kind": "game", "status": status, "answer": {"do": label + " plan"},
                    "context": {"turn": turn, "game": game}}
        for a in (adv("old turn", 12), adv("first", 13), adv("other game", 13, "x#1"),
                  adv("cancelled", 13, status="superseded"), adv("second", 13)):
            fake.history.appendleft(a)
        self.assertEqual(App.turn_advice(fake, s), ["first: first plan", "second: second plan"])

    def test_follow_plan(self):
        import threading
        from collections import deque
        from mtgai.app import App
        fake = type("F", (), {})()
        fake.lock, fake.history, fake._game_id, fake.cfg = threading.Lock(), deque(maxlen=12), App._game_id, {}
        fake._turn_plans = lambda s: App._turn_plans(fake, s)
        plan = lambda label, do: {"label": label, "kind": "game", "status": "done", "answer": {"do": do},
                                  "context": {"turn": 9, "game": "m#1"}}
        fake.history.appendleft(plan("Precombat main, turn 9", "Cast Plasma Cascade on Worf, then attack with Dahar Master."))
        base = {"match_id": "m", "game_no": 1, "turn": 9}
        atk = {**base, "pending": {"type": "DeclareAttackersReq"}}
        self.assertIn("attack with Dahar Master", App.follow_plan(fake, atk)["do"])
        tgt = {**base, "pending": {"type": "SelectTargetsReq", "source": "Plasma Cascade (yours)",
                                   "options": [{"name": "Worf, Honor-Bound Warrior (opponent's)"}, {"name": "Horta (yours)"}]}}
        self.assertTrue(App.follow_plan(fake, tgt)["do"].startswith("Worf, Honor-Bound Warrior"))
        other = {**tgt, "pending": {**tgt["pending"], "source": "Guidance Failure"}}
        self.assertIsNone(App.follow_plan(fake, other))       # the plan didn't mention this spell
        self.assertIsNone(App.follow_plan(fake, {**atk, "turn": 10}))  # a new turn needs a new plan
        fake.cfg = {"follow_plan": False}
        self.assertIsNone(App.follow_plan(fake, atk))
        # Curly apostrophes, short names and ability sources (what the AI actually writes).
        fake.cfg = {}
        fake.history.appendleft(plan("Precombat main, turn 9",
                                     "Cast Shardmage’s Rescue on Vendor; pay {1} for a Role on Survivor, then attack."))
        rescue = {**base, "pending": {"type": "SelectTargetsReq", "source": "Shardmage's Rescue (yours)",
                                      "options": [{"name": "Spellbook Vendor (yours)"}, {"name": "Optimistic Scavenger (yours)"}]}}
        self.assertTrue(App.follow_plan(fake, rescue)["do"].startswith("Spellbook Vendor"))
        role = {**base, "pending": {"type": "SelectTargetsReq", "source": "ability of Spellbook Vendor",
                                    "options": [{"name": "Veteran Survivor (yours)"}, {"name": "Spellbook Vendor (yours)"}]}}
        self.assertTrue(App.follow_plan(fake, role)["do"].startswith("Veteran Survivor"))
        # The plan also names an attacker: the clause after the spell decides (seen in the TRK draft).
        fake.history.appendleft(plan("Precombat main, turn 9",
                                     "No land. Cast He’s Dead, Jim on Dal R’El, surveil, then attack with Fugitive Listener for 3."))
        jim = {**base, "pending": {"type": "SelectTargetsReq", "source": "He's Dead, Jim",
                                   "options": [{"name": "Starfleet Security (opponent's)"}, {"name": "Fugitive Listener (yours)"},
                                               {"name": "Dal R'El, Augment Orphan (opponent's)"}]}}
        self.assertTrue(App.follow_plan(fake, jim)["do"].startswith("Dal R'El, Augment Orphan"))
        fake.history.appendleft(plan("Precombat main, turn 9",
                                     "Cast He’s Dead, Jim on the Surveyors if De-evolve is on the Probe; otherwise kill the Probe."))
        jim2 = {**jim, "pending": {**jim["pending"], "options": [{"name": "Xindi Surveyors (opponent's)"},
                                                                 {"name": "Federation Probe (opponent's)"}]}}
        self.assertIsNone(App.follow_plan(fake, jim2))  # a conditional plan still asks the AI

    def test_main_again_after_new_card(self):
        from mtgai.app import App
        fake = type("F", (), {})()
        fake.done_keys, fake._main_hand = set(), {}
        key = ("m", 1, "main", 7, "Main1")
        s = {"hand": [{"id": 1, "name": "Commune with Beavers"}, {"id": 2, "name": "Bookworm"}]}
        fake._main_hand[key] = {1, 2}
        fake.done_keys.add(key)
        self.assertEqual(App.main_again(fake, {"hand": [{"id": 2, "name": "Bookworm"}]}, key, "Precombat main, turn 7"),
                         (None, None))  # you cast something: nothing new to look at
        s2 = {"hand": [{"id": 2, "name": "Bookworm"}, {"id": 9, "name": "Overgrown Tomb"}]}
        k2, label = App.main_again(fake, s2, key, "Precombat main, turn 7")
        self.assertEqual(k2, key + ("again", 1))
        self.assertIn("Overgrown Tomb", label)
        fake.done_keys |= {key + ("again", 1), key + ("again", 2)}
        self.assertEqual(App.main_again(fake, s2, key, "x"), (None, None))  # at most twice a phase


    def test_cancelled_main_plan_comes_back(self):
        import threading
        from collections import deque
        from mtgai import llm
        from mtgai.app import App, Job
        fake = type("F", (), {})()
        class P:
            label = staticmethod(lambda: "fake")
            def ask(self, *a, **k):
                raise llm.Cancelled()
        fake.provider, fake.cfg, fake.done_keys = P(), {"knowledge_dir": "/nonexistent"}, set()
        fake.learning = type("L", (), {"prompt_text": lambda self, *a: ""})()
        seen = []
        fake.set_advice = lambda adv, final=False: seen.append(adv["status"])
        fake._log_advice = lambda job, adv: None
        main = ("m", 1, "main", 9, "Main1")
        tgt = ("m", 1, "tgt", 9, 77)
        fake.done_keys |= {main, tgt}
        for k in (main, tgt):
            App.run_job(fake, Job(k, "game", "x", "prompt"))
        self.assertEqual(seen[-1], "superseded")
        self.assertNotIn(main, fake.done_keys)  # the plan asks again when the main phase returns
        self.assertIn(tgt, fake.done_keys)      # a target you already answered doesn't

    def test_run_job_layout_and_effort(self):
        """The system prompt stays the same between calls (prompt cache); notes and playbook go with the question;
        hard spots ask for more effort."""
        from mtgai.app import App, Job
        with tempfile.TemporaryDirectory() as d:
            k = Path(d)
            (k / "player.md").write_text("player-note")
            (k / "decks").mkdir()
            (k / "decks" / "a.md").write_text("# Mono-White Auras\n- deck-note\n")
            calls = []
            class P:
                label = staticmethod(lambda: "fake")
                def ask(self, system, user, **kw):
                    calls.append((system, user, kw.get("effort")))
                    return "DO: 1. Play Plains 2. Attack\nWHY: w\nWATCH: x\nNEXT: y"
            fake = type("F", (), {})()
            fake.provider, fake.cfg, fake.done_keys = P(), {"knowledge_dir": d}, set()
            fake.learning = type("L", (), {"prompt_text": lambda self, *a: "THIS PLAYER'S PLAYBOOK:\nPLAY:\n- pb-line"})()
            got = []
            fake.set_advice = lambda adv, final=False: got.append(adv)
            fake._log_advice = lambda job, adv: None
            App.run_job(fake, Job(("g", 1), "game", "x", "Q? | your deck: Mono-White Auras"))
            App.run_job(fake, Job(("g", 2), "game", "y", "Q2? | your deck: Mono-White Auras", context={"hard": True}))
        (s1, u1, e1), (s2, u2, e2) = calls
        self.assertEqual(s1, s2)
        self.assertIn("player-note", s1)
        self.assertNotIn("deck-note", s1)
        self.assertNotIn("pb-line", s1)
        self.assertIn("deck-note", u1)
        self.assertIn("pb-line", u1)
        self.assertTrue(u1.endswith("Q? | your deck: Mono-White Auras"))
        self.assertEqual((e1, e2), (None, "medium"))
        self.assertEqual(got[-1]["answer"]["steps"], ["Play Plains", "Attack"])

    def test_idle_main_phase(self):
        from mtgai.app import App
        fake = type("F", (), {})()
        fake.cfg = {"triggers": {"main": True, "response": True}}
        s = {"match_id": "m", "game_no": 1, "turn": 14, "active": "me", "phase": "Main1", "stack": [],
             "pending": {"type": "ActionsAvailableReq", "options": [{"action": "Cast", "affordable": False}]}}
        self.assertEqual(App.game_trigger(fake, s)[0], ("m", 1, "idle", 14))
        s["pending"]["options"][0]["affordable"] = True
        self.assertEqual(App.game_trigger(fake, s)[0][2], "main")
        s.update(phase="Main2")
        s["pending"]["options"][0]["affordable"] = False
        self.assertIsNone(App.game_trigger(fake, s)[0])

    def test_library_search_and_choices(self):
        import threading
        from collections import deque
        from mtgai.app import App
        from mtgai.games import Snapshotter
        fake = type("F", (), {})()
        fake.cfg = {"triggers": {"choices": True}}
        s = {"match_id": "m", "game_no": 1, "turn": 7, "pending": {"type": "SearchReq", "msg_id": 5, "context": "Search",
             "source": "Formidable Speaker", "options": [{"name": "Superior Spider-Man"}, {"name": "Ardyn, the Usurper"}]}}
        self.assertEqual(App.game_trigger(fake, s), (("m", 1, "choice", 5), "Search for Formidable Speaker"))
        s["pending"].update(type="SelectNReq", context="Resolution", source="#9007")
        self.assertEqual(App.game_trigger(fake, s)[1], "Choose")  # no "#9007" in the label
        # The plan shortcut no longer answers card choices: those cards are usually new (milled, drawn).
        fake.lock, fake.history, fake._game_id = threading.Lock(), deque(maxlen=12), App._game_id
        fake._turn_plans = lambda st: App._turn_plans(fake, st)
        fake.history.appendleft({"label": "Precombat main, turn 7", "kind": "game", "status": "done",
                                 "answer": {"do": "Cast Overlord of the Balemurk, return Superior Spider-Man."},
                                 "context": {"turn": 7, "game": "m#1"}})
        s["pending"].update(source="Overlord of the Balemurk")
        self.assertIsNone(App.follow_plan(fake, s))
        # Parsing: itemsSought, each name once.
        names = {1: "Superior Spider-Man", 2: "Forest"}
        db = type("DB", (), {"card": lambda self, g: {"name": names[g]}})()
        g = type("G", (), {})()
        g.objects = {10: {"grpId": 1, "type": "GameObjectType_Card"}, 11: {"grpId": 1, "type": "GameObjectType_Card"},
                     12: {"grpId": 2, "type": "GameObjectType_Card"}}
        g.pending = {"type": "GREMessageType_SearchReq", "msgId": 5,
                     "searchReq": {"maxFind": 1, "itemsToSearch": [10, 11, 12], "itemsSought": [10, 11]}}
        tr = type("T", (), {"my_seat": 1})()
        sn = Snapshotter.__new__(Snapshotter)
        sn.db = db
        out = Snapshotter.pending(sn, g, tr, {})
        self.assertEqual([o["name"] for o in out["options"]], ["Superior Spider-Man"])

    def test_repeat_ask_press_ignored(self):
        import threading, time
        from mtgai.app import App, Job
        fake = type("F", (), {})()
        fake.job_cv, fake.lock, fake.next_job = threading.Condition(), threading.Lock(), None
        fake.current = Job(("manual", time.time()), "game", "Asked: turn 9 Combat")
        sent = []
        fake.submit = sent.append
        fake.view, fake.state = "game", {"game": None}
        App.ask_again(fake)
        self.assertEqual(sent, [])

    def test_card_db_reload(self):
        import sqlite3
        from mtgai.cards import CardDB
        def make(path, name):
            con = sqlite3.connect(path)
            con.executescript("create table Enums (Type, Value, LocId); create table Localizations_enUS (LocId, Loc, Formatted);"
                              "create table Cards (GrpId, TitleId);")
            con.execute("insert into Localizations_enUS values (1, ?, 1)", (name,))
            con.execute("insert into Cards values (7, 1)")
            con.commit(); con.close()
        with tempfile.TemporaryDirectory() as td:
            a, b = Path(td) / "a.mtga", Path(td) / "b.mtga"
            make(a, "Old"); make(b, "New")
            db = CardDB(a)
            self.assertEqual(db.loc(1), "Old")
            db.reload(b)
            self.assertEqual((db.path, db.loc(1)), (b, "New"))

    def test_game_timeline(self):
        from mtgai.recorder import Game, Recorder
        g = Game(1)
        zones = {31: ("ZoneType_Hand", 1), 28: ("ZoneType_Battlefield", None)}
        card = lambda i, grp, seat, **k: {"instanceId": i, "grpId": grp, "type": "GameObjectType_Card",
                                          "controllerSeatId": seat, **k}
        zt = lambda cat, i, dest=None: {"type": ["AnnotationType_ZoneTransfer"], "affectedIds": [i], "details": [
            {"key": "category", "valueString": [cat]}] + ([{"key": "zone_dest", "valueInt32": [dest]}] if dest else [])}
        Recorder._timeline(g, {"gameObjects": [card(5, 100, 1), card(6, 200, 2, attackState="AttackState_Attacking")],
                               "players": [{"systemSeatNumber": 1, "lifeTotal": 20}, {"systemSeatNumber": 2, "lifeTotal": 20}],
                               "annotations": [zt("CastSpell", 5), zt("Return", 5, 31), zt("Draw", 5)]}, 3, zones)
        Recorder._timeline(g, {"gameObjects": [card(6, 200, 2, attackState="AttackState_Attacking")],
                               "players": [{"systemSeatNumber": 1, "lifeTotal": 17}]}, 3, zones)
        Recorder._timeline(g, {"players": [{"systemSeatNumber": 1, "lifeTotal": 15}]}, 5, zones)
        self.assertEqual(g.log, [[3, 2, "attack", 200], [3, 1, "cast", 100], [3, 1, "returned to hand", 100]])
        self.assertEqual(g.life[1], [[3, 17], [5, 15]])  # one point per turn, the latest value wins

    def test_activity_calendar(self):
        from datetime import datetime, timedelta, timezone
        from mtgai.stats import Stats
        now = datetime.now(timezone.utc)
        iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")
        ms = [{"start": iso(now), "won": True}, {"start": iso(now), "won": False},
              {"start": iso(now - timedelta(weeks=40)), "won": True}, {"start": "", "won": True}]
        cal = Stats._calendar(ms)
        self.assertEqual(len(cal), 1)  # the 40-week-old match and the one without a date are left out
        self.assertEqual((cal[0]["w"], cal[0]["l"]), (1, 1))
        self.assertEqual(cal[0]["day"], now.astimezone().date().isoformat())  # local day, not UTC

    def test_opponent_memory(self):
        from types import SimpleNamespace as NS
        from mtgai.app import App
        row = lambda i, opp, won, cards, start: {"id": i, "opp": opp, "won": won, "opp_cards": cards, "start": start,
                                                 "event_title": "Ranked", "event": "Ladder", "games_won": 2 if won else 0,
                                                 "games_lost": 0 if won else 2, "deck": "Mine", "opp_colors": "UB"}
        rows = [row("m3", "Rival", None, ["Shock"], "2026-11-30"), row("m2", "Rival", True, ["Shock", "Duress"], "2026-11-29"),
                row("m1", "Rival", False, ["Shock"], "2026-11-01"), row("x", "Sparky", True, [], "2026-11-01")]
        fake = NS(BOT_NAMES=App.BOT_NAMES, store=NS(version=1), stats=NS(match_rows=lambda: rows),
                  _mu_cache=(1, [(rows[1], "Dimir Midrange", "UB")]), _om_cache=(None, None))
        fake.matchups = lambda: None
        om = App.opponent_memory(fake, "Rival", "m3")  # the match in progress is not "before"
        self.assertEqual((om["n"], om["w"], om["l"], om["cards"][0]), (2, 1, 1, "Shock"))
        self.assertEqual(om["matches"][0]["archetype"], "Dimir Midrange")
        self.assertIsNone(App.opponent_memory(fake, "Sparky"))
        self.assertIsNone(App.opponent_memory(fake, "Stranger"))

    def test_rating_estimates(self):
        from mtgai.ratings import with_estimates
        cards = {f"c{i}": {"name": f"c{i}", "gih_wr": 55.0 + i % 5, "gp_wr": 54.0 + i % 5, "alsa": 6.0 - i % 5} for i in range(25)}
        cards["gp"] = {"name": "gp", "gih_wr": None, "gp_wr": 57.0, "alsa": None}
        cards["early"] = {"name": "early", "gih_wr": None, "gp_wr": None, "alsa": 1.5}
        cards["late"] = {"name": "late", "gih_wr": None, "gp_wr": None, "alsa": 9.0}
        cards["none"] = {"name": "none", "gih_wr": None, "gp_wr": None, "alsa": None}
        d = with_estimates({"meta": {"baseline_wr": 55.0}, "cards": cards})
        c = d["cards"]
        self.assertEqual((c["gp"]["gih_wr"], c["gp"]["est"]), (58.0, "gp"))  # this set's GIH - GP offset is +1
        self.assertEqual(c["early"]["est"], "pick")
        self.assertGreater(c["early"]["gih_wr"], c["late"]["gih_wr"])  # taken earlier: estimated better
        self.assertIsNone(c["none"]["gih_wr"])
        self.assertNotIn("est", c["c1"])
        self.assertIsNone(cards["gp"]["gih_wr"])  # the input (the cache file's data) is left alone
        self.assertEqual((d["meta"]["rated"], d["meta"]["est_gp"], d["meta"]["est_pick"]), (25, 1, 2))

    def test_seventeen_uploaded(self):
        from mtgai import seventeen
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "seventeenlands.log"
            log.write_text("x,INFO,17Lands,Completed game: {'event_name': 'Ladder', 'match_id': 'a', 'on_play': False}\n"
                           "x,INFO,17Lands,Completed game: {'event_name': 'Ladder', 'match_id': 'a', 'on_play': False}\n"
                           "x,INFO,17Lands,Draft pick: {'x': 1}\n")
            (Path(td) / "seventeenlands.log.2026-11-29").write_text(
                "x,INFO,17Lands,Completed game: {'event_name': 'QuickDraft_TRK_20261119', 'match_id': 'b'}\n")
            old, seventeen.CLIENT_LOG = seventeen.CLIENT_LOG, log
            try:
                self.assertEqual(seventeen.uploaded(), {"limited": 1, "constructed": 1, "picks": 1})
            finally:
                seventeen.CLIENT_LOG = old

    def test_card_gap_adjusts_for_game_length(self):
        from mtgai.stats import Stats
        # "X" is only seen in long games, which this deck loses more often; within each length band it changes nothing
        games = [(0, True, set())] * 16 + [(0, False, set())] * 4 + [(0, True, {"X"})] * 4 + [(0, False, {"X"})] * 1 \
              + [(4, True, set())] * 2 + [(4, False, set())] * 3 + [(4, True, {"X"})] * 8 + [(4, False, {"X"})] * 12
        gap, z = Stats._adjusted_gap(games, "X")
        self.assertEqual(gap, 0.0)
        self.assertAlmostEqual(z, 0.0, places=2)
        bad = [(0, True, set())] * 20 + [(0, False, set())] * 5 + [(0, True, {"Y"})] * 5 + [(0, False, {"Y"})] * 20
        gap, z = Stats._adjusted_gap(bad, "Y")
        self.assertLess(gap, -50)
        self.assertLess(z, -2)
        self.assertEqual(Stats._adjusted_gap(bad[:3], "Y"), (None, None))
        self.assertEqual([Stats._length_bucket(t) for t in (4, 8, 12, 15, 30)], [0, 1, 2, 3, 4])

    def test_deck_version_history(self):
        from types import SimpleNamespace as NS
        from mtgai.decks import Decks
        from mtgai.store import Store
        with tempfile.TemporaryDirectory() as td:
            st = Store(Path(td) / "t.db")
            ins = lambda mid, cards, start, won: st.x(
                "insert into matches(match_id, deck_id, deck_cards, start, won) values(?,?,?,?,?)",
                (mid, "d", json.dumps(cards), start, won))
            ins("a", [1, 1, 2], "2026-11-01", 1); ins("b", [2, 1, 1], "2026-11-02", 0)
            ins("c", [1, 3, 3], "2026-11-03", 1); ins("x", [9], "2026-11-04", 1)
            st.x("update matches set deck_id='other' where match_id='x'")
            db = NS(card=lambda g: {"name": {1: "One", 2: "Two", 3: "Three"}.get(g, "?")})
            h = Decks(st, db, None, None, None).version_history("d")
            self.assertEqual(len(h), 2)  # a and b are the same list in a different order
            self.assertEqual((h[0]["w"], h[0]["l"], h[0]["added"], h[0]["removed"]), (1, 0, [("Three", 2)], [("One", 1), ("Two", 1)]))
            self.assertEqual((h[1]["w"], h[1]["l"], h[1]["first"], h[1]["last"]), (1, 1, "2026-11-01", "2026-11-02"))
            st.x("delete from matches where match_id='c'")
            self.assertEqual(Decks(st, db, None, None, None).version_history("d"), [])

    def test_saga_chapter_timing_in_prompt(self):
        from mtgai.prompts import _perm
        o = {"name": "Origin of Spider-Man", "cost": "{1}{W}", "type": "Enchantment — Saga", "counters": ["2 Lore"],
             "text": "Create a 2/1 Spider. / Put a +1/+1 counter on target creature. / Target creature gains double strike."}
        line = _perm(o)
        self.assertIn("chapters 1-2 done; chapter 3 (Target creature gains double strike.)", line)
        self.assertIn("on your next turn, NOT this turn", _perm(dict(o, _saga_when="on your next turn, NOT this turn")))
        self.assertIn("final chapter 3 done", _perm(dict(o, counters=["3 Lore"])))
        self.assertNotIn("chapter", _perm({"name": "Bear", "type": "Creature — Bear", "power": 2, "toughness": 2}))


    def test_playbook_relevant_lines(self):
        from mtgai.learning import relevant
        pb = ("PLAY:\n- Keep two-landers on the play. Leave white up for Rescue against Get Lost.\n"
              "DRAFT:\n- Take He's Dead, Jim early.\n"
              "DECKS:\n- In Superior Spider-Man, keep mill. Bait counters with Ardyn.\n"
              "- Mono-White Auras: save Ghosts for the blocker; use Feather to fly over.\n"
              "CHANGED: stuff")
        g = relevant(pb, "game", "your deck: Sultai | hand: Superior Spider-Man, Ardyn, the Usurper")
        self.assertIn("Keep two-landers on the play.", g)
        self.assertNotIn("Rescue", g)          # names nothing in this game
        self.assertIn("Superior Spider-Man", g)
        self.assertNotIn("Feather", g)
        self.assertNotIn("He's Dead", g)       # draft lessons stay out of games
        self.assertNotIn("CHANGED", g)
        self.assertIn("He's Dead, Jim", relevant(pb, "pick", "Draft pick"))

    def test_live_types_and_gained_abilities(self):
        from mtgai.games import Snapshotter
        sn = Snapshotter(_FakeTypesDB())
        o = {"instanceId": 1, "grpId": 5, "superTypes": ["SuperType_Legendary"], "cardTypes": ["CardType_Creature"],
             "subtypes": ["SubType_Ferengi", "SubType_Scout"], "controllerSeatId": 1,
             "uniqueAbilities": [{"grpId": 10}, {"grpId": 11}]}
        d = sn.obj(o, {}, 1)
        self.assertEqual(d["type"], "Legendary Creature — Ferengi Scout")  # printed: Ferengi Rogue
        self.assertIn("NOW ALSO: Whenever this creature attacks, scry 1.", d["text"])
        self.assertEqual(d["text"].count("If Nog is a Rogue"), 1)  # CARDNAME version of a printed ability isn't "gained"
        same = dict(o, subtypes=["SubType_Ferengi", "SubType_Rogue"], uniqueAbilities=[{"grpId": 10}])
        self.assertEqual(sn.obj(same, {}, 1)["type"], "Legendary Creature — Ferengi Rogue")
        self.assertEqual(sn.type_name("SubType_ElAurian"), "El-Aurian")


if __name__ == "__main__":
    unittest.main()
