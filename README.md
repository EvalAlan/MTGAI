# MTGAI

A companion app for **MTG Arena on Linux**. It runs in the background and serves a web panel (made for a
second monitor) at **http://127.0.0.1:47380/** with:

- **Live advice** at each key decision in games and drafts, from an AI you're already signed in to
  (the Codex, Claude Code or Antigravity CLI; no API key), next to an instant rules-based read of the board.
- **Match history and stats**: record by deck, event and opponent colors, play/draw, mulligans, insights.
- **Your decks** with per-card win rates, matchups and missing cards.
- **A deck builder** over every Arena card, with your collection, wildcard costs, and Arena import/export.
- **Meta decks** priced in *your* wildcards, filterable by colors and "can I craft it".
- **Gold & rewards**: what's left to earn today, event value at your win rate, and a spending plan.
- **Your collection** and set mastery, read from the running game (read-only).
- **Card images everywhere**, with hover previews and a card inspector.
- **It learns from you**: every game and draft review adds a lesson, and MTGAI condenses them into a personal
  **playbook** that goes into every later piece of advice. It also tracks how often you follow the advice and
  how those games went, and how lost each game was when you conceded.
- **It keeps itself current**: meta decks refresh daily, and a new Arena set is picked up within the hour
  (its 17lands ratings, fresh meta decks, a notice in the panel).

It only reads: Arena's log file, Arena's local card database, and (optionally) Arena's memory. It never
clicks, types or changes anything in the game.

![Live tab: the AI's advice with its token use, the decision with castable cards in green, and the Quick read naming the opponent's meta deck and the rest of its list](docs/images/live.jpg)

> MTGAI is unofficial Fan Content permitted under the Fan Content Policy. Not approved/endorsed by Wizards.
> Portions of the materials used are property of Wizards of the Coast. ©Wizards of the Coast LLC.

## Quick start

```sh
git clone https://github.com/EvalAlan/MTGAI.git
cd MTGAI
python3 -m mtgai --open        # panel at http://127.0.0.1:47380/
```

You need:

1. **Linux** with MTG Arena installed through Steam (Proton) or a Wine prefix under `~/Games`.
2. **Python 3.12+** (standard library only; 3.14 adds the optional Scry 2 history import).
3. In Arena: **Options → Account → Detailed Logs (Plugin Support)** turned on.
4. For AI advice, one of these CLIs installed and logged in:
   - [Codex CLI](https://github.com/openai/codex) (`codex login`, uses a ChatGPT subscription), the default;
   - [Claude Code](https://docs.anthropic.com/en/docs/claude-code) (`claude`, uses a Claude subscription);
   - [Google Antigravity](https://antigravity.google)'s CLI (`agy`, uses your Google account; Gemini by default).

   Without any of them, run with `--provider none`: everything except the AI answers still works.

Optional: `grim` (Wayland screenshots) so the AI can read the pack in Premier/Traditional drafts, where Arena
doesn't log the pack before you pick.

See **[docs/install.md](docs/install.md)** for autostart with systemd, the personal context file and
troubleshooting.

## What each tab does

| Tab | What you get |
| --- | --- |
| **Live** | Between games, a home screen: season countdown, ranks and season goals, rewards and quests left, what to spend tokens on, your form, your playbook and how fresh the data is. In a game or draft: the current game (life, board, hand, stack, decision) or draft pick as card images, with castable cards in green and the card the AI suggests in gold. Advice in four lines: **DO / WHY / WATCH / NEXT**, with a full turn as a numbered list of steps. Also a deck tracker with draw odds and the removal you have left, the opponent's possible tricks, the opponent's meta archetype from the cards they show, opponent card predictions, mulligan land odds, Bo3 sideboarding, AI-built 40-card decks from your draft or Sealed pool, post-game reviews, and what's left to earn today. |
| **History** | Your playbook (what MTGAI has learned about your play), advice tracking (how often you follow each kind of advice, and your record when you do), your concessions by how lost the game was, your record overall, last 10, on the play vs on the draw, after a mulligan, short vs long games; by deck, event and opponent colors; daily chart and activity calendar; rank through the season; insights; matchups against each meta deck; drafts with pick-by-pick replays and an AI draft review; searchable match list with CSV export, and a match view with a life chart and a turn-by-turn timeline of both players' plays. |
| **Decks** | Each Arena deck (with its cover art) with record, play/draw split, curve and land-drop odds, per-card win rate (games you drew it vs didn't), matchups, cards you face most, missing cards and legality. AI deck review with every suggested card checked against your collection. Save any deck as a picture to share. |
| **Deck builder** | Search all Arena cards by text, colors, type, mana value, rarity, set, format and ownership. Live curve, land-count advice and land-drop odds, legality, copy limits, Brawl color identity, and wildcards needed vs owned. Save, import Arena lists, export to Arena, Brawl commanders, AI review, and **✨ AI build**: the best deck from your collection for the colors, strategy, curve and card types you pick, plus upgrades priced in wildcards (in Brawl, around a commander you pick). |
| **Meta decks** | Top archetypes per format (Standard, Historic, Explorer, Alchemy, Timeless, Brawl, Historic Brawl) with meta share, how much you own, wildcards needed by rarity, "craftable now", and your record against each. Open any list in the builder. |
| **Gold & rewards** | Gold, gems, wildcards, vault, packs, tokens, set mastery, a 7-day gold chart, daily/weekly win rewards and quests left, event expected value at your own win rate, your event history, and an AI spending plan. |
| **Collection** | Set completion by rarity, what to craft next with your wildcards, wildcards needed for your decks, which set's packs are most likely to give you cards you need, and a card browser. |
| **Search** | **Ctrl+K** anywhere: jump to any card, deck, meta deck or page. |
| **Settings** | Turn each automatic AI trigger on or off, and optional desktop notifications; download and refresh meta decks, 17lands ratings, card images and your collection; optional 17lands upload. |

**Pop out** opens a narrow **mini panel** as an overlay that stays on top of Arena, even fullscreen: the advice, life totals, your hand, the
opponent's likely deck and your library odds, nothing else. In drafts it shows the top of the pack and the AI's pick.
Drag it by its bar (◀ ▶ change screens), ◐ makes it see-through, × hides it; bind `mtgai overlay` to a key to hide and show it.
Settings can make it a normal window instead.

| In a game | In a draft |
| --- | --- |
| <img src="docs/images/mini-game.jpg" width="330" alt="Mini panel in a game: the advice, life totals, hand with castable cards in green, the opponent's likely meta deck and library draw odds"> | <img src="docs/images/mini-draft.jpg" width="330" alt="Mini panel in a draft: the AI's pick with its reasons, and the top six cards of the pack ranked by 17lands win rate"> |

Click any card image or underlined card name to open the **card inspector**: rules text, faces, copies
owned, your win rate when you draw it, opponents' win rate when they show it, legality, 17lands rating and
which of your decks use it.

Full guide: **[docs/features.md](docs/features.md)**.

## Screenshots

| | |
| --- | --- |
| ![Home: season, ranks, rewards left, token advice, your form, playbook highlights and data freshness](docs/images/home.jpg) | ![Your playbook: what MTGAI learned from your game and draft reviews, added to every piece of advice](docs/images/playbook.jpg) |
| ![Meta decks: top archetypes with meta share, cards owned and wildcards needed, for Standard through Historic Brawl](docs/images/meta.jpg) | ![A meta deck in detail, missing copies dimmed](docs/images/meta-detail.jpg) |
| **Meta decks**: archetypes priced in your wildcards | **Meta deck detail**: what you're missing |
| ![Deck builder: card search with copies owned, deck stats, curve, land-count advice and the wildcards to craft it](docs/images/builder.jpg) | ![Decks: record, play/draw split and the visual decklist](docs/images/decks.jpg) |
| **Deck builder** | **Decks** |
| ![Gold and rewards: wallet, mastery, free rewards, quests, tips and event value](docs/images/economy.jpg) | ![History: record, play/draw, mulligans, daily chart and the season rank chart](docs/images/history.jpg) |
| **Gold & rewards** | **History** |
| ![Draft pick: the pack ranked by 17lands win rate and color fit, with the AI's pick in gold](docs/images/draft.jpg) | ![After the draft: the AI-built 40-card deck from your pool, with curve and sideboard](docs/images/draft-deck.jpg) |
| **Draft pick**: ranked pack and AI pick | **Draft deck**: 40 cards built from your pool |
| ![Deck builder AI build: a 40-card Limited deck from your latest draft pool, with its plan and sideboard swaps](docs/images/ai-build.jpg) | ![Collection: set completion by rarity and a card browser](docs/images/collection.jpg) |
| **✨ AI build**: a deck from your collection or, for Limited, your draft pool | **Collection** |
| ![Draft replay: each pick with the pack ranked, your pick and the AI's advice, plus an AI review of the draft](docs/images/draft-replay.jpg) | ![Card inspector: rules text, copies owned, win rates and legality](docs/images/inspector.jpg) |
| **Draft replay** and AI draft review | **Card inspector** |
| ![Deck tracker: what's left in your library and the chance to draw each card type and card next](docs/images/live-library.jpg) | ![Which packs to buy: the chance one pack gives a rare or mythic your decks still need, per set](docs/images/packs.jpg) |
| **Deck tracker**: your library and draw odds | **Which packs to buy** |
| ![Match detail: result, life chart and a turn-by-turn timeline with both players' lands, spells, attacks and losses side by side](docs/images/match.jpg) | ![Quick search (Ctrl+K): cards, decks, meta decks and pages from one box, with art and mana costs](docs/images/search.jpg) |
| **Match detail**: life chart and turn-by-turn timeline | **Quick search** (Ctrl+K) |

Player names are hidden and gold, gems, wildcards, records and win rates are blurred in these screenshots
(the panel's `?anon` mode).

## Privacy in one paragraph

Everything runs on your machine and the panel only listens on `127.0.0.1`. Your history lives in
`~/.local/share/mtgai/mtgai.db`. What leaves your machine: the current game or draft state (card names,
life totals, your options) and your `knowledge/*.md` file go to the AI provider you picked when it answers
a question; card names/ids go to Scryfall for images; MTGGoldfish, Aetherhub and 17lands pages are downloaded for
meta decks and draft ratings. No accounts, analytics or telemetry. Details:
**[docs/data-and-privacy.md](docs/data-and-privacy.md)**.

## Fair play

MTGAI gives advice; it never plays for you. Helpers like this are widely used in the Play queue, ladder and
regular events, but you are responsible for the rules of whatever you play: **don't use it in events that
ban outside assistance** (Arena qualifiers, championships and similar). Reading
the game's memory is read-only, like other trackers (Untapped, Scry 2), and can be turned off with
`"read_memory": false`.

## Documentation

- [Install and run](docs/install.md): requirements, autostart, updating, uninstalling, troubleshooting
- [Features](docs/features.md): every tab in detail
- [Configuration](docs/configuration.md): `config.json`, environment variables, file locations
- [Data and privacy](docs/data-and-privacy.md): what is read, stored and sent where
- [Architecture](docs/architecture.md): how it works inside, modules and database
- [HTTP API](docs/api.md): the local endpoints the panel uses
- [Development](docs/development.md): tests, replaying logs, contributing

## License

MIT, see [LICENSE](LICENSE). The memory reader is a port of [Scry 2](https://github.com/ShawnMcCool/scry-2)'s
MIT-licensed reader; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for that and for the data sources.
