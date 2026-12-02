# Features

The panel has a header and eight tabs. The header shows gold, gems, wildcards (common/uncommon/rare/mythic),
daily wins left and unused tokens, plus switches for **Card images**, **Auto advice**, the AI provider,
**Read pack** (human drafts) and **Ask now**.

**Pop out** (header) opens the **mini panel** as a small overlay box on Arena's monitor: it stays on top of
every window, fullscreen Arena included, and never takes the keyboard, so Arena keeps focus. **×** on its
bar hides it; **Pop out** always opens a fresh one. To hide and show it, bind
`mtgai overlay` (or `python3 -m mtgai overlay`) to a key, for example Super+Shift+M. It runs on its own (systemd user
unit `mtgai-overlay`), so restarting or updating MTGAI leaves it open, and it reloads itself if its page stops
working. (It's a Wayland layer-shell window, `python3 -m mtgai.overlay`; where that isn't available, Pop out
opens a normal small browser window instead.) Drag the bar across its top to move it (let go past a screen's edge to move it to that screen), **◀** / **▶**
send it to the screen on the left or right, **◐** sets how see-through it is (it turns solid while the pointer is
over it), use **−** / **+** to make it
smaller or bigger, and **×** to hide it; it remembers the screen, where you put it and its size (`~/.local/state/mtgai/overlay.json`).
If you'd rather drag and resize it like any other window, choose **a normal window** under Pop out in
**Settings** (or `"mode": "window"` under `overlay` in the configuration): it moves freely between screens, but
fullscreen Arena covers it, so keep it on another screen or play Arena windowed.
The overlay shows with just the advice, the turn
and life totals, your hand (castable in green, advised in gold), warnings like lethal, the opponent's likely deck,
and your library odds. In drafts it shows the top-ranked cards of the pack. It updates live like the full panel;
**full panel ↗** opens the rest. You can also open it directly at `http://127.0.0.1:47380/?mini` (as a normal window), or toggle the
overlay with a keyboard shortcut bound to `mtgai overlay` (the launcher from [install](install.md); without it,
`python3 -m mtgai overlay` in the MTGAI folder). In COSMIC: Settings → Keyboard → Custom shortcuts, or add to
`~/.config/cosmic/com.system76.CosmicSettings.Shortcuts/v1/custom`:

```ron
{
    (modifiers: [Super, Shift], key: "m"): Spawn("/home/you/.local/bin/mtgai overlay"),
}
```
The starting side, width,
monitor and opacity (before you first move or resize it) are set under `overlay` in the [configuration](configuration.md).

<img src="images/mini-game.jpg" width="300" alt="Mini panel in a game"> <img src="images/mini-draft.jpg" width="300" alt="Mini panel in a draft">

Everywhere: hover a card image or an underlined card name for a large preview; click it for the
**card inspector**.

## Live

### Games

![A game in the Live tab: advice, the decision, and the opponent's likely meta deck](images/live.jpg)

- Life totals (with a bar that turns amber, then red, as it drops), hand/library counts, open mana and colors
  for both players. Lands show as chips; tapped ones are dimmed.
- **Game log** (folded under the board): this game turn by turn, both sides side by side, with a life chart. It's
  the same view as a finished match's timeline in History.
- **Decision**: what Arena is waiting for (an action, attackers, blockers, targets, a choice), with the
  options as card images. Cards you can cast or play right now have a **green** outline; cards you can't
  afford are greyed out.
- **Advice** in four lines:
  - **DO**: the action. A turn with several actions comes as a numbered list in the order to click them
    (land, spells with their targets, the attack, what to keep open);
  - **WHY**: the key reason;
  - **WATCH**: what the opponent is likely to do and what to play around;
  - **NEXT**: the plan for the next turn.

  The card the advice says to play is shown beside it and outlined in **gold** in your hand (only the DO line
  counts, and cards it tells you *not* to play aren't outlined).
- **Quick read** (instant, no AI): lethal checks (including "lethal on board" at the start of your turn and
  what an all-out attack would let swing back), the clock, attack and block math (first strike,
  deathtouch, flying/reach, trample and how much tramples over a chump), and in Limited the opponent's possible instant-speed tricks for
  their open mana. At a mulligan: the chance this hand hits its 3rd and 4th land drops on time, on the
  play and on the draw.
- **Concede check**: when the opponent's next attack kills you even after your best blocks, and you can't
  kill them first, the Quick read (and the mini panel) flags the game as likely lost, with what conceding
  costs here (nothing in Bronze, and in best of three it hides the rest of your deck before sideboarding).
  The AI then checks your outs (your hand, and the chance of drawing an answer from your library) and says
  **Concede** only when none are realistic; otherwise it gives the line that plays to your outs. It's a
  quick bound that ignores removal, lifegain and tricks, which is why the AI makes the call. On 31 recorded
  games it flagged 9 of 18 losses and none of the 13 wins.
- **Attack boosts**: the opponent's beginning-of-combat and "whenever you attack" pumps (for example +1/+0 and
  menace to one creature once their creatures total 8 power) are read from their cards' text and added to
  the attack math, since Arena's power shows only what's on the board now. Once a pump has resolved (their
  combat has started or they've attacked), Arena's numbers already include it, so it isn't added again.
  Creatures that grow whenever another creature enters (losing a -1/-1 counter, +1/+1 pumps) are counted too:
  the swing-back estimate says how big their attack gets if they cast up to two creatures from hand first. Menace needs two blockers. On your
  turn the Quick read says how much their next attack would get through if you keep everything back, and warns
  when tapping creatures (attacking, crewing, stationing) would make it lethal.
- **Protection tricks**: in Limited, when you're about to cast a spell or pick a target on your own turn, the
  instant-speed cards their open mana and colors allow are listed, with ones that could protect a creature in
  response (hexproof, indestructible, counterspells, bounce) first. The mini panel shows the top three.
- **Your answers**: on your own decisions, the removal in your hand and left in your library (with the chance to
  draw one), next to their biggest threats (power, flying and other evasion, and in Limited the 17lands rating).
  When you're about to target with your last removal in hand, it warns you and names the threats it might be
  needed for. Removal is recognized from the rules text (destroy, exile, damage, -X/-X, fight, edicts, and
  Auras that stop a creature attacking or blocking), so it works in any set.
- **Their deck** (Constructed): once the opponent has shown 2+ cards, MTGAI matches them against the cached
  meta lists for the format (MTGGoldfish or Aetherhub, see [Meta decks](#meta-decks)) and names the archetype, with how many
  of their cards match, your record against it, and the rest of its list as card images. Rare cards that only
  one archetype plays count for more than staples. The AI is told too.
- **You've played them before**: when the opponent's Arena name matches someone from an earlier match, a
  box lists your record against them, the deck they ran each time (the meta archetype when one fits, otherwise
  their colours), and every card they showed you. Click a row to open that match. The AI is told too.
  Arena's practice bot (Sparky) is left out. Match detail in History shows the same list under
  "Other matches against".
- **Likely in their deck**: cards that showed up alongside the opponent's cards in your past games
  against similar decks, with how often.
- **Your library**: what's left to draw (your deck minus every card of yours seen in hand, play, graveyard or
  exile), the chance your next draw is a land, creature, instant/sorcery or other card, the chance within two
  draws, and each card left with its next-draw chance, plus a tile for the removal still in it. The AI gets this too.

  ![The deck tracker: your library and draw odds](images/live-library.jpg)

- Board (tapped cards turned sideways), stack, hand, graveyards, command zones (Brawl), cards the opponent
  has shown this game and earlier games of the match.

AI advice is asked automatically at: mulligan and play/draw, your main phases, attacks, blocks, targets,
scry/surveil, library searches (tutors) and similar choices, responses to opponent spells or attacks, Bo3 sideboarding, and a
**post-game review** when a game ends. Each trigger can be turned off in **Settings**. A newer decision
replaces an unfinished answer. If you act before the main-phase plan arrives (casting a spell brings up a
target prompt), the plan is asked again once you are back in that main phase. A precombat main phase with
nothing castable and no land to play shows a short note instead of an AI call. The attack step, and a target the turn's advice already named, reuse
that advice instead of asking again (marked "this turn's plan (no AI call)"; turn off in Settings). Each answer
shows the tokens it used (Codex and Claude report them; repeated parts of the prompt are cached by the provider). Each question includes the advice already given earlier in the same turn, so
the plan stays consistent; if the AI changes it, it says what changed.

### Drafts

![Draft pick: the pack ranked, with the AI pick in gold](images/draft.jpg)

- Each pick ranked by **17lands** game-in-hand win rate, adjusted for your colors so far, with average
  pick taken (ATA), improvement when drawn (IWD), signals (what's flowing) and cards likely to wheel.
- The pack as card images in pick order, with the full numbers table folded underneath.
- At the end, an **AI deck build** from your pool:
  - 40 cards using only cards you drafted, with 17lands win rates in the card list;
  - checked against the pool and topped up or trimmed with basic lands;
  - shown as card images with the curve, the rest of the pool as the sideboard, and Bo3 sideboard tips.
  - **Rebuild with options…** lets you force colors, allow or forbid a splash, pick a strategy or curve, or
    add a focus ("play my bomb", "more removal").
  - **Open in deck builder** shows it there in the "Limited" format.
- Quick Draft packs are in the log. In Premier/Traditional drafts Arena only logs a pack after you pick, so
  MTGAI screenshots the screen (`grim`) and the AI reads the card names (automatic, or press **Read pack**).

![The AI-built 40-card deck after a draft](images/draft-deck.jpg)

### Sealed and Bo3

- **Sealed**: when the pool opens, the same AI deck build as for drafts, with **Rebuild with options…**.
- **Bo3 sideboarding**: between games, your deck and sideboard plus everything the opponent showed, and an
  AI suggestion for swaps.

### Today

Daily and weekly win rewards left (and their gold), open quests and unused tokens.

## History

- Tiles: all matches, last 10 and current streak, win rate on the play vs on the draw, kept 7 vs after a
  mulligan.
- Daily wins/losses chart, and an **activity calendar**: one square per day for the last 26 weeks, brighter for
  more matches, green or red by how the day went.
- **Rank this season**: Constructed and Limited rank as a step chart (hover for the rank at any time; a table
  view underneath).
- **Insights**: plain-language findings from your numbers (for example a big play/draw gap, mulligan
  results, your toughest matchup).
- Record by deck, by opponent colors and by event; short vs long games.
- **Matchups**: your record against each meta deck. Each Constructed opponent is named from the cards they showed,
  matched against the cached meta lists (two or more matching cards that make up at least half of what they showed).
  The same table is on each deck's page in **Decks**.
- Drafts and Sealed: record, colors, deck, rares, prize.
- **Draft replays**: every draft MTGAI saw, pick by pick.

  ![Draft replay with the AI's review](images/draft-replay.jpg)

  Each pack is ranked by 17lands win rate adjusted for
  your colors at that pick, with your pick outlined in green and the AI's advice in gold. A summary counts how
  often you took the top-rated card (only picks where your card has a rating) and followed the AI.
  Step with **← / →** or the pick strip. **Ask AI to review this draft** names the picks that cost you most and
  what to do differently next time.
- Match list with a filter (deck, opponent card, colors, event); each game shows play/draw, mulligans,
  turns and result. **Export CSV** downloads every match, one row per game, with the opponent's deck when it was
  named.
- **Match detail**: click a match for its result, each game's length, final life and the opponent's likely deck,
  a **life chart** (both players, turn by turn), and a **turn-by-turn timeline** with your plays and theirs side by
  side: lands, spells cast, attackers, and what died, was destroyed, exiled, countered, milled or returned. Card
  names show the card on hover; click one for the inspector (with a way back to the match). MTGAI records the
  timeline for every game from Nov 30, 2026 on, and for older games still in Arena's log; matches that have one
  are marked with a dot. Link straight to one with `?match=<id>`.

## Decks

- All your Arena decks with their cover-card art (filter by name or format; unplayed precons hidden by default).
- For the selected deck:
  - record and play/draw split;
  - lands and average mana value, the land count Frank Karsten's formula suggests for that curve, and the odds of a
    2–5-land opening hand and of hitting your 3rd and 4th land drops on the play and on the draw;
  - curve, card types and color pips;
  - your record against each opponent color pair, and **matchups**: your record against each meta deck.
- **Decklist** as card images grouped by type, with copies you don't own dimmed.
- **Missing cards** and the wildcards to craft them; cards not legal in the deck's format.
- **Card performance**: win rate in games where you saw each card (drawn or in your opening hand) vs games you
  didn't. The gap compares games of similar length, because you see more of your deck in long games and fast decks
  win the short ones (a raw comparison makes every card in an aggro deck look bad). Each gap is marked "likely
  real", "maybe" or "probably noise" (a Cochran-Mantel-Haenszel test), and the cards that stand out beyond chance
  are named above the table. For games from Nov 30, 2026 on it also shows win rate with the card in your kept
  opening hand and when you cast it. The AI deck review gets all of this.
- **Versions**: each list you've played the deck with, newest first, with your record and what changed (+/−
  cards). Appears once you've played two different lists.
- **Cards you face most** with this deck.
- **Ask AI to review this deck**: uses the record, card stats, matchups and your collection. Every card
  the AI suggests is checked: owned or not, legal or not, and how many wildcards it costs.
- **Edit a copy in the deck builder**, **Copy for Arena import**, and **Save as image**: the decklist as a PNG of
  card pictures with counts, to share (drawn in your browser from the cached images).
- **Deck ideas from your collection**: the AI's best deck per format from cards you own.

## Deck builder

- **Find cards** across every Arena card (one entry per card name):
  - search name, type and rules text;
  - colors (only these / any of these / exactly these), type, mana value, rarity, set;
  - "legal in" a format, cards you own / all / don't own;
  - sort by mana value, name, rarity or copies owned.
- Each result shows how many copies you own (green at 4) and how many are already in the deck.
- **Click** adds to the deck, **shift-click** to the sideboard, **right-click** opens the inspector.
- **Deck panel**:
  - name and format;
  - card count against the format's size, lands, average mana value, sideboard size;
  - curve and pips;
  - warnings for deck size, cards not legal in the format, more than 4 copies (1 in Brawl), with basic
    lands and "any number" cards exempt, and in Brawl cards outside the commander's colors;
  - the same land-count advice and land-drop odds as the Decks tab;
  - **To craft**: the wildcards needed by rarity, next to how many you have.
- Rows have **−/+**, **→SB / →MD**, and in Brawl formats **★** to make a card the commander.
- **Save**, **Open saved deck**, **New**, **Delete**.
- **Import**: paste Arena's export format (or one card per line, like `4 Card Name`). Lines it can't match
  are listed.
- **Export to Arena**: copies an Arena-format list to the clipboard, with a .txt download. In Arena,
  Decks → Import.
- **Ask AI to review**, with the same card checks as the Decks tab.
- **✨ AI build**: pick a format, colors (or let the AI choose), a strategy (aggro, midrange, control, tempo,
  ramp, combo), a curve, card types to favor, a free-text focus ("auras", "build around Ethereal Armor") and
  whether it may craft a few rares/mythics.
  - The AI gets your owned, legal, on-color cards, ranked for the request (cards seen in current meta lists,
    focus and type matches, curve fit, rarity) and capped at about 260 cards plus your lands.
  - It also gets a list of strong cards you don't own, taken from the current meta lists.
  - **Brawl and Historic Brawl**: pick a commander from your own legendaries (commanders in the current Brawl meta
    lists first, with their share, then those with the most of your rares/mythics in their colors) or let the AI choose; the commander's colors decide the card pool. Cards that appear in the
    Brawl meta lists (Aetherhub) are ranked higher in the pool, as in other formats.
  - It returns a full deck plus 3-8 upgrades priced in wildcards.
  - MTGAI checks the deck: unknown cards are dropped, copies you don't own and illegal cards are flagged, and
    the deck is topped up or trimmed to size with basic lands.
  - **Load this deck** puts it in the builder; **Apply** on an upgrade swaps those cards in.

![AI build in the deck builder: a 40-card Limited deck from the latest draft pool](images/ai-build.jpg)

Unsaved work is kept in the browser, so it survives a reload.

## Meta decks

- Top 30 archetypes for Standard, Historic, Explorer, Alchemy, Timeless, Brawl or Historic Brawl, with one sample
  list each:
  - **Standard** from MTGGoldfish's metagame pages (tournament results);
  - **Historic, Explorer, Alchemy, Timeless, Brawl and Historic Brawl** from Aetherhub's Arena metagame pages
    (best-of-one games from players using its tracker), because MTGGoldfish has few or no recent tournaments for
    those. Brawl decks are named after their commander, shown above the list and counted in the wildcard cost.
    Some formats have little data (Alchemy and Brawl often have only a handful of decks). Aetherhub names archetypes
    loosely ("Mono White" several times), so MTGAI adds each deck's showcase card: "Mono White (Ajani's Pridemate)".
- Each format updates at most once a day, when you open it or in the background (Settings → Data & downloads);
  **Refresh** forces an update.
- Each tile:
  - card art, name and colors;
  - meta share;
  - how much of the main deck you own;
  - wildcards needed by rarity, outlined in red where you're short;
  - **craftable now**, and flags for cards not on Arena or not legal;
  - your record against the archetype (games where the opponent showed 3+ of its cards);
  - key cards.
- **Filters**:
  - colors: only these / includes these / exactly these;
  - cost: craftable now, craftable with sideboard, or at most N rare+mythic wildcards;
  - owned 50/75/90%+;
  - name or card.
- **Sorts**:
  - **best for you**: meta share weighted by how much you own and how many rare/mythic wildcards you're
    short;
  - meta share, fewest wildcards, most owned, your record.
- Click a tile for the full list as card images (missing copies marked "need N"), main deck and sideboard
  costs, **Open in deck builder** and **Copy for Arena import**.
- **Ask AI which deck to build**: weighs the meta, your collection, wildcards and results.

### Home screen (Live tab, between games)

When no game or draft is running, or the last one has finished, the Live tab shows your day:

- the season countdown and your Constructed, Limited and mastery levels;
- in the last week of a season, **season goals**: play one ranked game if you haven't (the Play queue doesn't
  count), about how many ranked wins the next rank class is and what it adds to the season reward, or that the class
  you reached is locked in (rewards go by your highest rank). Steps per win are measured from your own rank history
  where it can, otherwise taken from public guides, so the win counts are estimates;
- daily and weekly win rewards and quests left;
- the best event for your entry tokens;
- your recent form;
- the top of your playbook;
- how fresh the meta decks and 17lands ratings are;
- a notice when Arena adds a new set.

A finished draft keeps showing its deck build for three hours. After that the home screen takes over, with a link back to the draft. The mini panel has a compact version.

### Your playbook: learning from your games (History tab)

Every post-game review and draft review saves its lesson. After every 5 new lessons, the AI rewrites a short personal playbook, with up to 5 points each for playing, drafting and your decks. It works from:

- the new lessons;
- the old playbook;
- your advice-tracking numbers;
- your concession breakdown;
- your record insights.

Each game review starts by saying what decided the game: **DRAWS** (mulligans, missing lands or creatures), **OPPONENT** (their deck or draw was just stronger) or **MISPLAY** (a named decision). Only misplays become playing rules, so bad luck doesn't turn into advice. Reviews don't see the playbook, so they judge each game on its own instead of repeating old lessons.

The playbook is added to every later prompt: game advice, picks and deck builds. Only the lines that apply go in: a game gets the PLAY lessons plus any lesson that names a card or deck in that game, and a pick gets the DRAFT lessons. That way the advice adapts to your habits and to the decks that keep beating you. You can read it, update it now, or start over (your lessons are kept). On first run it's seeded from your earlier reviews.

### New sets

Every hour MTGAI checks Arena's card database. If Arena patched it, MTGAI reloads, unless you're in a game or draft. When a new set appears, MTGAI:

- downloads its 17lands ratings, which fill in daily as people draft it;
- refreshes the meta decks you keep updated;
- shows a notice on the home screen.

### Advice tracking (History tab)

After each game, MTGAI compares every in-game recommendation it can check with what you actually did. It checks:

- **mulligans**, from your opening hand size;
- **attacks and blocks**, from which of your creatures attacked or blocked;
- **main-phase plays**, from whether you cast the cards it told you to that turn;
- **concessions**.

Each piece of advice is marked followed, partly followed or not followed. The History tab shows:

- your follow rate overall and for each kind of decision;
- your record in games where you followed most of the advice compared with games where you didn't;
- the most recent times you went another way.

Target choices, ordering and other prompts aren't checked. A vague instruction like "block with both flyers" counts as partly followed. You often go off-plan in games that are already lost, so treat the win rates as a trend over many games, not as proof. Everything stays local, in MTGAI's database.

### Your concessions (History tab)

When you concede, MTGAI records the board at that moment and sorts the concession into one of five kinds:

- **dead on board**: their next attack kills you even after your best blocks;
- **far behind**: they'd kill you in two or three attacks and you couldn't race, or there's a big life and board gap;
- **mana trouble**: 4 or more lands behind them, or 3 or fewer by turn 8;
- **very early**: turn 3 or before;
- **not clearly lost**: none of the above.

The History tab shows how your concessions split, and lists the ones that weren't clearly lost along with the board you gave up on. Only games still in Arena's log can be checked, so it grows as you play.

## Gold & rewards

- **Wallet**: gold and gems (with 7-day earned/spent), wildcards, vault progress, unopened packs and the
  wildcard track, draft/sealed tokens.
- **Set mastery**: level, XP in the level, premium or free track, orbs to spend, days left.
- 7-day gold chart.
- **Free rewards**: daily and weekly win rewards left and when they reset; quests with progress and a
  reroll hint when a 500-gold quest could become 750.
- Season end and your Constructed and Limited ranks.
- **Best use of your Draft (or Sealed) Tokens**: which event to spend them on, for the newest set. It compares
  Premier and Traditional Draft at your Limited win rate: gems and packs back, their value (packs at 200 gems),
  and how many games you'd get to play. When two events are within 10% on value, it picks the one with more games.
  It also says how much 17lands data MTGAI has for the set and whether a loss can cost you rank. Traditional is
  best of three, so your per-game win rate is converted to a match win rate first: at 25% per game you win
  about 16% of matches. Arena doesn't log which events are running, so check the event is open.
- **Best use of your gold and gems**: tips from your inventory, for example:
  - unused tokens and unopened packs;
  - whether Quick Draft is affordable;
  - gems towards Premier;
  - the wildcard track and the vault.
- **Ask AI for a full plan**.
- **Event value at your win rate**: entry, average wins, expected gems and packs back, and the % of a gem
  entry you get back, for Quick Draft, Premier, Traditional and Sealed. Prize tables are Arena's published
  payouts; check the event page, as they change.
- **Your events**: entry, record and prize for each paid event, with totals.
- **Wildcards to finish your decks**.

## Collection

![Collection: set completion and card browser](images/collection.jpg)

- Unique cards and copies, wildcards, and when the collection was last read.
- **Set completion** for the sets in Standard, by rarity (playsets and unique cards). Click a set to browse it.
- **What to craft next**: the Standard meta deck you're fewest rare and mythic wildcards from, how many you're
  short, and the next closest. When rares are your bottleneck and mythics pile up, it lists the mythics to craft
  first, since mythic wildcards can't be traded down.
- **Wildcards to finish your decks**, and saved deck ideas.
- **Which packs to buy**: for each set, the chance one pack's rare slot is a rare or mythic you still need for your
  recent decks, saved builder decks and the Standard meta decks you already own 60%+ of. Arena's duplicate
  protection is taken into account. When even the best set is a long shot, it says crafting is cheaper.

  ![Which packs to buy](images/packs.jpg)

- **Browse cards**: the same search as the deck builder, defaulting to cards you own. Click to inspect.

## Settings

- Turn each automatic AI trigger on or off.
- **Data & downloads**: fetch everything ahead of time so the tabs open without waiting. One download runs at a time,
  with progress and **Stop**; **Update everything** queues them all.
  - **Meta decks** per format: when each was last updated, **Update**, and **Keep fresh daily** (ticked formats
    update in the background once a day). If a source has no recent decks for a format, the reason is shown.
  - **17lands draft ratings**: the newest Standard sets and every cached set, with when they were downloaded.
  - **Card images**: pre-download pictures for your decks' cards, the meta decks' cards, or every card you own
    (about 3-4 cards a second; the first full run of a large collection takes 15-20 minutes). With **Download
    pictures of new cards automatically** on (the default), cards that enter your collection (packs, crafts,
    drafts) get their pictures fetched after the next collection read.
  - **Collection**: read it from Arena now instead of waiting for the 5-minute read.
- **Share your games with 17lands** (optional, off by default): installs 17lands' own open-source uploader
  (`seventeenlands`, into MTGAI's data folder), saves your client token from 17lands.com/account where that client
  reads it (`~/.mtga_follower.ini`, readable only by you), and runs it in the background (`mtgai-17lands`) on the
  same Player.log. You get 17lands' personal stats pages and add to the public data draft ratings come from.
  **Turn off** stops it.

## Quick search

Press **Ctrl+K** (or **/**, or **⌕ Search** in the header) to search everything from one box: pages, actions (Ask
now, Pop out, card images), your decks (with record), the meta decks of the format you last opened, and every Arena
card (by name first, then rules text; cards you own first). **↑ / ↓** and **Enter** open the result.

## Card inspector

- Large image (with **Flip** for double-faced cards), rules text and every face.
- Copies you own.
- **You, when drawn**: your win rate in games you drew it.
- **Opponents with it**: their win rate against you in games where they showed it.
- 17lands rating when the set's ratings are cached.
- Legality in Standard, Alchemy, Explorer, Historic, Timeless, Brawl and Historic Brawl.
- Your decks that run it.
- **+ Deck / + Sideboard** add it to the deck open in the builder; a link opens it on Scryfall.

### How the AI is asked

- **Thinking time.** Live advice uses the fast setting (`codex.effort`, `"low"`). Hard spots get `hard_effort`
  (`"medium"`): lethal or a deadly swing back on board, a concede check, low life or a big board. That's about
  one decision in six. Draft and Sealed deck builds have no clock and use `build_effort` (`"high"`).
- **Set and deck notes.** `knowledge/sets/<SET>.md` is a researched primer for a Limited set (mechanics, the
  best color pairs and commons from 17lands, underperformers). Games get its Rules section, picks its Format
  and Draft sections. `knowledge/decks/*.md` holds notes for one of your decks, matched by its `# Deck Name`
  title, and goes into games played with that deck.
- **Prompt cache.** The system prompt (coaching rules and your `knowledge/*.md`) is the same on every call, so
  the provider serves it from cache. Notes and playbook lines that change go at the top of the question.

