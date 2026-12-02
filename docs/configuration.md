# Configuration

## config.json

`~/.config/mtgai/config.json` (or `$XDG_CONFIG_HOME/mtgai/config.json`). It's optional; changing the
provider, auto advice or triggers in the panel writes it. Any key you leave out uses the default.

```json
{
  "provider": "codex",
  "codex": {"model": null, "effort": "low"},
  "claude": {"model": "sonnet", "effort": "low"},
  "agy": {"model": "gemini-3.8-flash-low"},
  "host": "127.0.0.1",
  "port": 47380,
  "auto": true,
  "triggers": {"mulligan": true, "main": true, "attack": true, "block": true, "targets": true,
               "choices": true, "response": true, "draft": true, "deck": true, "sideboard": true,
               "review": true, "sealed": true},
  "read_memory": true,
  "scry_import": true,
  "screenshot_output": null,
  "overlay": {"edge": "right", "width": 380, "output": null, "opacity": 0.96, "mode": "overlay"},
  "auto_update": {"meta": ["Standard"], "new_card_images": true},
  "auto_screen_draft": true,
  "db_path": null,
  "timeout": 90
}
```

| Key | Default | Meaning |
| --- | --- | --- |
| `provider` | `"codex"` | `codex`, `claude`, `agy` (Antigravity) or `none` (no AI calls). |
| `codex.model` / `codex.effort` | `null` / `"low"` | Model and reasoning effort passed to `codex exec`. `null` = the CLI's default model. |
| `claude.model` / `claude.effort` | `"sonnet"` / `"low"` | Model and effort passed to `claude -p`. Low effort measured about a third fewer output tokens and faster answers with similar advice; `null` = Claude's default. |
| `agy.model` | `"gemini-3.8-flash-low"` | Model passed to `agy -p`. Note: Antigravity's CLI adds about 19k tokens of its own instructions to every call (measured), so it uses the most tokens per question of the three providers; `agy models` lists them (Gemini, plus Claude and GPT-OSS models through Antigravity). The low-effort Flash model answers in about 5 s; medium and high are slower but more careful. |
| `hard_effort` | `"medium"` | Reasoning effort for hard spots (lethal or a deadly swing back on board, a concede check, low life, a big board), about one decision in six. |
| `build_effort` | `"high"` | Reasoning effort for Draft and Sealed deck builds (no clock; about a minute). |
| `host` / `port` | `127.0.0.1` / `47380` | Where the panel listens. Keep `127.0.0.1` unless you know why: the panel has no login. |
| `auto` | `true` | Ask the AI automatically at the triggers below. Off = only when you press **Ask now**. |
| `triggers.*` | all `true` | `mulligan` (and play/draw), `main` (your main phases), `attack`, `block`, `targets`, `choices` (scry, surveil, etc.), `response` (opponent spells/attacks), `draft` (each pick), `deck` (deck build after a draft), `sealed`, `sideboard` (Bo3), `review` (after each game). |
| `seventeenlands` | `{"enabled": false}` | Upload your games to 17lands with their official client (set in Settings). The token lives in `~/.mtga_follower.ini`, not here. |
| `notify` | `false` | A desktop notification (`notify-send`) with the DO line when game or draft advice is ready; each replaces the last. Also in Settings. |
| `follow_plan` | `true` | At the attack step, and for a target or choice this turn's advice already named, show that plan instead of asking the AI again (about 1 in 6 questions in real games). **Ask now** still asks. |
| `read_memory` | `true` | Read the collection and set mastery from Arena's memory while it runs. |
| `scry_import` | `true` | Import history from Scry 2's archive at startup if it's installed. |
| `screenshot_output` | `null` | `grim` output name of the monitor Arena is on (e.g. `"DP-2"`). `null` = capture all outputs. |
| `auto_update` | `{"meta": ["Standard"], "new_card_images": true}` | Meta formats updated daily in the background, and whether new cards in your collection get their pictures fetched automatically (both set in Settings → Data & downloads). |
| `overlay` | right, 380 px | The **Pop out** mini panel: `mode` (`overlay` on top of Arena, or `window`, a normal window; also in Settings), and its starting place until you drag or resize it: `edge` (`right`/`left`), `width` in pixels, `output` (monitor; `null` = `screenshot_output`), `opacity` (0.3–1). |
| `auto_screen_draft` | `true` | In human drafts, screenshot automatically when a new pick starts. |
| `db_path` | `null` | History database path. `null` = `~/.local/share/mtgai/mtgai.db`. |
| `timeout` | `90` | Seconds before an AI answer is abandoned (reports get at least 180). |

## Environment variables

| Variable | Meaning |
| --- | --- |
| `MTGA_PLAYER_LOG` | Path to Arena's `Player.log`, if auto-detection doesn't find it. |
| `MTGA_CARD_DB` | Path to `Raw_CardDatabase_*.mtga`, if auto-detection doesn't find it. |
| `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`, `XDG_CACHE_HOME` | Standard base directories (see below). |

Auto-detection looks in every Steam library listed in `steamapps/libraryfolders.vdf` under
`~/.local/share/Steam`, `~/.steam/steam`, `~/.steam/root` or the Flatpak Steam directory (Proton prefix of
app 2141910), and in Wine prefixes under `~/Games/*/`.

## Files

| Path | What |
| --- | --- |
| `~/.config/mtgai/config.json` | Settings. |
| `~/.local/share/mtgai/mtgai.db` | History database (SQLite): matches, games, decks, events, inventory, saved builder decks, cached meta decks, reports. |
| `~/.local/state/mtgai/advice.jsonl` | Every AI prompt and answer (with token usage), for review. Past 20 MB it moves to `advice.jsonl.1` and a new log starts. |
| `~/.local/state/mtgai/screens/` | The last draft screenshot. |
| `~/.cache/mtgai/images/` | Card images and their Scryfall lookup index. Safe to delete. |
| `~/.cache/mtga-draft/` | 17lands ratings per set. Safe to delete. |
| `knowledge/*.md` (in the checkout) | Your personal context for the AI (see [install](install.md)). |
