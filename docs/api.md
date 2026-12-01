# HTTP API

The panel talks to the local server with these endpoints. They're on `127.0.0.1` only and have no
authentication. POST requests must come from the panel's own origin (or have no `Origin` header). All
bodies are JSON.

## Live

| Method | Path | Returns / does |
| --- | --- | --- |
| GET | `/` | The panel. Query flags: `?static` (render once, no live updates), `?anon` (screenshots: hide player names, blur gold, gems, wildcards, records and win rates), `?card=<id or name>` (open the inspector), `?build=<saved deck id>`, `?meta=<archetype id>&fmt=<format>`, `?replay=<draft key>` (History: open a draft replay), `?deck=<deck id>` (Decks: open that deck), `?mini` (the pop-out mini panel). |
| GET | `/events` | Server-Sent Events. Message kinds: `full` (everything, on connect), `state` (game/draft snapshot), `status`, `advice` (current answer and recent history), `report` (a report changed), `data` (the database changed; `areas` says which). |
| GET | `/api/state` | Status, state, advice, history and reports in one object. |
| POST | `/api/ask` | Ask about the current spot now. |
| GET | `/api/home` | The home screen: season, rank, mastery, rewards and quests left, token plan, form, best deck, advice-follow rate, concessions, playbook, meta and ratings freshness, `notice` (new set or card-database update). |
| GET | `/api/match?id=` | One match: result, games (each with `timeline` by turn — `{turn, events: [{who: me/opp, kind, name, grp}]}` — and `life` `{me, opp}` as `[turn, life]` points), the cards each side showed, the opponent's likely `archetype`, and `opp_memory` (your other matches against the same player, or null). |
| GET | `/api/export/matches.csv` | Every match, one row per game, as CSV (opponent deck name when it was identified). |
| GET | `/static/<file>` | Bundled assets (the Mana symbol font and its CSS). |
| POST | `/api/notice` | Dismiss the current notice. |
| POST | `/api/playbook` | `{"action": "update"}` rewrites the playbook from new lessons now; `{"action": "reset"}` forgets it (lessons are kept). |
| GET | `/api/downloads` | Data & downloads status: current job and queue, per-format meta status, auto-updated formats, ratings per set, image cache, collection read. |
| POST | `/api/downloads` | `{"jobs": ["meta:Historic", "ratings:TRK", "images:owned" \| "images:meta" \| "images:decks" \| "images:new", "collection"]}` queues downloads; `{"stop": true}` stops the current one and clears the queue. Progress arrives as `downloads` events. |
| POST | `/api/auto_update` | `{"meta": ["Standard", ...]}` (formats kept fresh daily) and/or `{"new_card_images": true}`. |
| GET | `/api/17lands` | 17lands upload status: `enabled`, `installed`, `version`, `token_set`, `token_hint` (last 4 characters), `running`, recent client `log`. |
| POST | `/api/17lands` | `{"action": "token", "token": "..."}`, `{"action": "enable"}` or `{"action": "disable"}`. Installing is the download job `17lands:install`. |
| POST | `/api/notify` | `{"on": true\|false}`: desktop notifications when advice is ready. |
| POST | `/api/overlay` | The on-top mini panel overlay. `{"action": "open"}` (Pop out) starts a fresh one, replacing any open or hidden one; `"close"` closes it; `"toggle"` (default) starts it or hides/shows it; `{"action": "mode", "mode": "overlay"|"window"}` sets how it opens (and reopens it if it's open). Returns `{"ok", "opened"\|"toggled"\|"closed", "error"}`. |
| POST | `/api/screen` | Screenshot Arena and read the draft pack. |
| POST | `/api/provider` | `{"provider": "codex" \| "claude" \| "agy" \| "none"}` |
| POST | `/api/auto` | `{"on": true}` |
| POST | `/api/trigger` | `{"name": "attack", "on": false}` |
| POST | `/api/report` | `{"kind": "deck" \| "economy" \| "ideas" \| "build" \| "meta" \| "autobuild" \| "limited" \| "draftreview", "arg": ...}`. For `draftreview`, `arg` is a saved draft key. `arg` is the deck id, format, builder deck id or meta format; for `autobuild` it is `{format, colors, strategy, curve, types, focus, wildcards, sideboard, commander}` and the report carries `build: {deck, upgrades, issues}`. For `limited` it is `{ident, colors, splash, strategy, curve, focus}` where `ident` is the draft key or sealed course id from the Live state (`build_key` = `limited:<ident>`). Returns `{"ok", "key"}`; the answer arrives as a `report` event. |

## History, decks, economy, collection

| Method | Path | Returns |
| --- | --- | --- |
| GET | `/api/history` | Summary, insights, drafts, saved draft replays, rank history for the season (`ranks`), the last 300 matches, `advice_tracking` (follow rates and record by follow band), `concessions` (by how lost the game was), `learning` (the playbook and recent lessons), `matchups` (record by opponent meta deck). `summary.calendar` is matches per local day for 26 weeks. |
| GET | `/api/drafts` | Saved drafts: key, event, start, picks, record, review status. |
| GET | `/api/draft?key=` | One draft, pick by pick: pack ranked by score, your pick and its rank, the AI advice; summary, record, deck played, review report. |
| GET | `/api/decks` | Your Arena decks. |
| GET | `/api/deck?id=` | One deck in detail, plus its review report. |
| GET | `/api/economy` | Wallet, trend, rewards, quests, events, ROI, season, rank, plan, mastery, deck goals, plan report. |
| GET | `/api/collection` | Collection meta, set completion, deck goals, pack advice (`packs`), deck-idea reports. |

## Cards and the deck builder

| Method | Path | Returns / does |
| --- | --- | --- |
| GET | `/img/<grpId>` | Card image (JPEG), `/img/<grpId>_1` for the back face. 404 when Scryfall has none. |
| GET | `/img/n/<name>` | Redirects to `/img/<grpId>` for a card name. |
| GET | `/api/card?id=` or `?name=` | Inspector data. |
| GET | `/api/search` | Query: `q`, `colors` (e.g. `WU`), `mode` (`within`, `any`, `exact`), `type`, `cmc` (7 = 7+), `rarity` (e.g. `RM`), `set`, `fmt`, `owned` (`1` owned, `0` not owned, empty all), `sort` (`cmc`, `name`, `rarity`, `owned`), `offset`, `limit` (max 200). |
| GET | `/api/sets` | Set codes for the filter and the main formats. |
| GET | `/api/commanders?fmt=Brawl` | Your legal commanders, with color identity and how many of your owned, legal cards fit (`depth`, `lands`). |
| GET | `/api/builds` | Saved builder decks. |
| GET | `/api/build?id=` | One saved deck (and its review report). |
| GET | `/api/build/from_deck?id=` | An Arena deck converted to a builder deck (not saved). |
| POST | `/api/build/save` | Builder deck `{id?, name, format, main: [[grpId, n]], side, command, notes}`. Returns the saved deck. |
| POST | `/api/build/delete` | `{"id": ...}` |
| POST | `/api/build/analyze` | A builder deck. Returns curve, counts, illegal cards, too many copies, missing cards and wildcards, card info. |
| POST | `/api/build/parse` | `{"text": "<Arena decklist>"}`. Returns `{name, main, side, command, unknown}`. |
| POST | `/api/build/export` | A builder deck. Returns `{"text": "<Arena decklist>"}`. |

## Meta decks

| Method | Path | Returns / does |
| --- | --- | --- |
| GET | `/api/meta?fmt=Standard` | Archetypes priced in your wildcards, update status, your wildcards, the AI report. Starts a background update when the cache is over a day old. |
| GET | `/api/meta/deck?fmt=&id=` | One archetype as a builder deck. |
| POST | `/api/meta/refresh` | `{"fmt": "Standard"}`: update now. |
