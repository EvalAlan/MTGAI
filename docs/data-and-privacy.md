# Data and privacy

MTGAI runs entirely on your computer. There are no MTGAI servers, accounts, analytics or telemetry.

## What it reads on your machine

| Source | How | Used for |
| --- | --- | --- |
| Arena's `Player.log` | Read-only, followed as it grows. Needs Detailed Logs. | Games, drafts, decks, inventory, events, quests, rewards, rank, mastery level, formats. |
| Arena's card database and UI text (`Raw_CardDatabase_*.mtga`, `Raw_ClientLocalization_*.mtga`) | Read-only SQLite. | Card names, text, types, rarities; quest and deck names. |
| Arena's memory (while it runs) | Read-only `process_vm_readv` on the `MTGA.exe` process, every 5 minutes. Nothing is written or injected. Turn off with `"read_memory": false`. | Your collection (Arena no longer logs it) and set mastery XP. |
| Scry 2's archive, if installed (`~/.local/share/scry_2/scry_2.db`) | Read-only. Turn off with `"scry_import": false`. | Backfilling history. |
| Your screen, during human drafts only | `grim` screenshot of the Arena output, when a pick starts or you press **Read pack**. | Letting the AI read the pack. |

The memory reader is a port of Scry 2's reader. It finds Arena's Mono runtime, walks from the `PAPA`
singleton to the inventory and mastery objects by class and field name, and copies a few values out. If an
Arena update changes those internals, the read fails cleanly and the rest keeps working.

## What it stores

Everything goes to local files listed in [configuration](configuration.md#files): the history database,
the advice log, cached images and ratings. The database also holds what MTGAI learns: lessons from reviews,
your playbook, advice tracking per game, and the board at each concession (all local; History → **Start over**
resets the playbook). Your opponents' in-game screen names appear in the history
database and the log, as they do in Arena's own `Player.log`. Delete those directories to remove everything.

## What leaves your machine

| To | When | What is sent |
| --- | --- | --- |
| **OpenAI** (via the Codex CLI), **Anthropic** (via Claude Code) or **Google** (via the Antigravity CLI), whichever you pick | When the AI answers a question (automatically at triggers, or when you ask) | A text description of the current game or draft: card names and text, life totals, zones, your options, cards the opponent showed, likely opponent cards, plus relevant record/deck/economy numbers for reports. Also the contents of `knowledge/*.md` and your **playbook** (the short list of lessons MTGAI learned from your reviews; see History). When the playbook is rewritten, the AI also gets your recent lessons and summary numbers: how often you follow the advice, your record by follow rate, your concession breakdown and record insights. Human-draft questions include the screenshot. Your screen name and opponents' names are not included. Your CLI's own account and data policies apply. Antigravity has no "don't save" option, so its one-off questions may appear in your Antigravity conversation history. |
| **Scryfall** (`api.scryfall.com`, `cards.scryfall.io`) | The first time each card image is needed | The card's Arena id or name. Images are then cached. |
| **MTGGoldfish** (`www.mtggoldfish.com`) for Standard, **Aetherhub** (`aetherhub.com`) for Historic, Explorer, Alchemy, Timeless, Brawl and Historic Brawl | Opening a format in Meta decks, your first Constructed game in a format whose lists aren't cached yet, the daily background update of the formats ticked in **Settings → Data & downloads**, or pressing Update there; at most once a day per format otherwise, and failures wait an hour before an automatic retry | Ordinary page requests for the metagame page and about 30 archetype pages (Aetherhub: their plain-text deck downloads), 1.5 s apart. |
| **17lands** (your games, only if you turn it on) | Settings → **Share your games with 17lands**: 17lands' own client uploads as you play | Your drafts, picks, decks and game results from Player.log, to your 17lands account (identified by your client token). 17lands publishes only anonymized aggregates. Off by default; **Turn off** stops it. |
| **17lands** (public datasets) | The first time you draft a set | Download of the public card-ratings dataset. For a new set without one yet, its card-ratings page data instead, refreshed daily. |

Requests use a generic `MTGAI/1.0` user agent and carry no personal data.

## The local panel

The panel listens on `127.0.0.1` only and has no login, so anything running on your computer can read it.
Button presses (POST requests) are only accepted from the panel's own origin, so other web pages can't
trigger actions.
