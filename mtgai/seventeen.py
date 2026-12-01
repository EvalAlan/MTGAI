"""Optional upload of your games and drafts to 17lands, using 17lands' own open-source client
(the `seventeenlands` package, github.com/rconroy293/mtga-log-client) rather than a reimplementation.

MTGAI only installs that client into an isolated environment, writes your client token where the client reads it
(~/.mtga_follower.ini, readable only by you), and runs it in the background as the systemd user unit
`mtgai-17lands`, pointed at the same Player.log. Off by default; turned on in Settings."""
from __future__ import annotations

import configparser
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

VERSION = "0.1.44"  # the client release MTGAI installs (checked by hand; bump deliberately)
DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "mtgai"
VENV = DATA / "17lands-venv"
BIN = VENV / "bin" / "seventeenlands"
INI = Path.home() / ".mtga_follower.ini"
UNIT = "mtgai-17lands"


def _run(cmd: list[str], timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def installed() -> bool:
    return BIN.is_file()


def install() -> str:
    """Install the official client into its own virtual environment (uv when available, else venv + pip)."""
    VENV.parent.mkdir(parents=True, exist_ok=True)
    pkg = f"seventeenlands=={VERSION}"
    if shutil.which("uv"):
        steps = [["uv", "venv", "--quiet", str(VENV)], ["uv", "pip", "install", "--quiet", "--python", str(VENV / "bin" / "python"), pkg]]
    else:
        steps = [[sys.executable, "-m", "venv", str(VENV)], [str(VENV / "bin" / "pip"), "install", "--quiet", pkg]]
    for cmd in steps:
        r = _run(cmd, 300)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1] if (r.stderr or r.stdout).strip() else f"{cmd[0]} failed")
    if not installed():
        raise RuntimeError("the client didn't install")
    return f"17lands client {VERSION} installed"


def valid_token(tok: str | None) -> str | None:
    try:
        return str(uuid.UUID((tok or "").strip(), version=4)) if tok else None
    except ValueError:
        return None


def token() -> str | None:
    c = configparser.ConfigParser()
    try:
        c.read(INI)
        return valid_token(c.get("client", "token", fallback=None))
    except (configparser.Error, OSError):
        return None


def set_token(tok: str) -> None:
    t = valid_token(tok)
    if not t:
        raise ValueError("That isn't a 17lands client token (it looks like 1a2b3c4d-...; copy it from 17lands.com/account).")
    c = configparser.ConfigParser()
    if INI.is_file():
        c.read(INI)
    if "client" not in c:
        c["client"] = {}
    c["client"]["token"] = t
    fd = os.open(INI, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        c.write(fh)
    os.chmod(INI, 0o600)


def running() -> bool:
    return shutil.which("systemctl") is not None and _run(["systemctl", "--user", "is-active", "--quiet", UNIT]).returncode == 0


def start(log_path: Path | None) -> None:
    if not installed():
        raise RuntimeError("Install the 17lands client first.")
    if not token():
        raise RuntimeError("Enter your 17lands client token first.")
    if running():
        return
    if not shutil.which("systemd-run"):
        raise RuntimeError("needs systemd (systemd-run) to run in the background")
    cmd = [str(BIN)] + (["-l", str(log_path)] if log_path else [])
    _run(["systemctl", "--user", "reset-failed", UNIT])
    r = _run(["systemd-run", "--user", "--quiet", "--collect", f"--unit={UNIT}", "-p", "Restart=on-failure",
              "-p", "RestartSec=30", "--setenv=PYTHONUNBUFFERED=1", "--description=17lands upload (MTGAI)", *cmd])
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "systemd-run failed").strip())


def stop() -> None:
    if shutil.which("systemctl"):
        _run(["systemctl", "--user", "stop", UNIT])


def recent_log(n: int = 6) -> list[str]:
    """The client's last log lines (no token: the client only ever prints its first and last 4 characters)."""
    if not shutil.which("journalctl"):
        return []
    out = _run(["journalctl", "--user", "-u", UNIT, "-n", str(n * 3), "--no-pager", "-o", "cat"]).stdout
    return [ln for ln in out.splitlines() if ln.strip()][-n:]


CLIENT_LOG = Path.home() / ".seventeenlands" / "seventeenlands.log"
_GAME = re.compile(r"Completed game: \{'event_name': '([^']*)', 'match_id': '([^']*)'")
_PICK = re.compile(r"(?:Human )?[Dd]raft pick")


def uploaded() -> dict:
    """What the client has sent, from its own log files (the last 7 days): Limited vs Constructed matches and draft
    picks. 17lands' Event History only lists draft and sealed events, so Constructed games never show there."""
    lim, con, picks = set(), set(), 0
    for f in sorted(CLIENT_LOG.parent.glob(CLIENT_LOG.name + "*")):
        try:
            text = f.read_text(errors="replace")
        except OSError:
            continue
        for ev, mid in _GAME.findall(text):
            (lim if any(k in ev for k in ("Draft", "Sealed", "Cube")) else con).add(mid)
        picks += len(_PICK.findall(text))
    return {"limited": len(lim), "constructed": len(con), "picks": picks}


def status(enabled: bool) -> dict:
    t = token()
    return {"enabled": enabled, "installed": installed(), "version": VERSION, "token_set": bool(t),
            "token_hint": f"…{t[-4:]}" if t else None, "running": running(), "log": recent_log() if enabled else [],
            "uploaded": uploaded() if enabled else None}
