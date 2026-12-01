"""Turns Player.log entries into history: matches and games (result, play/draw, mulligans, cards
seen on both sides), decks and their versions, events entered with entry fees and prizes, inventory
(gold, gems, wildcards, vault, packs) over time, rank, quests, daily/weekly win rewards and formats.

The same recorder reads the live log, older logs and Scry 2's raw archive, and every write is
idempotent, so the sources can overlap."""
from __future__ import annotations

import hashlib
import re
import time
from collections import Counter

from .logtail import unwrap
from .store import Store, jdump, jload, now_iso

API_RE = re.compile(r"(?:<==|==>)\s*([A-Za-z_][A-Za-z0-9_]*)")
US_TS = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4}) (\d{1,2}):(\d{2}):(\d{2})(?:\s*([AP]M))?")
ISO_TS = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})")
PUBLIC = {"ZoneType_Battlefield", "ZoneType_Graveyard", "ZoneType_Exile", "ZoneType_Stack", "ZoneType_Revealed",
          "ZoneType_Command"}
TICKS_EPOCH = 621355968000000000


def api_name(head: str) -> str | None:
    m = API_RE.search(head or "")
    return re.sub(r"V\d+$", "", m.group(1)) if m else None


def head_ts(head: str) -> str | None:
    """Arena writes UTC times in the entry header (Wine runs it on UTC)."""
    m = ISO_TS.search(head or "")
    if m:
        return f"{m.group(1)}T{m.group(2)}Z"
    m = US_TS.search(head or "")
    if m:
        mo, d, y, h, mi, s, ap = m.groups()
        h = int(h)
        if ap == "PM" and h < 12:
            h += 12
        elif ap == "AM" and h == 12:
            h = 0
        return f"{y}-{int(mo):02d}-{int(d):02d}T{h:02d}:{mi}:{s}Z"
    return None


def ticks_ts(v) -> str | None:
    """Entry timestamps: Unix milliseconds (GRE messages) or .NET ticks (others), both UTC."""
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    t = v / 1000 if 1e12 < v < 1e13 else (v - TICKS_EPOCH) / 1e7
    if not 1.4e9 < t < 4e9:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def short(x) -> str:
    return (x or "").split("_", 1)[-1]


def card_list(entries) -> list[int]:
    """[{cardId, quantity}] -> flat list of grpIds."""
    out = []
    for e in entries or []:
        if isinstance(e, dict):
            out += [int(e.get("cardId") or e.get("grpId") or 0)] * int(e.get("quantity", 1))
        elif isinstance(e, int):
            out.append(e)
    return [x for x in out if x]


def deck_hash(main, side) -> str:
    return hashlib.sha1(jdump([sorted(main), sorted(side)]).encode()).hexdigest()[:16]


def attrs(summary: dict) -> dict:
    out = {}
    for a in summary.get("Attributes") or []:
        v = a.get("value")
        if isinstance(v, str) and v.startswith('"') and v.endswith('"'):
            v = v[1:-1]
        out[a.get("name")] = v
    return out


# Zone-transfer categories worth showing in a game's timeline, by the verb shown for them.
TIMELINE_KINDS = {"CastSpell": "cast", "PlayLand": "land", "Destroy": "destroyed", "SBA_Damage": "died",
                  "SBA_Deathtouch": "died", "SBA_ZeroToughness": "died", "SBA_ZeroLoyalty": "died",
                  "Sacrifice": "sacrificed", "Exile": "exiled", "Countered": "countered", "Discard": "discarded",
                  "Return": "returned", "Put": "moved", "Mill": "milled", "Conjure": "conjured"}
LOG_MAX = 600


class Game:
    def __init__(self, no):
        self.no = no
        self.on_play = None
        self.mull_msgs: set = set()
        self.turns = 0
        self.won = None
        self.opp_cards: Counter = Counter()
        self.my_cards: Counter = Counter()
        self.seen_inst: set = set()
        self.start = None
        self.end = None
        # Timeline for the match detail view: what each side cast, played, attacked with and lost, turn by turn,
        # and life totals. Names are resolved later from grpIds; instances are mapped as they appear, because
        # Arena deletes objects soon after they change zones.
        self.objs: dict[int, tuple] = {}     # instanceId -> (grpId, controller seat)
        self.log: list[list] = []            # [turn, seat, kind, grpId]
        self.life: dict[int, list] = {}      # seat -> [[turn, life], ...]
        self.attacked: set = set()           # (instanceId, turn)
        self.hand_ids: list | None = None   # your hand's instances, latest seen
        self.opening: list | None = None    # grpIds of the hand you kept (your hand when turn 1 starts)


class Match:
    def __init__(self, mid, ts):
        self.id = mid
        self.start = ts
        self.end = None
        self.event = None
        self.format = None
        self.names: dict = {}
        self.teams: dict = {}
        self.games: dict[int, Game] = {}
        self.won = None
        self.reason = None
        self.deck = None  # (deck_id, name, main, side)
        self.zones: dict = {}
        self.cur = None


class Recorder:
    def __init__(self, store: Store):
        self.s = store
        self.ts: str | None = None
        self.live = False
        self.m: Match | None = None
        self.my_seat = None
        self.conn_deck = None  # deck from the last ConnectResp (before its match id is known)
        self.event_deck: dict = {}
        self.pending_join: dict = {}
        self.changed = set()  # which areas changed since the panel last looked
        self.on_match_end = None  # callback(match_id)

    # ── entry point ─────────────────────────────────────────────────────────
    def feed(self, head: str, obj, ts: str | None = None) -> None:
        # The entry's own timestamp wins: Scry 2 stores some match events in local time.
        ts = (ticks_ts(obj.get("timestamp")) if isinstance(obj, dict) else None) or ts or head_ts(head)
        if ts:
            self.ts = ts
        elif self.live or not self.ts:
            self.ts = now_iso()
        if not isinstance(obj, dict):
            return
        if "greToClientEvent" in obj or "matchGameRoomStateChangedEvent" in obj:
            self._match_entry(obj)
            return
        if "clientToMatchServiceMessageType" in obj:
            return
        if "authenticateResponse" in obj:
            name = (obj["authenticateResponse"] or {}).get("screenName")
            if name:
                self.s.put("screen_name", name, self.ts)
            return
        name = api_name(head)
        u = unwrap(obj)
        if not isinstance(u, dict):
            return
        inv = u.get("InventoryInfo")
        if isinstance(inv, dict):
            self._inventory(inv)
        fn = getattr(self, f"_on_{name}", None) if name else None
        if fn:
            fn(u)

    # ── account / economy ───────────────────────────────────────────────────
    def _inventory(self, inv: dict) -> None:
        row = (inv.get("Gold"), inv.get("Gems"), inv.get("WildCardCommons"), inv.get("WildCardUnCommons"),
               inv.get("WildCardRares"), inv.get("WildCardMythics"),
               (inv.get("TotalVaultProgress") or 0) / 10.0, inv.get("WcTrackPosition", inv.get("wcTrackPosition")))
        if row[0] is None:
            return
        tokens = jdump(inv.get("CustomTokens") or {})
        boosters = jdump([{"set": b.get("SetCode"), "collation": b.get("CollationId"), "count": b.get("Count")}
                          for b in inv.get("Boosters") or []])
        prev = self.s.one("select gold, gems, wc_c, wc_u, wc_r, wc_m, vault, wc_track, tokens, boosters from inventory "
                          "where ts<=? order by ts desc, id desc limit 1", (self.ts,))
        if not prev or tuple(prev) != row + (tokens, boosters):
            self.s.x("insert into inventory(ts, gold, gems, wc_c, wc_u, wc_r, wc_m, vault, wc_track, tokens, boosters) "
                     "values(?,?,?,?,?,?,?,?,?,?,?)", (self.ts, *row, tokens, boosters))
            self.changed.add("economy")
        for c in inv.get("Changes") or []:
            gold, gems = c.get("InventoryGold") or 0, c.get("InventoryGems") or 0
            b = [{"set": x.get("SetCode"), "count": x.get("Count")} for x in c.get("Boosters") or []]
            tok = c.get("InventoryCustomTokens") or {}
            cards = c.get("GrantedCards") or c.get("CardsAdded") or []
            if not (gold or gems or b or tok or cards):
                continue
            self.s.x("insert or ignore into transactions(ts, source, source_id, gold, gems, boosters, tokens, cards) "
                     "values(?,?,?,?,?,?,?,?)", (self.ts, c.get("Source"), c.get("SourceId"), gold, gems, jdump(b),
                                                 jdump(tok), jdump(cards)))
            sid = c.get("SourceId")
            if c.get("Source") == "EventPayEntry" and sid:
                cur = "Gems" if gems else "Gold" if gold else "Token"
                self.s.x("insert into courses(course_id, entry_currency, entry_fee, joined) values(?,?,?,?) "
                         "on conflict(course_id) do update set entry_currency=excluded.entry_currency, "
                         "entry_fee=excluded.entry_fee, joined=coalesce(courses.joined, excluded.joined)",
                         (sid, cur, -(gems or gold), self.ts))
            elif c.get("Source") == "EventReward" and sid:
                self.s.x("insert into courses(course_id, prize_gems, prize_gold, prize_boosters, claimed) "
                         "values(?,?,?,?,?) on conflict(course_id) do update set prize_gems=excluded.prize_gems, "
                         "prize_gold=excluded.prize_gold, prize_boosters=excluded.prize_boosters, "
                         "claimed=excluded.claimed", (sid, gems, gold, jdump(b), self.ts))
            self.changed.add("economy")

    def _on_StartHook(self, u: dict) -> None:
        decks = u.get("DecksInternal") or u.get("Decks") or {}
        summaries = u.get("DeckSummaries") or u.get("DeckSummariesV2") or []
        ids = set()
        for sm in summaries:
            did = sm.get("DeckId") or sm.get("DeckIdInternal")
            if not did:
                continue
            ids.add(did)
            self._deck(sm, decks.get(did))
        if ids and len(ids) == len(summaries):
            marks = ",".join("?" * len(ids))
            self.s.x(f"update decks set deleted=1 where deck_id not in ({marks}) and coalesce(updated,'')<=?",
                     (*ids, self.ts))
            self.s.x(f"update decks set deleted=0 where deck_id in ({marks})", tuple(ids))
        pr = u.get("ClientPeriodicRewards")
        if isinstance(pr, dict):
            self._periodic({"daily_seq": pr.get("DailyRewardSequenceId"),
                            "daily_reset": pr.get("DailyRewardResetTimestampInternal"),
                            "weekly_seq": pr.get("WeeklyRewardSequenceId"),
                            "weekly_reset": pr.get("WeeklyRewardResetTimestampInternal"),
                            "daily": pr.get("DailyRewardChestDescriptions"),
                            "weekly": pr.get("WeeklyRewardChestDescriptions")})
        self.changed.add("decks")

    def _deck(self, summary: dict, deck: dict | None) -> None:
        did = summary.get("DeckId") or summary.get("DeckIdInternal")
        if not did:
            return
        a = attrs(summary)
        old = self.s.one("select updated from decks where deck_id=?", (did,))
        if old and old[0] and old[0] > self.ts:
            return  # an older log; keep the newer copy
        args = {"name": summary.get("Name"), "format": a.get("Format"), "tile": summary.get("DeckTileId"),
                "last_played": a.get("LastPlayed")}
        if deck:
            main, side = card_list(deck.get("MainDeck")), card_list(deck.get("Sideboard"))
            cmd = card_list(deck.get("CommandZone")) + card_list(deck.get("Companions"))
            args.update(main=jdump(main), side=jdump(side), command=jdump(cmd))
            self.s.x("insert or ignore into deck_versions(deck_id, ts, hash, main, side) values(?,?,?,?,?)",
                     (did, self.ts, deck_hash(main, side), jdump(main), jdump(side)))
        cols = ", ".join(args)
        upd = ", ".join(f"{k}=coalesce(excluded.{k}, decks.{k})" for k in args)
        self.s.x(f"insert into decks(deck_id, {cols}, updated, deleted) values(?, {', '.join('?' * len(args))}, ?, 0) "
                 f"on conflict(deck_id) do update set {upd}, updated=excluded.updated, deleted=0",
                 (did, *args.values(), self.ts))
        self.changed.add("decks")

    def _on_DeckUpsertDeck(self, u: dict) -> None:
        if isinstance(u.get("Summary"), dict):
            self._deck(u["Summary"], u.get("Deck"))
        elif u.get("DeckId"):
            self._deck(u, None)

    def _on_DeckDeleteDeck(self, u: dict) -> None:
        if u.get("DeckId"):
            self.s.x("update decks set deleted=1 where deck_id=?", (u["DeckId"],))
            self.changed.add("decks")

    def _on_EventSetDeck(self, u: dict) -> None:
        sm, deck = u.get("Summary") or {}, u.get("Deck") or {}
        ev = u.get("EventName")
        if not ev:
            return
        main, side = card_list(deck.get("MainDeck")), card_list(deck.get("Sideboard"))
        did = sm.get("DeckId")
        self.event_deck[ev] = (did, sm.get("Name"), main, side)
        if did and main:
            self._deck(sm, deck)

    def _course(self, c: dict) -> None:
        cid = c.get("CourseId")
        if not cid:
            return
        ev = c.get("InternalEventName")
        dsum, deck = c.get("CourseDeckSummary") or {}, c.get("CourseDeck") or {}
        pool = c.get("CardPool") or []
        main, side = card_list(deck.get("MainDeck")), card_list(deck.get("Sideboard"))
        old = self.s.one("select updated from courses where course_id=?", (cid,))
        if old and old[0] and old[0] > self.ts:
            return
        self.s.x("insert into courses(course_id, event, module, wins, losses, deck_id, deck_name, deck_main, deck_side, "
                 "pool, joined, updated) values(?,?,?,?,?,?,?,?,?,?,?,?) on conflict(course_id) do update set "
                 "event=excluded.event, module=excluded.module, wins=excluded.wins, losses=excluded.losses, "
                 "deck_id=coalesce(excluded.deck_id, courses.deck_id), deck_name=coalesce(excluded.deck_name, "
                 "courses.deck_name), deck_main=case when excluded.deck_main='[]' then courses.deck_main else "
                 "excluded.deck_main end, deck_side=case when excluded.deck_main='[]' then courses.deck_side else "
                 "excluded.deck_side end, pool=case when excluded.pool='[]' then courses.pool else excluded.pool end, "
                 "joined=coalesce(courses.joined, excluded.joined), updated=excluded.updated",
                 (cid, ev, c.get("CurrentModule"), c.get("CurrentWins", 0), c.get("CurrentLosses", 0),
                  dsum.get("DeckId"), dsum.get("Name"), jdump(main), jdump(side), jdump([int(x) for x in pool]),
                  self.ts, self.ts))
        pj = self.pending_join.pop(ev, None)
        if pj and pj[1]:
            self.s.x("update courses set entry_currency=?, entry_fee=? where course_id=? and entry_fee is null",
                     (pj[0], pj[1], cid))
        self.changed.add("events")

    def _on_EventGetCourses(self, u: dict) -> None:
        for c in u.get("Courses") or []:
            self._course(c)

    def _on_EventJoin(self, u: dict) -> None:
        if "EntryCurrencyType" in u:
            self.pending_join[u.get("EventName")] = (u.get("EntryCurrencyType"), u.get("EntryCurrencyPaid") or 0)
        if isinstance(u.get("Course"), dict):
            self._course(u["Course"])

    def _on_EventClaimPrize(self, u: dict) -> None:
        if isinstance(u.get("Course"), dict):
            self._course(u["Course"])

    def _on_EventResign(self, u: dict) -> None:
        if isinstance(u.get("Course"), dict):
            self._course(u["Course"])

    def _on_EventGetCourse(self, u: dict) -> None:
        if isinstance(u.get("Course"), dict):
            self._course(u["Course"])
        elif u.get("CourseId"):
            self._course(u)

    def _on_QuestGetQuests(self, u: dict) -> None:
        if "quests" in u:
            self.s.put("quests", {"quests": u.get("quests") or [], "can_swap": u.get("canSwap")}, self.ts)
            self.changed.add("economy")

    def _periodic(self, p: dict) -> None:
        old = self.s.get_ts("periodic")
        if old and old > self.ts:
            return
        self.s.put("periodic", p, self.ts)
        self.changed.add("economy")

    def _on_PeriodicRewardsGetStatus(self, u: dict) -> None:
        if "_dailyRewardSequenceId" in u:
            self._periodic({"daily_seq": u.get("_dailyRewardSequenceId"), "daily_reset": u.get("_dailyRewardResetTimestamp"),
                            "weekly_seq": u.get("_weeklyRewardSequenceId"),
                            "weekly_reset": u.get("_weeklyRewardResetTimestamp"),
                            "daily": u.get("_dailyRewardChestDescriptions"),
                            "weekly": u.get("_weeklyRewardChestDescriptions")})

    def _on_GraphGetGraphState(self, u: dict) -> None:
        """The set-mastery graph (BattlePass_<SET>): levels completed and whether the premium pass is owned.
        The XP within a level isn't logged; the memory reader supplies it."""
        ns = u.get("NodeStates")
        if not isinstance(ns, dict) or "LevelTrack_Level_1" not in ns:
            return
        done = [int(m.group(1)) for k, v in ns.items() if (m := re.fullmatch(r"LevelTrack_Level_(\d+)", k))
                and isinstance(v, dict) and v.get("Status") == "Completed"]
        tiers = set()
        for k, v in ns.items():
            if k.endswith("_Reward") and isinstance(v, dict):
                tiers.update((v.get("TierRewardNodeState") or {}).get("CurrentTiers") or [])
        val = {"level": max(done, default=0) + 1, "premium": "premium" in tiers}
        if val != self.s.get("mastery_log"):
            self.s.put("mastery_log", val, self.ts)
            self.changed.add("economy")

    def _on_RankGetCombinedRankInfo(self, u: dict) -> None:
        if "constructedSeasonOrdinal" not in u and "limitedSeasonOrdinal" not in u:
            return
        row = (u.get("constructedSeasonOrdinal") or u.get("limitedSeasonOrdinal"),
               u.get("constructedClass") or "Bronze", u.get("constructedLevel"), u.get("constructedStep", 0),
               u.get("constructedMatchesWon", 0), u.get("constructedMatchesLost", 0),
               u.get("limitedClass") or "Bronze", u.get("limitedLevel"), u.get("limitedStep", 0),
               u.get("limitedMatchesWon", 0), u.get("limitedMatchesLost", 0),
               u.get("constructedPercentile"), u.get("limitedPercentile"))
        prev = self.s.one("select season, c_class, c_level, c_step, c_won, c_lost, l_class, l_level, l_step, l_won, "
                          "l_lost, c_pct, l_pct from ranks where ts<=? order by ts desc, id desc limit 1", (self.ts,))
        if not prev or tuple(prev) != row:
            self.s.x("insert into ranks(ts, season, c_class, c_level, c_step, c_won, c_lost, l_class, l_level, l_step, "
                     "l_won, l_lost, c_pct, l_pct) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (self.ts, *row))
            self.changed.add("rank")

    def _on_RankGetSeasonAndRankDetails(self, u: dict) -> None:
        cs = u.get("currentSeason")
        if isinstance(cs, dict):
            self.s.put("season", {"ordinal": cs.get("seasonOrdinal"), "start": cs.get("seasonStartTime"),
                                  "end": cs.get("seasonEndTime")}, self.ts)

    def _on_GetFormats(self, u: dict) -> None:
        fm = {}
        for f in u.get("Formats") or []:
            if f.get("name"):
                fm[f["name"]] = {"sets": f.get("legalSets") or [], "banned": f.get("bannedTitleIds") or [],
                                 "main_min": (f.get("mainDeckQuota") or {}).get("min"),
                                 "side_max": (f.get("sideBoardQuota") or {}).get("max")}
        if fm:
            self.s.put("formats", fm, self.ts)

    # ── matches ─────────────────────────────────────────────────────────────
    def _ensure_match(self, mid: str) -> Match:
        if self.m is None or self.m.id != mid:
            if self.m is not None and self.m.won is None:
                self._save_match(self.m)  # left without a final result (crash, concede elsewhere)
            self.m = Match(mid, self.ts)
            old = self.s.one("select event, start, deck_id, deck_name, deck_cards, side_cards from matches "
                             "where match_id=?", (mid,))
            if old:
                self.m.event = old[0]
                self.m.start = old[1] or self.ts
                if old[4]:
                    self.m.deck = (old[2], old[3], jload(old[4], []), jload(old[5], []))
            if self.conn_deck:
                self._attach_deck(self.m, self.conn_deck)
        return self.m

    def _attach_deck(self, m: Match, cd) -> None:
        main, side = cd
        ev = self.event_deck.get(m.event) if m.event else None
        did, name = None, None
        if ev and sorted(ev[2]) == sorted(main):
            did, name = ev[0], ev[1]
        elif ev and not main:
            did, name, main, side = ev
        if did is None and main:
            key = sorted(main)
            for r in self.s.q("select deck_id, name, main from decks where main is not null"):
                if sorted(jload(r[2], [])) == key:
                    did, name = r[0], r[1]
                    break
        if did is None and ev:
            did, name = ev[0], ev[1]
        m.deck = (did, name, main, side)

    def _match_entry(self, obj: dict) -> None:
        rs = obj.get("matchGameRoomStateChangedEvent")
        if rs:
            info = rs.get("gameRoomInfo") or {}
            cfg = info.get("gameRoomConfig") or {}
            mid = cfg.get("matchId")
            if not mid:
                return
            m = self._ensure_match(mid)
            sn = self.s.get("screen_name")
            for p in cfg.get("reservedPlayers") or []:
                m.names[p.get("systemSeatId")] = p.get("playerName")
                m.teams[p.get("systemSeatId")] = p.get("teamId")
                m.event = p.get("eventId") or m.event
                if sn and p.get("playerName") == sn:
                    self.my_seat = p.get("systemSeatId")
            if m.deck and m.deck[0] is None and m.event in self.event_deck:
                self._attach_deck(m, (m.deck[2], m.deck[3]))
            fin = info.get("finalMatchResult")
            if fin:
                self._final(m, fin)
            else:
                self._save_match(m)
            return
        for msg in (obj.get("greToClientEvent") or {}).get("greToClientMessages") or []:
            self._gre(msg)

    def _gre(self, msg: dict) -> None:
        t = msg.get("type")
        seats = msg.get("systemSeatIds") or []
        if t == "GREMessageType_ConnectResp":
            self.my_seat = seats[0] if seats else self.my_seat
            dm = (msg.get("connectResp") or {}).get("deckMessage") or {}
            self.conn_deck = ([int(x) for x in dm.get("deckCards") or []], [int(x) for x in dm.get("sideboardCards") or []])
            if self.m is not None and self.m.won is None:
                self._attach_deck(self.m, self.conn_deck)
            return
        if t == "GREMessageType_SubmitDeckReq":
            d = ((msg.get("submitDeckReq") or {}).get("deck")) or {}
            if self.m is not None and d.get("deckCards"):
                did, name = (self.m.deck or (None, None))[:2]
                self.m.deck = (did, name, [int(x) for x in d["deckCards"]], [int(x) for x in d.get("sideboardCards") or []])
            return
        if t == "GREMessageType_MulliganReq" and self.m is not None and self.my_seat in seats:
            g = self._cur_game()
            if g is not None:
                g.mull_msgs.add(msg.get("msgId"))
            return
        if t not in ("GREMessageType_GameStateMessage", "GREMessageType_QueuedGameStateMessage"):
            return
        gs = msg.get("gameStateMessage") or {}
        gi = gs.get("gameInfo") or {}
        if len(seats) == 1:
            self.my_seat = seats[0]  # game states are addressed to your seat
        if gi.get("matchID"):
            m = self._ensure_match(gi["matchID"])
            if gi.get("superFormat"):
                m.format = short(gi["superFormat"])
            no = gi.get("gameNumber") or 1
            if no not in m.games:
                m.games[no] = Game(no)
                m.games[no].start = self.ts
                m.zones = {}
            m.cur = no
        m = self.m
        if m is None or not m.cur:
            return
        g = m.games[m.cur]
        me = self.my_seat
        for p in gs.get("players") or []:
            m.teams.setdefault(p.get("systemSeatNumber"), p.get("teamId"))
        ti = gs.get("turnInfo") or {}
        tn = ti.get("turnNumber")
        if tn:
            g.turns = max(g.turns, tn)
            if g.on_play is None and ti.get("activePlayer") and me is not None:
                active_me = ti["activePlayer"] == me
                g.on_play = active_me if tn % 2 == 1 else not active_me
        for z in gs.get("zones") or []:
            m.zones[z.get("zoneId")] = (z.get("type"), z.get("ownerSeatId"))
            if z.get("type") == "ZoneType_Hand" and me is not None and z.get("ownerSeatId") == me and g.opening is None:
                g.hand_ids = list(z.get("objectInstanceIds") or [])
        self._timeline(g, gs, tn or g.turns, m.zones)
        if g.opening is None and tn and g.hand_ids is not None:
            g.opening = [g.objs[i][0] for i in g.hand_ids if i in g.objs]
        for o in gs.get("gameObjects") or []:
            gid, owner = o.get("grpId"), o.get("ownerSeatId")
            if not gid or o.get("type") != "GameObjectType_Card" or owner is None:
                continue
            zt = (m.zones.get(o.get("zoneId")) or (None,))[0]
            key = (o.get("instanceId"), gid)
            if key in g.seen_inst:
                continue
            if owner == me and (zt in PUBLIC or zt == "ZoneType_Hand"):
                g.seen_inst.add(key)
                g.my_cards[gid] += 0  # presence; counted once per game below
            elif owner != me and zt in PUBLIC:
                g.seen_inst.add(key)
                g.opp_cards[gid] += 0
        for r in gi.get("results") or []:
            if r.get("scope") == "MatchScope_Game" and r.get("winningTeamId") is not None:
                myteam = m.teams.get(me)
                if myteam is not None:
                    g.won = r["winningTeamId"] == myteam
                    g.end = self.ts
            if r.get("scope") == "MatchScope_Match" and r.get("winningTeamId") is not None:
                myteam = m.teams.get(me)
                if myteam is not None and m.won is None:
                    m.won = r["winningTeamId"] == myteam
                    m.reason = short(r.get("reason"))

    @staticmethod
    def _timeline(g: Game, gs: dict, turn: int, zones: dict | None = None) -> None:
        for o in gs.get("gameObjects") or []:
            if o.get("type") == "GameObjectType_Card" and o.get("grpId"):
                seat = o.get("controllerSeatId", o.get("ownerSeatId"))
                g.objs[o["instanceId"]] = (o["grpId"], seat)
                if o.get("attackState") in ("AttackState_Attacking", "AttackState_Declared") \
                        and (o["instanceId"], turn) not in g.attacked and len(g.log) < LOG_MAX:
                    g.attacked.add((o["instanceId"], turn))
                    g.log.append([turn, seat, "attack", o["grpId"]])
        for p in gs.get("players") or []:
            seat, life = p.get("systemSeatNumber"), p.get("lifeTotal")
            if seat is not None and isinstance(life, int):
                pts = g.life.setdefault(seat, [])
                if not pts or pts[-1][1] != life:
                    if pts and pts[-1][0] == turn:
                        pts[-1][1] = life
                    else:
                        pts.append([turn, life])
        for a in gs.get("annotations") or []:
            if "AnnotationType_ZoneTransfer" not in a.get("type", []):
                continue
            cat = next(((x.get("valueString") or [None])[0] for x in a.get("details", []) if x.get("key") == "category"), None)
            kind = TIMELINE_KINDS.get(cat or "")
            if not kind:
                continue
            if cat in ("Put", "Return"):  # say where it went: these cover hand, battlefield and more
                dest = next(((x.get("valueInt32") or [None])[0] for x in a.get("details", []) if x.get("key") == "zone_dest"), None)
                zt = ((zones or {}).get(dest) or (None,))[0]
                kind = {"ZoneType_Hand": "returned to hand", "ZoneType_Battlefield": "put onto the battlefield",
                        "ZoneType_Library": "put into library", "ZoneType_Graveyard": "put into graveyard",
                        "ZoneType_Exile": "exiled"}.get(zt, kind)
            for i in a.get("affectedIds", []):
                o = g.objs.get(i)
                if o and len(g.log) < LOG_MAX:
                    g.log.append([turn, o[1], kind, o[0]])

    def _cur_game(self) -> Game | None:
        m = self.m
        if m is None:
            return None
        if not m.cur:
            m.cur = 1
            m.games.setdefault(1, Game(1))
        return m.games[m.cur]

    def _final(self, m: Match, fin: dict) -> None:
        me = self.my_seat
        myteam = m.teams.get(me)
        if myteam is None and m.names:
            sn = self.s.get("screen_name")
            for seat, nm in m.names.items():
                if nm == sn:
                    myteam = m.teams.get(seat)
                    me = seat
        gres = [r for r in fin.get("resultList") or [] if r.get("scope") == "MatchScope_Game"]
        for i, r in enumerate(gres, 1):
            g = m.games.setdefault(i, Game(i))
            if g.won is None and myteam is not None:
                g.won = r.get("winningTeamId") == myteam
        for r in fin.get("resultList") or []:
            if r.get("scope") == "MatchScope_Match" and myteam is not None:
                m.won = r.get("winningTeamId") == myteam
                m.reason = short(r.get("reason"))
        m.end = self.ts
        self._save_match(m)
        if self.on_match_end:
            self.on_match_end(m.id)

    def _save_match(self, m: Match) -> None:
        me = self.my_seat
        opp = next((n for s, n in m.names.items() if s != me), None)
        did, dname, main, side = m.deck or (None, None, [], [])
        gw = sum(1 for g in m.games.values() if g.won is True)
        gl = sum(1 for g in m.games.values() if g.won is False)
        with self.s.lock:
            self.s.x("insert into matches(match_id, event, format, start, end, my_seat, my_name, opp_name, deck_id, "
                     "deck_name, deck_cards, side_cards, won, games_won, games_lost, reason) "
                     "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) on conflict(match_id) do update set "
                     "event=coalesce(excluded.event, matches.event), format=coalesce(excluded.format, matches.format), end=coalesce(excluded.end, matches.end), "
                     "my_seat=coalesce(excluded.my_seat, matches.my_seat), "
                     "opp_name=coalesce(excluded.opp_name, matches.opp_name), "
                     "deck_id=coalesce(excluded.deck_id, matches.deck_id), "
                     "deck_name=coalesce(excluded.deck_name, matches.deck_name), "
                     "deck_cards=case when excluded.deck_cards='[]' then matches.deck_cards else excluded.deck_cards end, "
                     "side_cards=case when excluded.deck_cards='[]' then matches.side_cards else excluded.side_cards end, "
                     "won=coalesce(excluded.won, matches.won), games_won=max(excluded.games_won, matches.games_won), "
                     "games_lost=max(excluded.games_lost, matches.games_lost), "
                     "reason=coalesce(excluded.reason, matches.reason)",
                     (m.id, m.event, m.format, m.start, m.end, me, m.names.get(me), opp, did, dname, jdump(main),
                      jdump(side), None if m.won is None else int(m.won), gw, gl, m.reason))
            for g in m.games.values():
                self.s.x("insert into games(match_id, game_no, on_play, mulligans, turns, won, opp_cards, my_cards, start, "
                         "end) values(?,?,?,?,?,?,?,?,?,?) on conflict(match_id, game_no) do update set "
                         "on_play=coalesce(excluded.on_play, games.on_play), mulligans=max(excluded.mulligans, "
                         "games.mulligans), turns=max(excluded.turns, games.turns), won=coalesce(excluded.won, games.won), "
                         "opp_cards=case when length(excluded.opp_cards)>=length(games.opp_cards) then excluded.opp_cards "
                         "else games.opp_cards end, my_cards=case when length(excluded.my_cards)>=length(games.my_cards) "
                         "then excluded.my_cards else games.my_cards end, end=coalesce(excluded.end, games.end)",
                         (m.id, g.no, None if g.on_play is None else int(g.on_play), max(0, len(g.mull_msgs) - 1),
                          g.turns, None if g.won is None else int(g.won), jdump(sorted(g.opp_cards)),
                          jdump(sorted(g.my_cards)), g.start, g.end))
                if g.log or g.life:
                    who = lambda seat: "me" if seat == me else "opp"
                    log = {"events": [[t, who(seat), k, gid] for t, seat, k, gid in g.log],
                           "life": {who(seat): pts for seat, pts in g.life.items()}, "opening": g.opening}
                    self.s.x("insert into gamelogs(match_id, game_no, log) values(?,?,?) on conflict(match_id, game_no) "
                             "do update set log=case when length(excluded.log)>=length(gamelogs.log) then excluded.log "
                             "else gamelogs.log end", (m.id, g.no, jdump(log)))
        self.changed.add("matches")
