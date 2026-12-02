# Install and run

## Requirements

| | |
| --- | --- |
| OS | Linux. Arena through Steam/Proton (app id 2141910, any Steam library) or a Wine prefix under `~/Games/*/`. Windows and macOS aren't supported (file locations and the memory reader are Linux-specific). |
| Python | 3.12 or newer, standard library only. 3.14+ also enables the optional Scry 2 history import (needs `compression.zstd`). |
| Arena | **Options → Account → Detailed Logs (Plugin Support)** on. Without it the log has no game or draft data. |
| AI (optional) | `codex` (OpenAI Codex CLI, logged in with `codex login`), `claude` (Claude Code, logged in) or `agy` (Google Antigravity CLI, signed in). |
| Screenshots (optional) | `grim`, for reading packs in human drafts on Wayland. |
| On-top mini panel (optional) | GTK 4, `gtk4-layer-shell` and WebKitGTK 6 (Arch: `gtk4-layer-shell webkitgtk-6.0`), and a compositor with layer-shell (COSMIC, KDE, Hyprland, Sway, niri; not GNOME). |

## Run by hand

```sh
git clone https://github.com/EvalAlan/MTGAI.git
cd MTGAI
python3 -m mtgai            # serve the panel at http://127.0.0.1:47380/
python3 -m mtgai --open     # ...and open it in your browser
```

Options:

| Option | Meaning |
| --- | --- |
| `--provider codex\|claude\|agy\|none` | Who answers (overrides the config). `none` = dry run, no AI calls. |
| `--port N` | Panel port (default 47380). |
| `--log FILE` | Follow a different log, e.g. a replay (see [development](development.md)). |
| `--config FILE` | Use another config file. |
| `-v` | Debug logging. |
| `state` | `python3 -m mtgai state` prints the current game/draft once and exits. |
| `overlay` | `python3 -m mtgai overlay` opens the on-top mini panel, or hides/shows it; bind it to a key. |

Start MTGAI before or after Arena; it follows `Player.log` and survives Arena restarts.

## Start automatically (systemd user service)

```sh
install -m 755 contrib/mtgai ~/.local/bin/mtgai
# edit MTGAI_DIR in ~/.local/bin/mtgai if your checkout isn't ~/src/MTGAI
cp contrib/mtgai.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now mtgai
```

Then:

```sh
systemctl --user status mtgai          # is it running?
systemctl --user restart mtgai         # after updating or changing the config
journalctl --user -u mtgai -f          # its log
systemctl --user disable --now mtgai   # stop autostart
```

## Tell the AI about yourself (optional)

Copy `knowledge/player.example.md` to `knowledge/player.md` and edit it (how you play, what kind of advice
you want). Every `*.md` in `knowledge/` except `*.example.md` is added to each AI question, so keep it about
the game: it is sent to OpenAI or Anthropic. `knowledge/*.md` is git-ignored.

`knowledge/sets/<SET>.md` holds set primers (shipped, e.g. `TRK.md`), and `knowledge/decks/*.md` your own
deck notes (git-ignored; start each with `# <Deck Name>` exactly as Arena names the deck). See
[features](features.md#how-the-ai-is-asked).

## First run

- **History**: built from `Player.log` as you play. If [Scry 2](https://github.com/ShawnMcCool/scry-2) is
  installed, its archive is imported once at startup, so history goes back as far as Scry 2 recorded.
- **Collection and mastery**: read from Arena's memory every 5 minutes while Arena runs, starting about a
  minute after Arena launches. Until the first read the collection views say so.
- **Card index**: built in about 2 seconds at startup from Arena's card database.
- **Card images**: images of the cards in your decks are fetched in the background after startup (about
  85 KB each); others load the first time you see them.
- **Draft ratings**: 17lands data for a set is downloaded (1-5 minutes) the first time you draft it. For a
  brand-new set 17lands may not have published its dataset yet; MTGAI then uses its card-ratings data from every
  draft format, refreshed daily. 17lands only gives a card a win rate once it has about 500 games, so for cards
  without one MTGAI estimates it, shown with a **~**: from the card's games-played win rate when 17lands has
  that (close), otherwise from how early drafters take it (rough). The AI is told which numbers are estimates.

## Update

```sh
cd MTGAI && git pull && systemctl --user restart mtgai
```

The database schema is created and extended automatically.

## Uninstall

```sh
systemctl --user disable --now mtgai
systemctl --user stop mtgai-overlay mtgai-17lands 2>/dev/null   # the Pop out overlay and the 17lands uploader, if running
rm ~/.config/systemd/user/mtgai.service ~/.local/bin/mtgai
rm -rf ~/.local/share/mtgai ~/.local/state/mtgai ~/.cache/mtgai ~/.config/mtgai   # your data, if you want it gone
rm -rf ~/.cache/mtga-draft                                                        # 17lands ratings cache
rm -f ~/.mtga_follower.ini                                                        # 17lands client token, if you shared games
```

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| "Waiting for MTGA's Player.log" | Arena isn't installed where MTGAI looks. Set `MTGA_PLAYER_LOG=/path/to/Player.log`. |
| "MTGA card database not found" | Set `MTGA_CARD_DB=/path/to/Raw_CardDatabase_*.mtga` (in `MTGA_Data/Downloads/Raw`). |
| Games or drafts never show up | Turn on **Detailed Logs** in Arena and restart Arena. |
| AI answers are errors | Run `codex`, `claude` or `agy` once in a terminal and sign in. Or pick another provider in the header. |
| "couldn't read the collection from Arena" | Usually Arena is still starting; it retries every 2 minutes. After an Arena update moves its internals the read fails cleanly; the rest of MTGAI keeps working. |
| Human-draft packs aren't read | Install `grim` and set `screenshot_output` to the monitor Arena is on (`grim -l` doesn't list outputs; use `wlr-randr` or your compositor's tools). |
| Some cards show as text, not images | They're Arena-only cards Scryfall doesn't have. |
