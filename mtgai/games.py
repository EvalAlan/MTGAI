"""In-game state rebuilt from Player.log GRE messages: only what your client can see (never the
opponent's hidden hand or library). Produces a structured snapshot for the panel and the advisor."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from math import comb

from .cards import CardDB, is_removal, keywords, produces

PENDING = {
    "GREMessageType_ActionsAvailableReq": "choose an action",
    "GREMessageType_DeclareAttackersReq": "declare attackers",
    "GREMessageType_DeclareBlockersReq": "declare blockers",
    "GREMessageType_SelectTargetsReq": "choose targets",
    "GREMessageType_MulliganReq": "keep or mulligan",
    "GREMessageType_SelectNReq": "choose card(s)",
    "GREMessageType_GroupReq": "order/group cards (scry, surveil)",
    "GREMessageType_PayCostsReq": "pay costs",
    "GREMessageType_OptionalActionMessage": "optional action (yes/no)",
    "GREMessageType_ChooseStartingPlayerReq": "play or draw",
    "GREMessageType_AssignDamageReq": "assign combat damage",
    "GREMessageType_OrderReq": "order triggers/blockers",
    "GREMessageType_CastingTimeOptionsReq": "casting options (kicker/modes)",
    "GREMessageType_SelectReplacementReq": "choose a replacement effect",
    "GREMessageType_DistributionReq": "distribute damage/counters",
    "GREMessageType_NumericInputReq": "choose a number",
    "GREMessageType_SearchReq": "search library",
    "GREMessageType_IntermissionReq": "between games",
    "GREMessageType_SubmitDeckReq": "sideboarding",
}
PUBLIC = {"ZoneType_Battlefield", "ZoneType_Graveyard", "ZoneType_Exile", "ZoneType_Stack", "ZoneType_Revealed",
          "ZoneType_Command"}
# Zones a card of yours can be in other than the library. Limbo holds stale copies of moved cards; Revealed
# shows copies of cards that are also elsewhere.
IN_PLAY = {"ZoneType_Hand", "ZoneType_Battlefield", "ZoneType_Graveyard", "ZoneType_Exile", "ZoneType_Stack",
           "ZoneType_Command"}
MANA_LETTER = {"White": "W", "Blue": "U", "Black": "B", "Red": "R", "Green": "G", "Colorless": "C", "X": "X"}


def short(x: str | None) -> str:
    return (x or "").split("_", 1)[-1]


def cost_str(mc: list) -> str:
    out = ""
    for m in mc or []:
        if not m.get("color"):
            continue
        if m["color"] == ["ManaColor_Generic"]:
            out += "{%d}" % m.get("count", 0)
        else:
            out += ("{%s}" % "/".join(MANA_LETTER.get(short(c), "?") for c in m["color"])) * m.get("count", 1)
    return out


def pct(k: int, n: int, draws: int = 1) -> float:
    """Chance (%) of at least one of k copies in the next `draws` cards of an n-card library."""
    if n <= 0 or k <= 0:
        return 0.0
    if k >= n:  # the log's library count can lag cards exiled or milled from it
        return 100.0
    draws = min(draws, n)
    return round(100 * (1 - comb(n - k, draws) / comb(n, draws)), 1)


class Game:
    def __init__(self, match_id=None, game_no=None):
        self.match_id, self.game_no = match_id, game_no
        self.objects: dict[int, dict] = {}
        self.zones: dict[int, dict] = {}
        self.players: dict[int, dict] = {}
        self.turn: dict = {}
        self.annotations: dict[int, dict] = {}
        self.game_info: dict = {}
        self.state_id = 0
        self.pending: dict | None = None
        self.events: list[tuple[int, str, dict]] = []
        self.final = None
        self.opp_seen: dict[int, int] = {}  # grpId -> first turn seen
        # For advice tracking: who attacked/blocked each turn, as (controller seat, grpId), and hand sizes at turn 1.
        self.attacks: dict[int, set] = {}
        self.blocks: dict[int, set] = {}
        self.opening: dict[int, int] = {}
        self.casts: list[tuple[int, int, int]] = []  # (turn, controller seat, grpId), captured as they happen

    def apply(self, gs: dict) -> None:
        self.game_info.update(gs.get("gameInfo") or {})
        self.state_id = max(self.state_id, gs.get("gameStateId", 0))
        for p in gs.get("players", []):
            self.players[p["systemSeatNumber"]] = p
        ti = gs.get("turnInfo") or {}
        if "phase" in ti and "step" not in ti:
            self.turn.pop("step", None)  # diffs omit the step when the new phase has none
        self.turn.update(ti)
        for z in gs.get("zones", []):
            self.zones[z["zoneId"]] = z
        for o in gs.get("gameObjects", []):
            self.objects[o["instanceId"]] = o
        for i in gs.get("diffDeletedInstanceIds", []):
            self.objects.pop(i, None)
        for a in gs.get("persistentAnnotations", []):
            self.annotations[a["id"]] = a
        for i in gs.get("diffDeletedPersistentAnnotationIds", []):
            self.annotations.pop(i, None)
        t = self.turn.get("turnNumber", 0)
        for o in gs.get("gameObjects", []):
            if o.get("attackState") in ("AttackState_Attacking", "AttackState_Declared"):
                self.attacks.setdefault(t, set()).add((o.get("controllerSeatId"), o.get("grpId")))
            if o.get("blockState") in ("BlockState_Blocking", "BlockState_Declared"):
                self.blocks.setdefault(t, set()).add((o.get("controllerSeatId"), o.get("grpId")))
        if t >= 1 and not self.opening:
            hands = {z.get("ownerSeatId"): len(z.get("objectInstanceIds", [])) for z in self.zones.values()
                     if z.get("type") == "ZoneType_Hand"}
            if hands:
                self.opening = hands
        for a in gs.get("annotations", []):
            for kind in ("AnnotationType_ZoneTransfer", "AnnotationType_ModifiedLife"):
                if kind in a.get("type", []):
                    self.events.append((t, kind, a))
            if "AnnotationType_ZoneTransfer" in a.get("type", []):
                cat = next(((x.get("valueString") or [None])[0] for x in a.get("details", []) if x.get("key") == "category"), None)
                if cat in ("CastSpell", "PlayLand"):
                    for i in a.get("affectedIds", []):
                        o = self.objects.get(i)  # look it up now: a resolved spell gets a new id later
                        if o and o.get("grpId"):
                            self.casts.append((t, o.get("controllerSeatId", o.get("ownerSeatId")), o["grpId"]))


class GameTracker:
    def __init__(self):
        self.game: Game | None = None
        self.my_seat: int | None = None
        self.names: dict[int, str] = {}
        self.event_id: str | None = None
        self.match_over = False
        self.changed = False
        self.responded = 0  # bumps when you answer a request (ClientToGre)
        self.sideboard: dict | None = None  # Bo3: {match_id, next_game, deck, side} while sideboarding
        self.match_seen: dict[int, int] = {}  # opponent cards seen in earlier games of this match
        self.deck: list[int] = []  # your main deck for the current game (ConnectResp; Bo3 sideboarding updates it)

    def feed(self, head: str, obj) -> None:
        if not isinstance(obj, dict):
            return
        if "matchGameRoomStateChangedEvent" in obj:
            info = obj["matchGameRoomStateChangedEvent"].get("gameRoomInfo", {})
            cfg = info.get("gameRoomConfig", {})
            for p in cfg.get("reservedPlayers", []):
                self.names[p.get("systemSeatId")] = p.get("playerName", "")
                self.event_id = p.get("eventId") or self.event_id
            if info.get("finalMatchResult"):
                self.match_over = True
                if self.game:
                    self.game.final = info["finalMatchResult"]
            elif cfg.get("matchId"):
                self.match_over = False
            self.changed = True
            return
        if "clientToMatchServiceMessageType" in obj:
            pl = obj.get("payload")
            if isinstance(pl, dict) and (pl.get("submitDeckResp") or {}).get("deck"):
                self.deck = [int(x) for x in pl["submitDeckResp"]["deck"].get("deckCards") or []] or self.deck
            if isinstance(pl, dict) and pl.get("respId") is not None:
                self.responded += 1
                if self.game and self.game.pending and self.game.pending.get("msgId") == pl["respId"]:
                    self.game.pending = None
                self.changed = True
            return
        ev = obj.get("greToClientEvent")
        if not ev:
            return
        for m in ev.get("greToClientMessages", []):
            self._msg(m)
        self.changed = True

    def _msg(self, m: dict) -> None:
        t = m.get("type")
        seats = m.get("systemSeatIds") or []
        if t == "GREMessageType_SubmitDeckReq":
            d = (m.get("submitDeckReq") or {}).get("deck") or {}
            g = self.game
            self.sideboard = {"match_id": g.match_id if g else None, "next_game": (g.game_no or 1) + 1 if g else 2,
                              "deck": [int(x) for x in d.get("deckCards") or []],
                              "side": [int(x) for x in d.get("sideboardCards") or []], "msg_id": m.get("msgId")}
            self.deck = self.sideboard["deck"] or self.deck
            if g:
                self.match_seen.update({k: v for k, v in g.opp_seen.items() if k not in self.match_seen})
            self.changed = True
            return
        if t == "GREMessageType_ConnectResp":
            dm = (m.get("connectResp") or {}).get("deckMessage") or {}
            self.deck = [int(x) for x in dm.get("deckCards") or []]
            self.game = Game()
            self.my_seat = seats[0] if seats else self.my_seat
            self.match_over = False
            return
        if self.my_seat is None and len(seats) == 1:
            self.my_seat = seats[0]
        if t in ("GREMessageType_GameStateMessage", "GREMessageType_QueuedGameStateMessage"):
            gs = m.get("gameStateMessage") or {}
            gi = gs.get("gameInfo") or {}
            g = self.game
            if g is None or gs.get("type") == "GameStateType_Full" and gi.get("gameNumber") not in (None, g.game_no) \
                    or (gi.get("matchID") and g.match_id and gi["matchID"] != g.match_id):
                if g is not None and gi.get("matchID") and g.match_id == gi["matchID"]:
                    self.match_seen.update({k: v for k, v in g.opp_seen.items() if k not in self.match_seen})
                else:
                    self.match_seen = {}
                g = self.game = Game()
                self.sideboard = None
            if gi.get("matchID"):
                g.match_id, g.game_no = gi["matchID"], gi.get("gameNumber", g.game_no)
            if g.pending and gs.get("gameStateId", 0) > g.pending.get("gameStateId", 0):
                g.pending = None
            g.apply(gs)
            self._note_opp_cards(gs)
        elif t in PENDING and self.game is not None:
            self.game.pending = m

    def _note_opp_cards(self, gs: dict) -> None:
        g, me = self.game, self.my_seat
        ztype = {zid: z["type"] for zid, z in g.zones.items()}
        for o in gs.get("gameObjects", []):
            if o.get("grpId") and o.get("ownerSeatId") not in (None, me) and o.get("type") == "GameObjectType_Card" \
                    and ztype.get(o.get("zoneId")) in PUBLIC:
                g.opp_seen.setdefault(o["grpId"], g.turn.get("turnNumber", 0))


# ── snapshot ────────────────────────────────────────────────────────────────

class Snapshotter:
    def __init__(self, db: CardDB):
        self.db = db
        self._abil: dict[int, str] = {}
        self._counters: dict[int, str] | None = None
        self._types: dict[str, str] | None = None
        self._g: Game | None = None

    def type_name(self, gre: str) -> str:
        """'SubType_ElAurian' -> 'El-Aurian', from the card database's own names."""
        if self._types is None:
            rows = self.db.q("select l.Loc from Enums e join Localizations_enUS l on l.LocId=e.LocId "
                             "where e.Type in ('CardType','SuperType','SubType')")
            self._types = {re.sub(r"[^A-Za-z0-9]", "", r[0]).lower(): r[0] for r in rows if r[0]}
        bare = gre.split("_", 1)[-1]
        return self._types.get(re.sub(r"[^A-Za-z0-9]", "", bare).lower()) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", bare)

    @staticmethod
    def _printed(ability: str, text: str) -> bool:
        """Is this ability already in the printed text? Arena's ability text says CARDNAME where the card says
        "Nog" or "this creature"."""
        if ability in text:
            return True
        pat = r"\s*".join(re.escape(w).replace("CARDNAME", r".{1,40}?") for w in ability.split())
        return re.search(pat, text) is not None

    def live_type(self, o: dict, printed: str) -> str:
        """The card's types as they are now (Nog became a Scout, a land became a creature), not as printed."""
        if not o.get("cardTypes"):
            return printed
        main = [self.type_name(x) for x in (o.get("superTypes") or []) + o["cardTypes"]]
        sub = [self.type_name(x) for x in o.get("subtypes") or []]
        live = " ".join(main) + (" — " + " ".join(sub) if sub else "")
        words = lambda t: set(re.sub(r"[—-]", " ", t.replace("’", "'")).split())
        return printed if words(live) == words(printed) else live

    def ability_text(self, aid) -> str:
        aid = int(aid or 0)
        if aid not in self._abil:
            r = self.db.q("select TextId from Abilities where Id=?", (aid,)) if aid else []
            self._abil[aid] = self.db.loc(r[0][0]) if r else ""
        return self._abil[aid]

    def counter_names(self) -> dict[int, str]:
        if self._counters is None:
            rows = self.db.q("select e.Value, l.Loc from Enums e join Localizations_enUS l on l.LocId=e.LocId "
                             "where e.Type='CounterType'")
            self._counters = {int(v): n for v, n in rows}
        return self._counters

    def obj(self, o: dict, counters: dict[int, list[str]], me) -> dict:
        c = self.db.card(o.get("grpId") or 0)
        ab = [self.ability_text(a.get("grpId")) for a in o.get("uniqueAbilities", [])]
        kws = keywords({"text": " / ".join(a for a in ab if a)}) or c["keywords"]
        text = c["text"]
        land = "Land" in c["type"]
        gained = [a for a in dict.fromkeys(ab) if a and a != "Loyalty" and a not in kws
                  and not (land and a.startswith("{T}: Add")) and not self._printed(a, text)]
        if gained:  # abilities it has now that aren't printed on it (from an Aura, an upgrade, a copy effect)
            text = (text + " / " if text else "") + "NOW ALSO: " + " / ".join(gained)
        d = {"id": o["instanceId"], "grpId": o.get("grpId"), "name": c["name"], "cost": c["cost"],
             "type": self.live_type(o, c["type"]), "text": text, "mine": o.get("controllerSeatId") == me, "keywords": kws}
        if o.get("power") is not None or o.get("toughness") is not None:
            d["power"] = o.get("power", {}).get("value", 0)
            d["toughness"] = o.get("toughness", {}).get("value", 0)
        if o.get("loyalty"):
            d["loyalty"] = o["loyalty"].get("value")
        for k, flag in (("isTapped", "tapped"), ("hasSummoningSickness", "sick")):
            if o.get(k):
                d[flag] = True
        if o.get("damage"):
            d["damage"] = o["damage"]
        if o.get("attackState") in ("AttackState_Attacking", "AttackState_Declared"):
            d["attacking"] = True
            tgt = (o.get("attackInfo") or {}).get("targetId")
            if tgt is not None and self._g is not None:
                if tgt in self._g.players:
                    d["attacking_target"] = "you" if tgt == me else "opponent"
                elif tgt in self._g.objects:
                    d["attacking_target"] = self.db.card(self._g.objects[tgt].get("grpId"))["name"]
        if o.get("blockState") in ("BlockState_Blocking", "BlockState_Declared"):
            d["blocking"] = True
        if o.get("type") == "GameObjectType_Token":
            d["token"] = True
        if counters.get(o["instanceId"]):
            d["counters"] = counters[o["instanceId"]]
        if c.get("faces"):
            d["faces"] = [f"{f['name']} {f['cost']} {f['type']} :: {f['text']}" for f in c["faces"]]
        return d

    def snapshot(self, tr: GameTracker) -> dict | None:
        g, me = tr.game, tr.my_seat
        if g is None or not g.players or me is None:
            return None
        db = self.db
        self._g = g
        opp = next((s for s in g.players if s != me), None)
        cn = self.counter_names()
        counters: dict[int, list[str]] = defaultdict(list)
        for a in g.annotations.values():
            if "AnnotationType_Counter" in a.get("type", []):
                det = {x["key"]: (x.get("valueInt32") or [0])[0] for x in a.get("details", [])}
                for i in a.get("affectedIds", []):
                    counters[i].append(f"{det.get('count', '?')} {cn.get(det.get('counter_type'), 'counter')}")
        zones = defaultdict(list)
        for z in g.zones.values():
            for iid in z.get("objectInstanceIds", []):
                zones[(z["type"], z.get("ownerSeatId"))].append(g.objects.get(iid) or {"instanceId": iid})
        n = lambda zt, seat: len(zones[(zt, seat)])

        bf = [o for o in zones[("ZoneType_Battlefield", None)] if o.get("grpId")
              and o.get("type") != "GameObjectType_Ability"]
        sides = {}
        for who, seat in (("me", me), ("opp", opp)):
            mine = [o for o in bf if o.get("controllerSeatId") == seat]
            is_land = lambda o: "CardType_Land" in o.get("cardTypes", []) and "CardType_Creature" not in o.get("cardTypes", [])
            lands = [o for o in mine if is_land(o)]
            untapped = [o for o in lands if not o.get("isTapped")]
            colors = "".join(sorted({ch for o in untapped for ch in produces(db.card(o["grpId"]))},
                                    key="WUBRGC".index))
            p = g.players.get(seat, {})
            sides[who] = {
                "seat": seat, "name": tr.names.get(seat, ""), "life": p.get("lifeTotal"),
                "hand": n("ZoneType_Hand", seat), "library": n("ZoneType_Library", seat),
                "graveyard_n": n("ZoneType_Graveyard", seat),
                "lands": dict(Counter(db.card(o["grpId"])["name"] + (" (tapped)" if o.get("isTapped") else "")
                                      for o in lands)),
                "lands_total": len(lands), "open_mana": len(untapped), "open_colors": colors,
                "permanents": sorted((self.obj(o, counters, me) for o in mine if not is_land(o)),
                                     key=lambda d: "power" not in d),
                "graveyard": [db.card(o["grpId"])["name"] for o in zones[("ZoneType_Graveyard", seat)] if o.get("grpId")],
                # Creature cards in this graveyard with stats and text: copy, reanimate and "any graveyard" cards use them.
                "graveyard_creatures": [self.obj(o, {}, me) for o in zones[("ZoneType_Graveyard", seat)]
                                        if o.get("grpId") and "Creature" in db.card(o["grpId"])["type"]],
                "exile": [db.card(o["grpId"])["name"] for o in zones[("ZoneType_Exile", seat)] + zones[("ZoneType_Exile", None)]
                          if o.get("grpId") and o.get("ownerSeatId") == seat],
                "command": [db.card(o["grpId"])["name"] for o in zones[("ZoneType_Command", seat)] + zones[("ZoneType_Command", None)]
                            if o.get("grpId") and o.get("ownerSeatId") == seat and o.get("type") == "GameObjectType_Card"],
            }
        hand = [self.obj(o, counters, me) for o in zones[("ZoneType_Hand", me)] if o.get("grpId")]
        stack = []
        for o in zones[("ZoneType_Stack", None)]:
            who = "me" if o.get("controllerSeatId") == me else "opp"
            if o.get("type") == "GameObjectType_Ability":
                src = db.card(o.get("objectSourceGrpId") or 0)
                stack.append({"who": who, "name": f"ability of {src['name']}", "text": self.ability_text(o.get("grpId"))})
            elif o.get("grpId"):
                stack.append({"who": who, **self.obj(o, counters, me)})
        revealed = [db.card(o["grpId"])["name"] for o in zones[("ZoneType_Revealed", opp)] if o.get("grpId")]

        t, gi = g.turn, g.game_info
        final = g.final or None
        over = bool(final) or "GameOver" in gi.get("stage", "")
        snap = {
            "kind": "game", "match_id": g.match_id, "game_no": g.game_no, "state_id": g.state_id,
            "event": tr.event_id, "format": short(gi.get("superFormat")), "over": over,
            "turn": t.get("turnNumber", 0), "active": "me" if t.get("activePlayer") == me else "opp",
            "phase": short(t.get("phase")), "step": short(t.get("step")),
            "priority": "me" if t.get("priorityPlayer") == me else "opp",
            "me": sides["me"], "opp": sides["opp"], "hand": hand, "stack": stack, "revealed": revealed,
            "opp_seen": [db.card(x)["name"] for x in g.opp_seen if "Land" not in db.card(x)["type"]],
            "history": self.history(g, me)[-30:],
            "full_history": self.history(g, me) if over else None,
            "opp_seen_match": [db.card(x)["name"] for x in tr.match_seen if "Land" not in db.card(x)["type"]],
            "pending": None if over else self.pending(g, tr, counters),
            "library": self.library(tr, g, me, sides["me"]["library"]),
        }
        results = (final or {}).get("resultList") or gi.get("results") or []
        if over:
            snap["actions"] = self.actions(g, me, results)
        if results:
            snap["result"] = [f"{short(r.get('scope'))}: {'you won' if r.get('winningTeamId') == g.players.get(me, {}).get('teamId') else 'you lost'}"
                              for r in results]
        return snap

    def actions(self, g: Game, me, results: list) -> dict:
        """What you did each turn, for advice tracking: casts and land plays, attackers, blockers, opening hand."""
        name = lambda grp: self.db.card(grp)["name"]
        casts: dict[str, list[str]] = {}
        for turn, seat, grp in g.casts:
            if seat == me:
                casts.setdefault(str(turn), []).append(name(grp))
        per = lambda d: {str(t): sorted({name(grp) for seat, grp in v if seat == me and grp}) for t, v in d.items()}
        return {"casts": casts, "attacks": per(g.attacks), "blocks": per(g.blocks), "opening": g.opening.get(me),
                "conceded": any(short(r.get("reason")) == "Concede" and r.get("winningTeamId") != g.players.get(me, {}).get("teamId")
                                for r in results)}

    def library(self, tr: GameTracker, g: Game, me, size: int) -> dict | None:
        """Your deck minus every card of yours outside the library: what's left to draw, and the odds."""
        if not tr.deck:
            return None
        db = self.db
        deck, front, info = Counter(), {}, {}
        for gid in tr.deck:
            c = db.card(gid)
            deck[c["name"]] += 1
            info.setdefault(c["name"], c)
            for f in [c] + (c.get("faces") or []):
                front.setdefault(f["name"], c["name"])
        out = Counter()
        for z in g.zones.values():
            if z["type"] not in IN_PLAY:
                continue
            for iid in z.get("objectInstanceIds", []):
                o = g.objects.get(iid) or {}
                if o.get("ownerSeatId") == me and o.get("type") == "GameObjectType_Card" and o.get("grpId"):
                    nm = front.get(db.card(o["grpId"])["name"])
                    if nm:
                        out[nm] += 1
        left = {nm: k - out[nm] for nm, k in deck.items() if k > out[nm]}
        n = size or sum(left.values())
        kind = lambda c: ("Land" if "Land" in c["type"] and "Creature" not in c["type"] else
                          "Creature" if "Creature" in c["type"] else
                          "Instant/Sorcery" if "Instant" in c["type"] or "Sorcery" in c["type"] else "Other")
        cards = sorted(({"name": nm, "id": info[nm]["id"], "n": k, "kind": kind(info[nm]), "cmc": info[nm]["cmc"],
                         "next": pct(k, n), "two": pct(k, n, 2), "removal": is_removal(info[nm])} for nm, k in left.items()),
                       key=lambda c: (c["kind"] == "Land", -c["n"], c["cmc"], c["name"]))
        groups = []
        for k in ("Land", "Creature", "Instant/Sorcery", "Other"):
            m = sum(c["n"] for c in cards if c["kind"] == k)
            if m:
                groups.append({"kind": k, "n": m, "next": pct(m, n), "two": pct(m, n, 2)})
        rm = sum(c["n"] for c in cards if c["removal"])
        answers = {"n": rm, "next": pct(rm, n), "two": pct(rm, n, 2), "names": [c["name"] for c in cards if c["removal"]],
                   "deck": sum(k for nm, k in deck.items() if is_removal(info[nm]))}
        return {"size": size, "tracked": sum(left.values()), "deck_size": len(tr.deck), "cards": cards, "groups": groups,
                "answers": answers}

    def pending(self, g: Game, tr: GameTracker, counters) -> dict | None:
        p = g.pending
        if not p:
            return None
        db, me = self.db, tr.my_seat
        def name(i):
            o = g.objects.get(i)
            if not o or not o.get("grpId"):
                return f"#{i}"
            if o.get("type") == "GameObjectType_Ability":
                return f"ability of {db.card(o.get('objectSourceGrpId') or 0)['name']} ({self.ability_text(o['grpId'])})"
            return db.card(o["grpId"])["name"]
        def gid(i):
            o = g.objects.get(i) or {}
            return o.get("grpId") if o.get("type") == "GameObjectType_Card" else None
        out = {"type": short(p["type"]), "label": PENDING.get(p["type"], short(p["type"])), "options": [],
               "state_id": p.get("gameStateId"), "msg_id": p.get("msgId")}
        t = p["type"]
        if t == "GREMessageType_ActionsAvailableReq":
            for a in p.get("actionsAvailableReq", {}).get("actions", []):
                at = short(a.get("actionType"))
                if at in ("Pass", "Activate_Mana", "FloatMana"):
                    continue
                nm = db.card(a["grpId"])["name"] if a.get("grpId") else ""
                if at == "Activate" and a.get("abilityGrpId"):
                    nm += f": {self.ability_text(a['abilityGrpId'])}"
                cost = cost_str(a.get("manaCost"))
                # Arena attaches an autoTapSolution only when you can pay the cost right now.
                ok = bool(a.get("autoTapSolution")) or not cost or at == "Play"
                out["options"].append({"action": at, "name": nm, "cost": cost, "id": a.get("instanceId"),
                                       "affordable": ok, "grpId": a.get("grpId")})
        elif t == "GREMessageType_DeclareAttackersReq":
            req = p.get("declareAttackersReq", {})
            ids = [x.get("attackerInstanceId") for x in (req.get("qualifiedAttackers") or req.get("attackers") or [])]
            out["attackers"] = ids
            out["options"] = [{"name": name(i), "id": i, "grpId": gid(i)} for i in ids]
        elif t == "GREMessageType_DeclareBlockersReq":
            req = p.get("declareBlockersReq", {})
            out["blocks"] = []
            for b in req.get("blockers", []):
                out["blocks"].append({"blocker": b.get("blockerInstanceId"), "attackers": b.get("attackerInstanceIds", [])})
                out["options"].append({"name": f"{name(b.get('blockerInstanceId'))} can block "
                                               + ", ".join(name(x) for x in b.get("attackerInstanceIds", []))})
        elif t == "GREMessageType_SelectTargetsReq":
            req = p.get("selectTargetsReq", {})
            out["source"] = name(req.get("sourceId")) if req.get("sourceId") else ""
            out["source_id"] = req.get("sourceId")
            out["source_grp"] = gid(req.get("sourceId"))
            for tg in req.get("targets", []):
                for x in tg.get("targets", []):
                    i = x.get("targetInstanceId")
                    if i in g.objects:
                        o = g.objects[i]
                        own = "yours" if o.get("controllerSeatId") == me else "opponent's"
                        out["options"].append({"name": f"{name(i)} ({own})", "id": i, "grpId": gid(i)})
                    elif x.get("targetPlayerSystemSeatId"):
                        out["options"].append({"name": "you" if x["targetPlayerSystemSeatId"] == me else "opponent"})
        elif t == "GREMessageType_MulliganReq":
            prm = {x.get("parameterName"): x.get("numberValue") for x in p.get("prompt", {}).get("parameters", [])}
            out["mulligan_count"] = 7 - int(prm.get("NumberOfCards") or 7) if prm.get("NumberOfCards") else \
                p.get("mulliganReq", {}).get("mulliganCount", 0)
        elif t == "GREMessageType_GroupReq":
            req = p.get("groupReq", {})
            out["context"] = short(req.get("context"))
            out["options"] = [{"name": name(i), "id": i, "grpId": gid(i)} for i in req.get("instanceIds", [])]
        elif t == "GREMessageType_SelectNReq":
            req = p.get("selectNReq", {})
            out["context"] = short(req.get("context"))
            out["source"] = name(req.get("sourceId")) if req.get("sourceId") else ""
            out["pick"] = f"{req.get('minSel', 1)}-{req.get('maxSel', 1)}"
            out["options"] = [{"name": name(i) if req.get("idType") == "IdType_InstanceId" else str(i), "id": i,
                               "grpId": gid(i) if req.get("idType") == "IdType_InstanceId" else None}
                              for i in req.get("ids", [])]
            if req.get("idType") == "IdType_InstanceId":
                # Say whose graveyard each choice is in, so "any graveyard" picks (copy, reanimate) weigh both sides.
                yard = {i: z.get("ownerSeatId") for z in g.zones.values() if z.get("type") == "ZoneType_Graveyard"
                        for i in z.get("objectInstanceIds", [])}
                for o in out["options"]:
                    if o["id"] in yard:
                        o["name"] += " (your graveyard)" if yard[o["id"]] == me else " (opponent's graveyard)"
        elif t == "GREMessageType_SearchReq":
            # Library search (tutors): itemsSought are the cards you may find; list each name once.
            req = p.get("searchReq", {})
            out["context"] = "Search"
            out["source"] = name(req.get("sourceId")) if req.get("sourceId") else ""
            out["source_id"] = req.get("sourceId")
            out["pick"] = f"0-{req.get('maxFind', 1)}"
            seen = set()
            for i in req.get("itemsSought") or req.get("itemsToSearch") or []:
                nm = name(i)
                if nm not in seen and not nm.startswith("#"):
                    seen.add(nm)
                    out["options"].append({"name": nm, "id": i, "grpId": gid(i)})
        return out

    def history(self, g: Game, me) -> list[str]:
        lines = []
        for turn, kind, a in g.events:
            det = {x["key"]: (x.get("valueInt32") or x.get("valueString") or [None])[0] for x in a.get("details", [])}
            if kind == "AnnotationType_ZoneTransfer":
                cat = det.get("category")
                if cat in (None, "Draw"):
                    continue
                for i in a.get("affectedIds", []):
                    o = g.objects.get(i)
                    if o and o.get("grpId"):
                        who = "you" if o.get("controllerSeatId", o.get("ownerSeatId")) == me else "opp"
                        lines.append(f"T{turn} {who}: {cat} {self.db.card(o['grpId'])['name']}")
            elif kind == "AnnotationType_ModifiedLife":
                for i in a.get("affectedIds", []):
                    if isinstance(det.get("life"), int):
                        lines.append(f"T{turn} life {'you' if i == me else 'opp'} {det['life']:+}")
        return lines
