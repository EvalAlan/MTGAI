#!/usr/bin/env python3
"""Rebuild a Player.log-style file for one past match from Scry 2's raw event archive
(~/.local/share/scry_2/scry_2.db, read-only). Used as replay data for testing mtgai.

  scry_export.py --list                 list matches
  scry_export.py MATCH_PREFIX OUT.log   write that match's events
"""
from __future__ import annotations

import argparse
import compression.zstd as zstd
import json
import os
import sqlite3
import sys

DB = os.path.expanduser("~/.local/share/scry_2/scry_2.db")
TYPES = ("GreToClientEvent", "ClientToGremessage", "MatchGameRoomStateChangedEvent")


def raw(blob) -> str:
    return zstd.decompress(blob).decode("utf-8", errors="replace") if isinstance(blob, bytes) else blob


def match_rows(con):
    for rid, blob, ts in con.execute("select id, raw_json, mtga_timestamp from mtga_logs_events "
                                     "where event_type='MatchGameRoomStateChangedEvent' order by id"):
        info = json.loads(raw(blob))["matchGameRoomStateChangedEvent"]["gameRoomInfo"]
        cfg = info.get("gameRoomConfig", {})
        yield rid, ts, cfg.get("matchId", ""), [p.get("eventId") for p in cfg.get("reservedPlayers", [])], \
            [p.get("playerName") for p in cfg.get("reservedPlayers", [])], bool(info.get("finalMatchResult"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("match", nargs="?")
    ap.add_argument("out", nargs="?")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = list(match_rows(con))
    if a.list or not a.match:
        for rid, ts, mid, ev, names, final in rows:
            print(ts, mid[:8], ev[0] if ev else "", "final" if final else "start")
        return
    mine = [r for r in rows if r[2].startswith(a.match)]
    if not mine:
        sys.exit("no such match")
    first = mine[0][0]
    last = max(r[0] for r in mine)
    # Events of the match: from its first room-state event until its final result (or the next match).
    nxt = [r[0] for r in rows if r[0] > last and not r[2].startswith(a.match)]
    end = last if any(r[5] for r in mine) else (nxt[0] - 1 if nxt else 1 << 62)
    with open(a.out, "w") as fh:
        q = (f"select event_type, raw_json, mtga_timestamp from mtga_logs_events where id between ? and ? "
             f"and event_type in ({','.join('?' * len(TYPES))}) order by id")
        n = 0
        for et, blob, ts in con.execute(q, (first, end, *TYPES)):
            head = "[UnityCrossThreadLogger]" + (f"{ts}: " if ts else "")
            if et == "ClientToGremessage":
                head += "==> ClientToGremessage "
            else:
                head += f"Match to X: {et}\n"
            fh.write(head + raw(blob).strip() + "\n")
            n += 1
    print(f"wrote {n} entries to {a.out}")


if __name__ == "__main__":
    main()
