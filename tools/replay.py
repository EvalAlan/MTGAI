#!/usr/bin/env python3
"""Write a recorded log into a fresh file gradually, like MTGA does, so `python3 -m mtgai --log DST`
can be tested live.

  replay.py SRC DST [--speed 20] [--max-gap 3] [--start-gap 3]

--speed divides the real gaps between entries (taken from their timestamps); --max-gap caps a gap.
"""
from __future__ import annotations

import argparse
import re
import time
from datetime import datetime

TS = re.compile(r"^\[(?:UnityCrossThreadLogger|Client GRE)\](\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--speed", type=float, default=20)
    ap.add_argument("--max-gap", type=float, default=3)
    ap.add_argument("--start-gap", type=float, default=3, help="seconds to wait before the first entry")
    a = ap.parse_args()
    entries, cur = [], None
    for line in open(a.src, encoding="utf-8", errors="replace"):
        m = TS.match(line)
        if m or line.startswith("[UnityCrossThreadLogger]") or line.startswith("[Client GRE]"):
            if cur:
                entries.append(cur)
            cur = [datetime.fromisoformat(m.group(1).replace("Z", "+00:00")) if m else None, line]
        elif cur:
            cur[1] += line
    if cur:
        entries.append(cur)
    open(a.dst, "w").close()
    time.sleep(a.start_gap)
    last = None
    with open(a.dst, "a") as out:
        for i, (ts, text) in enumerate(entries):
            if ts and last:
                time.sleep(min(a.max_gap, max(0.0, (ts - last).total_seconds()) / a.speed))
            last = ts or last
            out.write(text)
            out.flush()
    print(f"replayed {len(entries)} entries")


if __name__ == "__main__":
    main()
