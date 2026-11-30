# Architecture

MTGAI is one Python process (standard library only) with a few threads, an SQLite database and a
single-page web panel.

```
Player.log ──► logtail ──► games / drafts trackers ──► Snapshotter ──► analysis (rules-based read)
                  │                                          │
                  └──► recorder ──► store (SQLite) ◄── importer (Player-prev.log, Scry 2 archive)
                                      │
             stats · decks · economy · collection · library · meta   (views over the store)
                                      │
 memreader (collection, mastery) ─────┤
                                      ▼
          app (triggers, AI workers) ──► llm (codex / claude CLI) ──► prompts
                                      │
                         server (HTTP + Server-Sent Events) ──► web/panel.html
```

## Modules

| Module | Role |
| --- | --- |
| `logtail.py` | Follows `Player.log` (handles truncation when Arena restarts) and splits it into entries: `==> Request {json}`, `<== Response(id)` + JSON, and GRE/match-room messages. |
| `games.py` | `GameTracker` rebuilds the game from GRE messages (objects, zones, turn, players, pending decision, mulligans, opponent cards seen, Bo3 sideboarding). `Snapshotter` turns it into a plain dict: both sides, hand, stack, the decision and its options, and your library (deck list minus cards seen) with draw odds. |
| `drafts.py` | `DraftTracker` for Quick Draft (bot) packs, human drafts (picks logged after the fact) and Sealed pools; `DraftSaver` stores each draft for replay. |
| `analysis.py` | Instant rules-based read: pick ranking from 17lands ratings and color fit, signals and wheels; combat math, lethal and clock checks, possible opponent tricks. |
| `downloads.py` | Settings → Data & downloads: a one-at-a-time download queue (meta decks, ratings, card images, collection read) with progress events, and the hourly check that keeps ticked meta formats fresh and watches Arena's card database for new sets. |
| `learning.py` | Self-learning: lessons from game and draft reviews, condensed every few games into a personal playbook that's added to every prompt. |
| `adherence.py` | Advice tracking: scores each in-game recommendation against what you did (from the log) and sums it up across games. |
| `odds.py` | Hypergeometric draw odds: land drops, opening hands, mulligan keeps, recommended land counts. |
| `ratings.py` | Downloads and caches 17lands public data per set (game-in-hand win rate, ATA, IWD). |
| `cards.py` | Read-only access to Arena's card database: names, costs, types, text, faces, rarity. |
| `loc.py` | Arena's UI text: quest descriptions, precon deck names, event titles. |
| `recorder.py` | Turns log entries into history rows: matches and games (result, play/draw, mulligans, turns, cards seen), game timelines and life totals, decks and versions, events with fees and prizes, inventory snapshots and transactions, rank, quests, periodic rewards, formats, mastery level. |
| `store.py` | SQLite wrapper (WAL), tables and a key/value table. A version counter lets views cache until the next write. |
| `importer.py` | One-time backfill from `Player-prev.log` and incremental import from Scry 2's archive. |
| `stats.py` | Records, splits, insights, per-card performance, opponent prediction, drafts. |
| `decks.py` | Deck list and deck detail views. |
| `economy.py` | Wallet, gold trend, rewards and quests, season, event expected value (negative binomial for best-of-one, binomial for Traditional), event ROI, tips. |
| `collection.py` | The collection (from memory, or Scry 2's snapshot), missing cards and wildcards, set completion, format legality, curves. |
| `memreader.py` | Read-only memory reader (port of Scry 2's): finds `mono-2.0-bdwgc.dll` in `/proc/<pid>/maps`, resolves `mono_get_root_domain` from its PE exports, walks assemblies → class cache → `PAPA._instance`, then follows fields by name. `read_collection()` reads the `Cards` dictionary; `read_mastery()` reads the current `ProgressionTrack`. |
| `library.py` | One-entry-per-name index of all Arena cards, search, card inspector data, deck-builder storage, Arena-format import/export, deck analysis. |
| `images.py` | Scryfall lookup (Arena id, then name) and local image cache. |
| `autobuild.py` | AI deck building: ranks and caps your owned card pool for the request, writes the prompt, and parses and checks the answer (names, ownership, legality, deck size, upgrades). |
| `meta.py` | Metagame and decklist parsing for MTGGoldfish (Standard) and Aetherhub (other formats), daily cache, pricing each list in your wildcards, and naming the opponent's archetype from the cards they show. |
| `prompts.py` | The system brief and the text views of a game, draft, sideboard, review, deck review, gold plan, deck ideas and meta choice. |
| `llm.py` | Runs `codex exec` (read-only sandbox, no tools, empty working dir), `claude -p` (no tools) or `agy -p` (sandboxed, empty working dir; the brief goes at the top of the prompt because it has no system-prompt flag) as plain chat models; cancellable. |
| `app.py` | Wires everything: the log watcher, decision triggers, a main AI lane (newest decision wins) and a side lane for reports, background threads, views for the panel. |
| `overlay.py` | The **Pop out** overlay: a GTK 4 layer-shell window (overlay layer, no keyboard focus) with a WebKit view of `/?mini`; a second launch toggles it. Started in its own systemd user unit (`mtgai-overlay`) so it outlives MTGAI restarts. |
| `seventeen.py` | Optional 17lands upload: installs 17lands' own client into a venv, writes the client token file, runs it as the user unit `mtgai-17lands`. |
| `server.py` | `ThreadingHTTPServer` on 127.0.0.1: the panel, JSON endpoints, card images, and `/events` (Server-Sent Events). |
| `web/panel.html` | The whole UI in one file (no build step, no external scripts). |

## Threads

| Thread | Does |
| --- | --- |
| `watch` | Follows the log, feeds the trackers and recorder, refreshes the snapshot, fires triggers. |
| `worker` | The main AI lane: one question at a time; a newer decision cancels an unfinished one. |
| `side` | Reports (deck review, gold plan, deck ideas, meta choice, builder review), longer timeout, queued. |
| `backfill` | Startup import of `Player-prev.log` and Scry 2's archive. |
| `collection` | Every 5 minutes while Arena runs: memory read of the collection and mastery. |
| `card-index`, `images` | Build the card index; pre-fetch images of the cards in your decks. |
| `meta-<format>`, `ratings-<set>` | On-demand downloads. |

## Database

`~/.local/share/mtgai/mtgai.db`:

| Table | Rows |
| --- | --- |
| `kv` | Key/value state: screen name, formats, periodic rewards, quests, season, collection, mastery, reports (`report:<key>`), meta decks (`meta:<format>`), import cursors. |
| `inventory` | Inventory snapshots (gold, gems, wildcards, vault, wildcard track, tokens, boosters), written when values change. |
| `transactions` | Inventory changes with their source (event entry, prize, etc.). |
| `decks`, `deck_versions` | Your Arena decks (main, side, command zone) and their history. |
| `courses` | Events joined: entry fee, wins, losses, prizes. |
| `matches`, `games` | Results, format, deck, play/draw, mulligans, turns, cards seen by each side. |
| `gamelogs` | Per game: a timeline of what each side did (land, cast, attack, died, destroyed, exiled, milled, returned…) by turn, as grpIds, and life totals by turn. For the match view. |
| `ranks` | Rank snapshots. |
| `drafts` | Every draft seen: each pick's pack and your pick, and the pool (for replays). Per-pick AI advice is in `kv` as `pickadv:<draft key>`. |
| `builder_decks` | Decks saved in the deck builder. |

## Timestamps

`Player.log` header times are UTC. GRE messages carry Unix milliseconds; other API payloads use .NET ticks
(UTC). Each entry's own timestamp wins over the header.
