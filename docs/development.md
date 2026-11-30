# Development

No dependencies beyond the Python standard library. No build step: edit, then restart
(`systemctl --user restart mtgai`, or rerun `python3 -m mtgai`). `web/panel.html` is read on every request,
so UI changes only need a browser reload.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

- Tests that need Arena's card database skip themselves when Arena isn't installed.
- Match replays need log fixtures in `tests/fixtures/` (git-ignored, because real logs contain player
  names). Without them those tests skip. To make fixtures from your own games with Scry 2 installed:

  ```sh
  python3 tools/scry_export.py --list
  python3 tools/scry_export.py <match id prefix> tests/fixtures/match_play_constructed.log
  ```

- The memory-reader test checks the PE export parser against Arena's own `mono-2.0-bdwgc.dll` when it's
  installed.

## Trying changes without playing

Replay a recorded log into a growing file, the way Arena writes it, and point a second instance at it:

```sh
python3 tools/replay.py tests/fixtures/match_play_constructed.log /tmp/replay.log --speed 20 &
XDG_DATA_HOME=/tmp/mtgai-test python3 -m mtgai --log /tmp/replay.log --port 47381 --provider none
```

`XDG_DATA_HOME` keeps the test history out of your real database. Open `http://127.0.0.1:47381/`.
`?static` renders the page once without live updates (handy for headless screenshots). `?anon` blurs gold, gems, wildcards,
records and win rates (including those the playbook quotes) and hides player names, and `?showdraft` shows the last draft and its deck build even when it's older than 3 hours.

## Conventions

- Read-only towards Arena: never write to its files, never write process memory, never send input.
- Keep `127.0.0.1` the default bind and keep the same-origin check on POST.
- Nothing personal in the repo: logs and fixtures stay git-ignored, and `knowledge/*.md` (except
  `*.example.md`) is ignored.
- External sites: identify as `MTGAI/1.0`, cache, and keep request rates low (Scryfall ≤ 10/s, MTGGoldfish and
  Aetherhub one page per 1.5 s and at most daily per format).
- Prompts ask the AI for the four labeled lines (DO / WHY / WATCH / NEXT), which `prompts.parse_answer`
  reads.

## Where to start

- A new decision trigger: `App.game_trigger` and the `triggers` default in `app.py`, a prompt in
  `prompts.py`, a label in the panel's `TRIG` map.
- A new log message: add `_on_<MessageName>` to `Recorder` (the name is the API call with `V2`-style
  suffixes removed).
- A new tab: a view method in `app.py` or a module, a route in `server.py`, a `renderXxxPage()` in the
  panel, and its name in `show()` and the nav.
