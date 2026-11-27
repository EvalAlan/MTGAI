"""Arena's client text (quests, precon deck names, event titles) from Raw_ClientLocalization."""
from __future__ import annotations

import re
import sqlite3
import threading

from .paths import find_client_loc


class ClientLoc:
    def __init__(self, path=None):
        path = path or find_client_loc()
        self.con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False) if path else None
        self.lock = threading.Lock()
        self.cache: dict[str, str | None] = {}

    def get(self, key: str) -> str | None:
        if not key or self.con is None:
            return None
        if key not in self.cache:
            with self.lock:
                r = self.con.execute("select enUS from Loc where Key=?", (key,)).fetchone()
            self.cache[key] = re.sub(r"<[^>]+>", "", r[0]).strip() if r and r[0] else None
        return self.cache[key]

    def deck_name(self, name: str | None) -> str:
        """Precon decks are named "?=?Loc/Decks/Precon/..." in the log."""
        if name and name.startswith("?=?Loc/"):
            return self.get(name[len("?=?Loc/"):]) or name.rsplit("/", 1)[-1]
        return (name or "").strip() or "(unnamed deck)"

    def quest(self, q: dict) -> dict:
        key = q.get("locKey") or ""
        goal = q.get("goal") or 0
        title = self.get(key + "_Title") or key.rsplit("/", 1)[-1].replace("Quest_", "").replace("_", " ")
        text = (self.get(key + "_Text") or self.get(key) or "").replace("{quantity}", str(goal))
        chest = q.get("chestDescription") or {}
        lp = chest.get("locParams") or {}
        gold = lp.get("number1") if "Gold" in (chest.get("headerLocKey") or "") else None
        return {"title": title, "text": text, "goal": goal, "progress": q.get("endingProgress", q.get("startingProgress", 0)),
                "gold": gold, "xp": lp.get("number2"), "reward": chest.get("quantity"),
                "can_swap": q.get("canSwap"), "new": q.get("isNewQuest")}

    def event_title(self, event: str | None) -> str:
        if not event:
            return ""
        nice = {"Play": "Play (unranked Bo1)", "Ladder": "Ranked Standard Bo1", "Traditional_Ladder": "Ranked Standard Bo3",
                "Constructed_BestOf3": "Play Bo3", "AIBotMatch": "Bot match", "Historic_Ladder": "Ranked Historic",
                "Alchemy_Ladder": "Ranked Alchemy", "Alchemy_Play": "Alchemy Play", "Explorer_Ladder": "Ranked Explorer",
                "Timeless_Ladder": "Ranked Timeless", "Historic_Play": "Historic Play", "Brawl": "Brawl",
                "HistoricBrawl": "Historic Brawl"}
        if event in nice:
            return nice[event]
        m = re.match(r"([A-Za-z]+?)(Draft|Sealed)?_([A-Z0-9]+)_(\d{8})", event)
        if m:
            kind = re.sub(r"(?<!^)([A-Z])", r" \1", m.group(1) + (m.group(2) or ""))
            return f"{kind} {m.group(3)}"
        return event.replace("_", " ")
