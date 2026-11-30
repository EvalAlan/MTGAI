"""Read-only access to MTGA's local card database (an SQLite file in Downloads/Raw)."""
from __future__ import annotations

import difflib
import re
import sqlite3
import threading
from collections import defaultdict
from pathlib import Path

COLOR_IDS = {"1": "W", "2": "U", "3": "B", "4": "R", "5": "G"}
RARITY = {0: "T", 1: "L", 2: "C", 3: "U", 4: "R", 5: "M"}
BASICS = {"plains": "W", "island": "U", "swamp": "B", "mountain": "R", "forest": "G", "wastes": "C"}
KEYWORDS = ["Flying", "First strike", "Double strike", "Deathtouch", "Trample", "Reach", "Vigilance", "Menace",
            "Lifelink", "Haste", "Defender", "Flash", "Hexproof", "Indestructible", "Ward", "Prowess"]
_KW_RE = re.compile(r"\b(" + "|".join(KEYWORDS) + r")\b", re.I)

# Removal: cards that kill, exile, shrink, lock down or make them sacrifice an opposing creature or permanent
# (from the rules text, so it works for any set). Used to count the answers left in your deck.
REMOVAL_RE = re.compile(
    r"\b(destroy|exile) (up to (one|two) )?(target|each|all|another target) [^.]{0,30}?(creature|permanent|planeswalker|spacecraft)s?"
    r"(?! cards?)(?! you control)"
    r"|deals? [^.]{0,40}?damage[^.]{0,40}? to (any target|(up to one )?target [^.]{0,30}?creature|each creature)"
    r"|gets -\d+/-\d+|-X/-X|\bfights? (target|up to one target|another target)"
    r"|(each opponent|target (player|opponent)) sacrifices (a|an|one) [^.]{0,15}?creature"
    r"|enchanted creature (can't attack|can't block|gets -\d+/-0|doesn't untap|loses all abilities)", re.I)


def is_removal(card: dict) -> bool:
    return "Land" not in (card.get("type") or "") and bool(REMOVAL_RE.search(card.get("text") or ""))


def norm(name: str) -> str:
    name = name.split(" // ")[0]
    return re.sub(r"\s+", " ", name.replace("’", "'")).strip().lower()


def mana(s: str | None) -> str:
    if not s:
        return ""
    return "".join("{%s}" % t.strip("()") for t in re.findall(r"o(\([^)]*\)|\d+|[A-Z])", s))


def clean_text(s: str) -> str:
    s = re.sub(r"<[^>]+>", "", s or "")
    s = re.sub(r"\{(o[^}]*)\}", lambda m: mana(m.group(1)) or m.group(0), s)
    return re.sub(r"\s+", " ", s).strip()


def keywords(card: dict) -> list[str]:
    """Keyword abilities printed on the card. Only ability lines that start with the
    keyword count, so 'creatures you control gain flying' isn't read as Flying."""
    out = []
    for part in (card.get("text") or "").split(" / "):
        for chunk in part.split(","):
            m = _KW_RE.match(chunk.strip())
            if m:
                kw = m.group(1).capitalize()
                if kw not in out:
                    out.append(kw)
    return out


def produces(card: dict) -> str:
    """Colors of mana a land/rock taps for, from its name or 'Add {X}' text."""
    n = norm(card.get("name", ""))
    for basic, col in BASICS.items():
        if n == basic or n == "snow-covered " + basic:
            return col
    cols = ""
    for seg in re.findall(r"[Aa]dd ([^.]*)", card.get("text") or ""):
        if "any color" in seg or "any one color" in seg:
            return "WUBRG"
        for c in re.findall(r"\{([WUBRGC])\}", seg):
            if c not in cols:
                cols += c
    return cols


class CardDB:
    def __init__(self, path: Path):
        self._lock = threading.RLock()  # one connection shared by the watcher and HTTP threads
        self.con = None
        self.reload(path)

    def reload(self, path: Path) -> None:
        """Switch to another card database file (Arena downloads a new one when a set comes out)."""
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        con.row_factory = sqlite3.Row
        enum = {(r[0], int(r[1])): r[2] for r in con.execute(
            "select e.Type, e.Value, l.Loc from Enums e join Localizations_enUS l on l.LocId = e.LocId "
            "where e.Type in ('CardType','SuperType')")}
        with self._lock:
            old, self.con, self.path = self.con, con, Path(path)
            self._enum, self._loc = enum, {}
            self._cache: dict[int, dict] = {}
            self._set_cache: dict[str, list[dict]] = {}
        if old is not None:
            old.close()

    def q(self, sql: str, args=()) -> list:
        with self._lock:
            return self.con.execute(sql, args).fetchall()

    def loc(self, loc_id) -> str:
        if not loc_id:
            return ""
        loc_id = int(loc_id)
        if loc_id not in self._loc:
            r = self.q("select Loc from Localizations_enUS where LocId=? order by Formatted limit 1", (loc_id,))
            self._loc[loc_id] = clean_text(r[0][0]) if r else ""
        return self._loc[loc_id]

    def _face(self, r) -> dict:
        types = [self._enum.get(("SuperType", int(x)), "") for x in (r["Supertypes"] or "").split(",") if x]
        types += [self._enum.get(("CardType", int(x)), "") for x in (r["Types"] or "").split(",") if x]
        tl = " ".join(t for t in types if t)
        sub = self.loc(r["SubtypeTextId"])
        if sub:
            tl += " — " + sub
        texts = []
        for pair in (r["AbilityIds"] or "").split(","):
            if ":" in pair:
                t = self.loc(pair.split(":", 1)[1])
                if t:
                    texts.append(t)
        pt = f"{r['Power']}/{r['Toughness']}" if r["Power"] not in (None, "") else ""
        return {"name": self.loc(r["TitleId"]), "cost": mana(r["OldSchoolManaText"]), "type": tl,
                "pt": pt, "text": " / ".join(texts)}

    def card(self, grp_id) -> dict:
        grp_id = int(grp_id or 0)
        if grp_id in self._cache:
            return self._cache[grp_id]
        rows = self.q("select * from Cards where GrpId=?", (grp_id,)) if grp_id else []
        if not rows:
            c = {"id": grp_id, "name": f"card #{grp_id}" if grp_id else "face-down card", "cost": "", "type": "",
                 "pt": "", "text": "", "colors": "", "rarity": "?", "set": "", "cmc": 0, "faces": []}
        else:
            r = rows[0]
            c = self._face(r)
            c.update(id=grp_id, set=r["ExpansionCode"] or "", rarity=RARITY.get(r["Rarity"], "?"),
                     colors="".join(COLOR_IDS.get(x, "") for x in (r["Colors"] or "").split(",") if x))
            c["cmc"] = sum(int(t) if t.isdigit() else (0 if t == "X" else 1)
                           for t in re.findall(r"\{([^}]*)\}", c["cost"]))
            c["faces"] = []
            for fid in (r["LinkedFaceGrpIds"] or "").split(","):
                if fid.isdigit():
                    fr = self.q("select * from Cards where GrpId=?", (int(fid),))
                    if fr:
                        c["faces"].append(self._face(fr[0]))
        c["keywords"] = keywords(c)
        self._cache[grp_id] = c
        return c

    def set_cards(self, set_code: str) -> list[dict]:
        """One printing per name of every non-token card in a set (booster cards)."""
        set_code = (set_code or "").upper()
        if set_code not in self._set_cache:
            rows = self.q("select GrpId from Cards where ExpansionCode=? and IsToken=0 and IsPrimaryCard=1 "
                          "order by GrpId", (set_code,))
            seen, out = set(), []
            for (gid,) in rows:
                c = self.card(gid)
                if c["name"] and norm(c["name"]) not in seen:
                    seen.add(norm(c["name"]))
                    out.append(c)
            self._set_cache[set_code] = out
        return self._set_cache[set_code]

    def search(self, names: list[str], set_code: str | None = None) -> list[tuple[str, dict | None]]:
        """Resolve free-text names (e.g. read off a screenshot) to cards, fuzzy-matching typos."""
        rows = self.q(
            "select c.GrpId, c.ExpansionCode, l.Loc from Cards c join Localizations_enUS l on l.LocId=c.TitleId "
            "where c.IsToken=0 and c.IsPrimaryCard=1 and l.Formatted=(select min(Formatted) from "
            "Localizations_enUS where LocId=c.TitleId)")
        by_name: dict[str, list] = defaultdict(list)
        for gid, exp, title in rows:
            by_name[norm(clean_text(title))].append((gid, exp))
        out = []
        for raw in names:
            key = norm(raw)
            match = key if key in by_name else next(iter(difflib.get_close_matches(key, by_name, 1, 0.75)), None)
            if match is None:
                out.append((raw, None))
                continue
            opts = by_name[match]
            pref = [o for o in opts if set_code and o[1] == set_code.upper()]
            out.append((raw, self.card(max(pref or opts)[0])))
        return out
