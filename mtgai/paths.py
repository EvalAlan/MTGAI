"""Where MTGA's files live on this machine (Steam/Proton or Lutris-style Wine prefixes)."""
from __future__ import annotations

import glob
import os
import re
from pathlib import Path

APP_ID = "2141910"
LOG_REL = "steamapps/compatdata/{app}/pfx/drive_c/users/steamuser/AppData/LocalLow/Wizards Of The Coast/MTGA"
RAW_REL = "steamapps/common/MTGA/MTGA_Data/Downloads/Raw"
CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "mtga-draft"  # shared with the skills
STATE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "mtgai"
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "mtgai" / "config.json"


def steam_libraries() -> list[Path]:
    roots = [Path.home() / p for p in (
        ".local/share/Steam", ".steam/steam", ".steam/root",
        ".var/app/com.valvesoftware.Steam/.local/share/Steam")]
    libs: list[Path] = []
    for root in roots:
        vdf = root / "steamapps/libraryfolders.vdf"
        if vdf.is_file():
            for m in re.finditer(r'"path"\s+"([^"]+)"', vdf.read_text(errors="replace")):
                libs.append(Path(m.group(1).replace("\\\\", "\\")))
        if (root / "steamapps").is_dir():
            libs.append(root)
    seen, out = set(), []
    for lib in libs:
        key = os.path.realpath(lib)
        if key not in seen:
            seen.add(key)
            out.append(lib)
    return out


def find_log() -> Path | None:
    env = os.environ.get("MTGA_PLAYER_LOG")
    if env:
        return Path(env)
    for lib in steam_libraries():
        p = lib / LOG_REL.format(app=APP_ID) / "Player.log"
        if p.is_file():
            return p
    for d in glob.glob(str(Path.home() / "Games/*/drive_c/users/*/AppData/LocalLow/Wizards Of The Coast/MTGA")):
        if (Path(d) / "Player.log").is_file():
            return Path(d) / "Player.log"
    return None


def find_card_db() -> Path | None:
    env = os.environ.get("MTGA_CARD_DB")
    if env:
        return Path(env)
    cands: list[str] = []
    for lib in steam_libraries():
        cands += glob.glob(str(lib / RAW_REL / "Raw_CardDatabase_*.mtga"))
    cands += glob.glob(str(Path.home() / "Games/*/drive_c/Program Files/Wizards of the Coast/MTGA/MTGA_Data/"
                                         "Downloads/Raw/Raw_CardDatabase_*.mtga"))
    return Path(max(cands, key=os.path.getmtime)) if cands else None


def find_client_loc() -> Path | None:
    """Arena's UI text database (quest text, precon deck names, event titles)."""
    card_db = find_card_db()
    if card_db is None:
        return None
    cands = glob.glob(str(card_db.parent / "Raw_ClientLocalization_*.mtga"))
    return Path(max(cands, key=os.path.getmtime)) if cands else None
