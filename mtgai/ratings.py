"""17lands public card ratings (CC BY 4.0), cached in ~/.cache/mtga-draft (shared with the
mtga-draft skill). Building one streams the set's public game_data CSV from 17lands' S3 bucket."""
from __future__ import annotations

import csv
import gzip
import io
import json
import logging
import operator
import sys
import threading
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

from .cards import norm
from .paths import CACHE

log = logging.getLogger("mtgai.ratings")

S3 = "https://17lands-public.s3.amazonaws.com/analysis_data/{kind}/{kind}_public.{set}.{fmt}.csv.gz"
UA = "mtgai/0.1 (personal draft helper; reads 17lands public datasets)"
FORMAT_FALLBACK = ["PremierDraft", "TradDraft", "QuickDraft"]
MIN_SAMPLE = 200

csv.field_size_limit(sys.maxsize)


def ratings_path(set_code: str) -> Path:
    return CACHE / f"ratings_{set_code.upper()}.json"


def _open_csv(url: str):
    resp = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60)
    return resp, io.TextIOWrapper(gzip.GzipFile(fileobj=resp), encoding="utf-8", newline="")


def build(set_code: str, fmt: str | None = None, with_picks: bool = False) -> dict:
    set_code = set_code.upper()
    last_err = None
    for f in ([fmt] if fmt else FORMAT_FALLBACK):
        url = S3.format(kind="game_data", set=set_code, fmt=f)
        try:
            resp, text = _open_csv(url)
        except Exception as e:  # 403/404: no dataset for this set/format
            last_err = e
            continue
        log.info("streaming %s", url)
        t0 = time.time()
        reader = csv.reader(text)
        header = next(reader)
        col = {h: i for i, h in enumerate(header)}
        names = [h[5:] for h in header if h.startswith("deck_")]
        deck_get = operator.itemgetter(*[col["deck_" + n] for n in names])
        oh_i = [col["opening_hand_" + n] for n in names]
        dr_i = [col["drawn_" + n] for n in names]
        won_i = col["won"]
        k = len(names)
        gp, gpw, gih, gihw, gns, gnsw, oh, ohw = ([0] * k for _ in range(8))
        games = wins = 0
        width = len(header)
        for row in reader:
            if len(row) != width:
                continue
            w = row[won_i] == "True"
            games += 1
            wins += w
            for j, v in enumerate(deck_get(row)):
                if v == "0" or v == "":
                    continue
                gp[j] += 1
                gpw[j] += w
                in_oh = row[oh_i[j]] not in ("0", "")
                if in_oh or row[dr_i[j]] not in ("0", ""):
                    gih[j] += 1
                    gihw[j] += w
                else:
                    gns[j] += 1
                    gnsw[j] += w
                if in_oh:
                    oh[j] += 1
                    ohw[j] += w
        resp.close()
        pct = lambda a, b: round(100.0 * a / b, 1) if b else None
        cards = {}
        for j, n in enumerate(names):
            gih_wr, gns_wr = pct(gihw[j], gih[j]), pct(gnsw[j], gns[j])
            cards[norm(n)] = {"name": n, "gih_wr": gih_wr, "gih_n": gih[j], "gp_wr": pct(gpw[j], gp[j]),
                              "gp_n": gp[j], "oh_wr": pct(ohw[j], oh[j]),
                              "iwd": round(gih_wr - gns_wr, 1) if gih_wr is not None and gns_wr is not None else None}
        meta = {"set": set_code, "format": f, "games": games, "baseline_wr": pct(wins, games), "source": url,
                "built_at": time.strftime("%Y-%m-%d %H:%M"), "license": "17lands public data, CC BY 4.0",
                "seconds": round(time.time() - t0)}
        if with_picks:
            _add_ata(set_code, f, cards, meta)
        return _save(set_code, {"meta": meta, "cards": cards})
    if not fmt:
        try:  # newer sets often have no public dataset yet; 17lands' card-ratings data usually does
            return _build_from_card_ratings(set_code)
        except Exception as e:
            last_err = f"{last_err}; card_ratings: {e}"
    raise RuntimeError(f"no 17lands public data for {set_code}: {last_err}")


CARD_RATINGS = "https://www.17lands.com/card_ratings/data?expansion={set}&format={fmt}"


def _build_from_card_ratings(set_code: str) -> dict:
    """Per-card ratings from 17lands' card_ratings endpoint. 17lands withholds a win rate until a card has about
    500 games in a format, so every draft format is fetched and each figure comes from the format with the most
    games for that card. Same shape as build(); win rates arrive as fractions."""
    got = []
    for f in FORMAT_FALLBACK:
        url = CARD_RATINGS.format(set=set_code, fmt=f)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60) as r:
                rows = json.load(r)
        except Exception:
            continue
        if isinstance(rows, list) and rows:
            got.append((f, url, rows))
        time.sleep(1)
    if not got:
        raise RuntimeError("no card ratings")
    pct = lambda v: round(100.0 * v, 1) if isinstance(v, (int, float)) else None
    best: dict[str, dict] = {}  # card -> metric -> (sample, value)

    def keep(n, key, sample, value):
        if value is not None and sample and (key not in best[n] or sample > best[n][key][0]):
            best[n][key] = (sample, value)
    names = {}
    for f, url, rows in got:
        for x in rows:
            n = x.get("name")
            if not n:
                continue
            k = norm(n)
            names[k] = n
            best.setdefault(k, {})
            keep(k, "gih", x.get("ever_drawn_game_count") or 0,
                 (pct(x.get("ever_drawn_win_rate")), pct(x.get("drawn_improvement_win_rate")), x.get("ever_drawn_game_count") or 0)
                 if x.get("ever_drawn_win_rate") is not None else None)
            keep(k, "gp", x.get("game_count") or 0, (pct(x.get("win_rate")), x.get("game_count") or 0) if x.get("win_rate") is not None else None)
            keep(k, "oh", x.get("opening_hand_game_count") or 0, pct(x.get("opening_hand_win_rate")))
            keep(k, "ata", x.get("pick_count") or 0, round(x["avg_pick"], 2) if isinstance(x.get("avg_pick"), (int, float)) else None)
            keep(k, "alsa", x.get("seen_count") or 0, round(x["avg_seen"], 2) if isinstance(x.get("avg_seen"), (int, float)) else None)
    cards = {}
    for k, m in best.items():
        gih, iwd, gih_n = (m.get("gih") or (0, (None, None, 0)))[1]
        gp, gp_n = (m.get("gp") or (0, (None, 0)))[1]
        cards[k] = {"name": names[k], "gih_wr": gih, "gih_n": gih_n if gih is not None else 0, "gp_wr": gp, "gp_n": gp_n,
                    "oh_wr": (m.get("oh") or (0, None))[1], "iwd": iwd, "ata": (m.get("ata") or (0, None))[1],
                    "alsa": (m.get("alsa") or (0, None))[1]}
    wr = [(c["gp_wr"], c["gp_n"]) for c in cards.values() if c["gp_wr"] is not None and c["gp_n"]]
    base = round(sum(w * n for w, n in wr) / sum(n for _, n in wr), 1) if wr else None
    games = max((x.get("game_count") or 0) for _, _, rows in got for x in rows)
    meta = {"set": set_code, "format": "+".join(f for f, _, _ in got), "games": games, "baseline_wr": base,
            "source": got[0][1], "built_at": time.strftime("%Y-%m-%d %H:%M"), "license": "17lands data, CC BY 4.0",
            "seconds": 0, "kind": "card_ratings"}
    return _save(set_code, {"meta": meta, "cards": cards})


GP_OFFSET = 0.9     # GIH win rate runs about this much above the games-played win rate (TRK, 70 cards, sd 2.0)
ALSA_SLOPE = -0.85  # GIH points per pick later a card is last seen (TRK fit; a weak signal, r = -0.45)


def with_estimates(data: dict | None) -> dict | None:
    """Fill in a GIH win rate for cards 17lands hasn't rated yet, marked est: "gp" (from the games-played win rate,
    close) or "pick" (from how early drafters take it, rough). Never written to the cache file."""
    if not data or data.get("meta", {}).get("estimated"):
        return data
    cards = {k: dict(v) for k, v in data.get("cards", {}).items()}
    real = [c for c in cards.values() if c.get("gih_wr") is not None]
    pairs = [(c["gp_wr"], c["gih_wr"]) for c in real if c.get("gp_wr") is not None]
    off = sum(g - p for p, g in pairs) / len(pairs) if len(pairs) >= 10 else GP_OFFSET
    base = data.get("meta", {}).get("baseline_wr") or 55.0
    for c in cards.values():
        if c.get("gih_wr") is None and c.get("gp_wr") is not None:
            c["gih_wr"], c["est"] = round(c["gp_wr"] + off, 1), "gp"
    known = [(c["alsa"], c["gih_wr"]) for c in cards.values() if c.get("alsa") and c.get("gih_wr") is not None]
    alsas = [c["alsa"] for c in cards.values() if c.get("alsa")]
    if alsas:
        if len(known) >= 20:
            mx = sum(a for a, _ in known) / len(known)
            my = sum(g for _, g in known) / len(known)
            var = sum((a - mx) ** 2 for a, _ in known)
            k = sum((a - mx) * (g - my) for a, g in known) / var if var else ALSA_SLOPE
            k = min(k, 0.0)
        else:
            mx, my, k = sum(alsas) / len(alsas), (sum(g for _, g in known) / len(known) if known else base), ALSA_SLOPE
        for c in cards.values():
            if c.get("gih_wr") is None and c.get("alsa"):
                c["gih_wr"], c["est"] = round(max(my - 5, min(my + 5, my + k * (c["alsa"] - mx))), 1), "pick"
    meta = {**data.get("meta", {}), "estimated": True,
            "rated": len(real), "est_gp": sum(1 for c in cards.values() if c.get("est") == "gp"),
            "est_pick": sum(1 for c in cards.values() if c.get("est") == "pick")}
    return {**data, "meta": meta, "cards": cards}


def quality(data: dict | None) -> tuple[int, int]:
    """(cards with a win rate, games): how much a ratings file knows. Used so a refresh never makes it worse."""
    if not data:
        return (0, 0)
    return (sum(1 for c in data.get("cards", {}).values() if c.get("gih_wr") is not None or c.get("gp_wr") is not None),
            int(data.get("meta", {}).get("games") or 0))


def _save(set_code: str, data: dict) -> dict:
    """Write a set's ratings, unless the cached file is better (17lands' public dataset can disappear and its
    card-ratings fallback only covers recent games: a refresh must never replace full data with that)."""
    p = ratings_path(set_code)
    try:
        old = json.loads(p.read_text()) if p.is_file() else None
    except ValueError:
        old = None
    if old and quality(old) > quality(data):
        log.info("ratings %s: kept the cached file (%s rated, %s games) over the new download (%s rated, %s games)",
                 set_code, *quality(old), *quality(data))
        old.setdefault("meta", {})["kept_over"] = time.strftime("%Y-%m-%d %H:%M")
        for k, c in data.get("cards", {}).items():  # but take figures the old file lacks (pick order, newly rated cards)
            o = old.setdefault("cards", {}).setdefault(k, {"name": c.get("name")})
            for f, v in c.items():
                if o.get(f) is None and v is not None:
                    o[f] = v
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(old))
        tmp.replace(p)
        return old
    CACHE.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(p)
    return data


def _add_ata(set_code: str, fmt: str, cards: dict, meta: dict) -> None:
    """Average pick taken (ATA) from draft_data. Splits on the fixed leading columns instead of
    csv-parsing hundreds of columns per row."""
    url = S3.format(kind="draft_data", set=set_code, fmt=fmt)
    try:
        resp, text = _open_csv(url)
    except Exception as e:
        meta["ata_error"] = str(e)
        return
    header = next(csv.reader([text.readline()]))
    pi, pni = header.index("pick"), header.index("pick_number")
    total, count = defaultdict(int), defaultdict(int)
    for line in text:
        parts = line.split(",", pi)
        rest = parts[pi] if len(parts) > pi else ""
        if rest.startswith('"'):
            end = 1
            while True:
                end = rest.index('"', end)
                if rest[end + 1:end + 2] == '"':
                    end += 2
                    continue
                break
            pick = rest[1:end].replace('""', '"')
        else:
            pick = rest.split(",", 1)[0]
        if pni < pi and pick:
            try:
                total[pick] += int(parts[pni]) + 1
                count[pick] += 1
            except ValueError:
                pass
    resp.close()
    for name, c in count.items():
        e = cards.setdefault(norm(name), {"name": name})
        e["ata"], e["ata_n"] = round(total[name] / c, 2), c
    meta["ata_source"] = url


class Ratings:
    """Loads cached ratings per set and builds missing ones once, in the background."""

    def __init__(self, auto_build: bool = True):
        self.auto_build = auto_build
        self._data: dict[str, dict | None] = {}
        self._building: set[str] = set()
        self._failed: dict[str, str] = {}
        self._lock = threading.Lock()
        self.on_ready = None  # callback(set_code) once a background build finishes

    def get(self, set_code: str | None) -> dict | None:
        if not set_code:
            return None
        s = set_code.upper()
        with self._lock:
            if self._data.get(s):
                return self._data[s]
            p = ratings_path(s)
            if p.is_file():
                self._data[s] = with_estimates(json.loads(p.read_text()))
                # card_ratings data for a new set fills in as people draft it: refresh daily, in the background
                if (self._data[s].get("meta", {}).get("kind") == "card_ratings" and time.time() - p.stat().st_mtime > 86400
                        and self.auto_build and s not in self._building):
                    self._building.add(s)
                    threading.Thread(target=self._build, args=(s,), daemon=True, name=f"ratings-{s}").start()
                return self._data[s]
            if self.auto_build and s not in self._building and s not in self._failed:
                self._building.add(s)
                threading.Thread(target=self._build, args=(s,), daemon=True, name=f"ratings-{s}").start()
        return None

    def status(self, set_code: str | None) -> str:
        if not set_code:
            return "no set"
        s = set_code.upper()
        if self._data.get(s):
            m = self._data[s]["meta"]
            if m.get("kind") == "card_ratings":
                n = m.get("rated", sum(1 for c in self._data[s]["cards"].values() if c.get("gih_wr") is not None and not c.get("est")))
                est = f"; ~{m['est_gp']} estimated from games played, ~{m['est_pick']} from pick order" if m.get("est_gp") or m.get("est_pick") else ""
                fmt = "all draft formats" if "+" in m["format"] else m["format"]
                return f"17lands {s} card ratings, {fmt} ({n} of {len(self._data[s]['cards'])} cards rated{est})"
            return f"17lands {m['format']} {s}, {m['games']:,} games"
        if s in self._building:
            return f"downloading 17lands {s} ratings (1-5 min)"
        if s in self._failed:
            return f"no 17lands ratings for {s}"
        return "no ratings"

    def refresh(self, set_code: str) -> bool:
        """Download a set's ratings again now (Settings → Data & downloads). False if one is already running."""
        s = set_code.upper()
        with self._lock:
            if s in self._building:
                return False
            self._building.add(s)
            self._failed.pop(s, None)
        threading.Thread(target=self._build, args=(s,), daemon=True, name=f"ratings-{s}").start()
        return True

    def _build(self, s: str) -> None:
        try:
            data = with_estimates(build(s))
            with self._lock:
                self._data[s] = data
        except Exception as e:
            log.warning("ratings for %s failed: %s", s, e)
            self._failed[s] = str(e)
        finally:
            self._building.discard(s)
        if self.on_ready:
            self.on_ready(s)


def rate(card: dict, ratings: dict | None) -> dict:
    if not ratings or not card:
        return {}
    r = ratings["cards"].get(norm(card["name"]))
    if r is None:
        for f in card.get("faces", []):
            r = ratings["cards"].get(norm(f["name"]))
            if r:
                break
    return r or {}
