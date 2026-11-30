"""MTGAI's own database (~/.local/share/mtgai/mtgai.db): match and game history, decks, events
and their prizes, inventory over time, rank, quests and other account state read from Player.log.
Everything is local; nothing here is sent anywhere unless a question to the AI includes it."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "mtgai"

SCHEMA = """
create table if not exists kv (key text primary key, value text, ts text);
create table if not exists inventory (
  id integer primary key, ts text, gold int, gems int, wc_c int, wc_u int, wc_r int, wc_m int,
  vault real, wc_track int, tokens text, boosters text);
create table if not exists transactions (
  id integer primary key, ts text, source text, source_id text, gold int, gems int, boosters text, tokens text,
  cards text, unique (ts, source, source_id, gold, gems));
create table if not exists decks (
  deck_id text primary key, name text, format text, tile int, main text, side text, command text,
  updated text, last_played text, deleted int default 0);
create table if not exists deck_versions (
  deck_id text, ts text, hash text, main text, side text, primary key (deck_id, hash));
create table if not exists courses (
  course_id text primary key, event text, module text, wins int, losses int, deck_id text, deck_name text,
  deck_main text, deck_side text, pool text, joined text, updated text, entry_currency text, entry_fee int,
  prize_gems int, prize_gold int, prize_boosters text, claimed text);
create table if not exists matches (
  match_id text primary key, event text, format text, start text, end text, my_seat int, my_name text,
  opp_name text, deck_id text, deck_name text, deck_cards text, side_cards text, won int, games_won int,
  games_lost int, reason text);
create table if not exists games (
  match_id text, game_no int, on_play int, mulligans int, turns int, won int, opp_cards text, my_cards text,
  start text, end text, primary key (match_id, game_no));
create table if not exists gamelogs (
  match_id text, game_no int, log text, primary key (match_id, game_no));
create table if not exists ranks (
  id integer primary key, ts text, season int, c_class text, c_level int, c_step int, c_won int, c_lost int,
  l_class text, l_level int, l_step int, l_won int, l_lost int, c_pct real, l_pct real);
create table if not exists drafts (
  draft_key text primary key, event text, set_code text, kind text, start text, picks text, pool text);
create index if not exists games_match on games (match_id);
create index if not exists matches_start on matches (start);
"""


def jdump(x) -> str:
    return json.dumps(x, separators=(",", ":"), sort_keys=True)


def jload(s, default=None):
    if s in (None, ""):
        return default
    try:
        return json.loads(s)
    except ValueError:
        return default


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Store:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else DATA / "mtgai.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.con = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("pragma journal_mode=wal")
        self.con.execute("pragma synchronous=normal")
        self.con.executescript(SCHEMA)
        self.version = 0  # bumps on every write, so views can cache

    def x(self, sql: str, args=()):
        with self.lock:
            self.version += 1
            return self.con.execute(sql, args)

    def q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self.lock:
            return self.con.execute(sql, args).fetchall()

    def one(self, sql: str, args=()):
        r = self.q(sql, args)
        return r[0] if r else None

    def batch(self):
        """with store.batch(): many writes in one transaction (used by imports)."""
        store = self

        class _B:
            def __enter__(self):
                store.lock.acquire()
                store.con.execute("begin")

            def __exit__(self, et, ev, tb):
                try:
                    store.con.execute("rollback" if et else "commit")
                finally:
                    store.lock.release()
        return _B()

    # ── key/value ───────────────────────────────────────────────────────────
    def put(self, key: str, value, ts: str | None = None) -> None:
        self.x("insert into kv(key, value, ts) values(?,?,?) on conflict(key) do update set value=excluded.value, "
               "ts=excluded.ts", (key, jdump(value), ts or now_iso()))

    def get(self, key: str, default=None):
        r = self.one("select value from kv where key=?", (key,))
        return jload(r[0], default) if r else default

    def get_ts(self, key: str) -> str | None:
        r = self.one("select ts from kv where key=?", (key,))
        return r[0] if r else None
