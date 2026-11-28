"""Draft state from Player.log, fed one entry at a time.

Quick Draft (bots) logs each pack before you pick it. Premier/Traditional (human pods) log
the pack only together with your pick, so the live pack has to come from a screenshot.
"""
from __future__ import annotations

import json
import re
import zlib
from datetime import datetime, timezone

EVENT_NAME = re.compile(r"^(?:QuickDraft|PremierDraft|TradDraft|CompDraft|PickTwoDraft|PickTwoTradDraft|BotDraft|"
                        r"Sealed|TradSealed|ArenaDirect\w*|\w*Draft\w*)_([A-Z0-9]{2,5})_")


def set_from_event(name: str | None) -> str | None:
    if not name:
        return None
    m = EVENT_NAME.match(name)
    if m:
        return m.group(1)
    m = re.search(r"_([A-Z0-9]{3,4})(?:_|$)", name)
    return m.group(1) if m else None


def is_limited(event: str | None) -> bool:
    return bool(event) and bool(re.search(r"Draft|Sealed", event, re.I))


class Draft:
    def __init__(self, key: str, event: str, kind: str):
        self.key, self.event, self.kind = key, event, kind
        self.set = set_from_event(event)
        self.seen: dict[tuple[int, int], list[int]] = {}    # (pack, pick) -> cards in the pack, 1-based
        self.picked: dict[tuple[int, int], list[int]] = {}  # (pack, pick) -> card(s) you took
        self.current: tuple[int, int, list[int]] | None = None
        self.screen_pack: tuple[int, int, list[int]] | None = None  # read off a screenshot
        self.complete = False
        self.pool_override: list[int] | None = None

    def pool(self) -> list[int]:
        return self.pool_override or [x for _, ids in sorted(self.picked.items()) for x in ids]

    def next_pick(self) -> tuple[int, int]:
        if self.current:
            return self.current[:2]
        if not self.picked:
            return (1, 1)
        pk, pi = max(self.picked)
        size = len(self.seen.get((pk, 1), [])) or 14  # pack 1 pick 1 shows the pack size
        return (pk + 1, 1) if pi >= size else (pk, pi + 1)

    def live_pack(self) -> tuple[int, int, list[int], str] | None:
        """The pack you're looking at now: from the log, else from a screenshot of this pick."""
        if self.current:
            return (*self.current, "log")
        if self.screen_pack and self.screen_pack[:2] == self.next_pick() and not self.complete:
            return (*self.screen_pack, "screen")
        return None


class DraftTracker:
    def __init__(self):
        self.draft: Draft | None = None
        self.course_pools: dict[str, list[int]] = {}
        self.sealed: dict | None = None  # a Sealed pool waiting for its deck: {course, event, pool}
        self._human_base: dict[str, int] = {}
        self.changed = False

    def _new(self, key, event, kind) -> Draft:
        self.draft = Draft(key, event, kind)
        return self.draft

    def feed(self, head: str, obj) -> None:
        if not isinstance(obj, dict):
            return
        d = self.draft
        hd = head.replace("_", "")

        if "DraftStatus" in obj and "EventName" in obj:  # Quick Draft: the pack before the pick
            ev = obj["EventName"]
            pk, pi = int(obj.get("PackNumber", 0)) + 1, int(obj.get("PickNumber", 0)) + 1
            if d is None or d.event != ev or d.complete or ((pk, pi) == (1, 1) and d.picked):
                d = self._new(ev, ev, "bot")
            if obj["DraftStatus"] == "PickNext" and obj.get("DraftPack"):
                d.current = (pk, pi, [int(x) for x in obj["DraftPack"]])
                d.seen[(pk, pi)] = d.current[2]
            elif obj["DraftStatus"] == "Completed":
                d.complete, d.current = True, None
            if obj.get("PickedCards"):
                d.pool_override = [int(x) for x in obj["PickedCards"]]
            self.changed = True
            return

        if "PickInfo" in obj and "BotDraft" in hd:  # Quick Draft: your pick (request)
            p = obj["PickInfo"]
            ev = p.get("EventName")
            pk, pi = int(p.get("PackNumber", 0)) + 1, int(p.get("PickNumber", 0)) + 1
            if d is None or d.event != ev:
                d = self._new(ev, ev, "bot")
            ids = p.get("CardIds") or ([p["CardId"]] if p.get("CardId") is not None else [])
            d.picked[(pk, pi)] = [int(x) for x in ids]
            if d.current and d.current[:2] == (pk, pi):
                d.current = None
            self.changed = True
            return

        if "PickGrpId" in obj and "CardsInPack" in obj:  # human draft: pack + pick, after picking
            ev, did = obj.get("EventId", ""), obj.get("DraftId", "")
            if d is None or d.key != did:
                d = self._new(did, ev or (d.event if d else ""), "human")
            base = self._human_base.setdefault(did, 0 if int(obj["PickNumber"]) == 0 else 1)
            pk, pi = int(obj["PackNumber"]) + (1 - base), int(obj["PickNumber"]) + (1 - base)
            d.seen[(pk, pi)] = [int(x) for x in obj["CardsInPack"]]
            pid = obj.get("PickGrpId")
            d.picked[(pk, pi)] = [int(pid)] if pid else []
            if d.current and d.current[:2] <= (pk, pi):
                d.current = None
            self.changed = True
            return

        if "PackCards" in obj and "SelfPick" in obj:  # Draft.Notify (pack before the pick), if logged
            did = obj.get("draftId", "")
            if d is None or d.key != did:
                d = self._new(did, d.event if d else "", "human")
            pk, pi = int(obj["SelfPack"]), int(obj["SelfPick"])
            d.current = (pk, pi, [int(x) for x in str(obj["PackCards"]).split(",") if x.strip()])
            d.seen[(pk, pi)] = d.current[2]
            self.changed = True
            return

        if "GrpIds" in obj and "DraftId" in obj and "Pick" in obj:  # EventPlayerDraftMakePick
            if d is not None and d.key == obj["DraftId"]:
                key = (int(obj.get("Pack", 1)), int(obj.get("Pick", 1)))
                ids = [int(x) for x in obj["GrpIds"]]
                if not any(set(v) == set(ids) for v in d.picked.values()):
                    d.picked.setdefault(key, ids)
                    self.changed = True
            return

        if "Course" in obj and isinstance(obj["Course"], dict):  # EventJoin / EventClaimPrize
            c = obj["Course"]
            name = c.get("InternalEventName") or ""
            if c.get("CardPool"):
                self.course_pools[name] = [int(x) for x in c["CardPool"]]
            self._sealed(c)
            if c.get("CurrentModule") == "PlayerDraft" and "EventJoin" in head:
                self._new(c.get("CourseId") or name, name, "human")
                self.changed = True
            return

        if "Courses" in obj and isinstance(obj["Courses"], list):  # EventGetCourses(V2)
            for c in obj["Courses"]:
                if isinstance(c, dict) and c.get("CardPool"):
                    self.course_pools[c.get("InternalEventName") or ""] = [int(x) for x in c["CardPool"]]
                if isinstance(c, dict):
                    self._sealed(c)
            return

        if "DraftCompleteDraft" in hd and d is not None and not d.complete:
            d.complete, d.current = True, None
            self.changed = True

    def _sealed(self, c: dict) -> None:
        """A Sealed event whose pool is open and whose deck isn't built yet."""
        name = c.get("InternalEventName") or ""
        if "Sealed" not in name:
            return
        cid = c.get("CourseId")
        main = (c.get("CourseDeck") or {}).get("MainDeck") or []
        if c.get("CurrentModule") == "DeckSelect" and c.get("CardPool") and not main:
            if not self.sealed or self.sealed["course"] != cid:
                self.sealed = {"course": cid, "event": name, "set": set_from_event(name),
                               "pool": [int(x) for x in c["CardPool"]]}
                self.changed = True
        elif self.sealed and self.sealed["course"] == cid:
            self.sealed = None
            self.changed = True


class DraftSaver:
    """Writes the draft in progress to the history database whenever a pick changes, so it can be replayed."""

    def __init__(self, store):
        self.s = store
        self.sig = None

    @staticmethod
    def key(d: Draft) -> str | None:
        first = d.seen.get((1, 1)) or d.picked.get((1, 1))
        if not first:
            return None  # started before the log: can't tell repeated runs of the same event apart
        return f"{d.key}#{zlib.crc32(','.join(map(str, sorted(first))).encode()):08x}"

    def note(self, d: Draft | None, ts: str | None = None) -> None:
        if d is None:
            return
        sig = (id(d), len(d.seen), len(d.picked), d.complete, len(d.pool()))
        if sig == self.sig:
            return
        self.sig = sig
        key = self.key(d)
        if not key:
            return
        steps = sorted(set(d.seen) | set(d.picked))
        picks = [{"pack": k[0], "pick": k[1], "seen": d.seen.get(k, []), "took": d.picked.get(k, [])} for k in steps]
        ts = ts or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.s.x("insert into drafts(draft_key, event, set_code, kind, start, picks, pool) values(?,?,?,?,?,?,?) "
                 "on conflict(draft_key) do update set picks=excluded.picks, pool=excluded.pool, kind=excluded.kind",
                 (key, d.event, d.set, d.kind, ts, json.dumps(picks), json.dumps(d.pool())))
