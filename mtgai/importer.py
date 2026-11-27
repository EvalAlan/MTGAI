"""Backfill history: Scry 2's raw event archive (read-only, incremental) and old Player logs."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from pathlib import Path

from .logtail import iter_file
from .recorder import Recorder

log = logging.getLogger("mtgai")
SCRY_DB = Path(os.path.expanduser("~/.local/share/scry_2/scry_2.db"))
SKIP = ("ClientToGreuimessage", "ClientToGremessage")


def _raw(blob) -> str:
    if isinstance(blob, bytes):
        try:
            import compression.zstd as zstd  # Python 3.14+
        except ImportError:
            return ""
        return zstd.decompress(blob).decode("utf-8", errors="replace")
    return blob or ""


def scry_available(path: Path = SCRY_DB) -> bool:
    return path.is_file()


def import_scry(rec: Recorder, path: Path = SCRY_DB, progress=None) -> int:
    """Feed every event Scry 2 archived since the last import. Returns the number of events."""
    if not path.is_file():
        return 0
    try:
        import compression.zstd  # noqa: F401
    except ImportError:
        log.warning("Scry 2 import needs Python 3.14+ (compression.zstd)")
        return 0
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    last = rec.s.get("scry_import_id", 0)
    n = 0
    rows = con.execute("select id, event_type, mtga_timestamp, raw_json from mtga_logs_events where id>? "
                       f"and event_type not in ({','.join('?' * len(SKIP))}) order by id", (last, *SKIP))
    with rec.s.batch():
        for rid, et, ts, blob in rows:
            try:
                obj = json.loads(_raw(blob))
            except ValueError:
                continue
            head = f"<== {et}(scry)" if et not in ("GreToClientEvent", "MatchGameRoomStateChangedEvent") else et
            try:
                rec.feed(head, obj, ts)
            except Exception:
                log.exception("scry event %s (%s) failed", rid, et)
            last = rid
            n += 1
            if progress and n % 2000 == 0:
                progress(n)
        if n:
            rec.s.con.execute("insert into kv(key, value, ts) values('scry_import_id', ?, datetime('now')) "
                              "on conflict(key) do update set value=excluded.value, ts=excluded.ts", (str(last),))
    con.close()
    return n


def import_log(rec: Recorder, path: Path, force: bool = False) -> int:
    """Feed a whole Player.log / Player-prev.log once (skipped if unchanged since the last import)."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return 0
    key = f"log_import:{path.name}"
    sig = [st.st_ino, st.st_size, int(st.st_mtime)]
    if not force and rec.s.get(key) == sig:
        return 0
    n = 0
    with rec.s.batch():
        for head, obj in iter_file(path):
            try:
                rec.feed(head, obj)
            except Exception:
                log.exception("log entry failed: %s", head[:80])
            n += 1
        rec.s.con.execute("insert into kv(key, value, ts) values(?, ?, datetime('now')) on conflict(key) do update "
                          "set value=excluded.value, ts=excluded.ts", (key, json.dumps(sig)))
    return n
