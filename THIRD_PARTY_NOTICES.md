# Third-party notices

## Scry 2 (memory reader)

`mtgai/memreader.py` is a Python port of the read-only MTG Arena memory reader in
[Scry 2](https://github.com/ShawnMcCool/scry-2), used under the MIT License:

```
MIT License

Copyright (c) 2026 Shawn McCool

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Data and services used at runtime (not redistributed)

- **17lands** public datasets (draft ratings), licensed [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
  Downloaded on demand to your cache; not included in this repository.
- **Scryfall** API for card images. Images are fetched on demand and cached locally; see
  [Scryfall's API terms](https://scryfall.com/docs/api).
- **MTGGoldfish** public metagame pages for Standard in the Meta decks tab, read at most once a day.
- **17lands' uploader** (`seventeenlands`, github.com/rconroy293/mtga-log-client) is installed and run, unmodified,
  only if you turn on sharing in Settings.
- **Aetherhub** public Arena metagame pages and deck downloads for Historic, Explorer, Alchemy, Timeless, Brawl and
  Historic Brawl in the Meta decks tab, read at most once a day per format. Credit for the data goes to Aetherhub and its tracker users.
- **MTG Arena** local files (`Player.log`, card database, UI text) on your own machine.

## Wizards of the Coast

MTGAI is unofficial Fan Content permitted under the
[Fan Content Policy](https://company.wizards.com/en/legal/fancontentpolicy). Not approved/endorsed by
Wizards. Portions of the materials used are property of Wizards of the Coast. ©Wizards of the Coast LLC.
