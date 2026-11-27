"""Follow MTGA's Player.log as it grows and yield its JSON entries.

Entries start with a "[UnityCrossThreadLogger]" or "[Client GRE]" line; the JSON body may begin on
that line or the next ones. An entry is emitted as soon as its JSON parses, so the last message
before MTGA waits on you isn't held back until the next log line arrives.
When MTGA restarts it moves Player.log to Player-prev.log and starts a new file; the tailer notices
(new inode or smaller size) and starts over, calling on_reset.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

ENTRY_START = re.compile(r"^\[(UnityCrossThreadLogger|Client GRE)\]")
JSON_START = re.compile(r"[\[{]")
MAX_ENTRY = 64 * 1024 * 1024
_dec = json.JSONDecoder()


def unwrap(obj):
    """Decode the payload/Payload/request wrappers, which are often JSON strings."""
    for _ in range(4):
        if not isinstance(obj, dict):
            return obj
        for key in ("payload", "Payload", "request"):
            if key in obj:
                v = obj[key]
                if isinstance(v, str):
                    try:
                        v = json.loads(v)
                    except ValueError:
                        return obj
                obj = v
                break
        else:
            return obj
    return obj


class EntryParser:
    """Turns log lines into (head, json) entries."""

    def __init__(self):
        self.buf: list[str] = []
        self.size = 0
        self.done = False  # current entry already emitted

    def _try(self):
        if self.done or not self.buf:
            return None
        blob = "".join(self.buf)
        m = JSON_START.search(blob)
        if not m:
            return None
        try:
            obj, _ = _dec.raw_decode(blob, m.start())
        except ValueError:
            return None
        self.done = True
        return blob[:m.start()], obj

    def feed_line(self, line: str):
        """Returns a list of finished entries (0, 1 or 2)."""
        out = []
        if ENTRY_START.match(line):
            e = self._try()
            if e:
                out.append(e)
            self.buf, self.size, self.done = [ENTRY_START.sub("", line, count=1)], len(line), False
        elif not self.done:
            self.buf.append(line)
            self.size += len(line)
            if self.size > MAX_ENTRY:
                self.buf, self.size, self.done = [], 0, True
        return out

    def poll(self):
        """Emit the pending entry if its JSON is already complete."""
        e = self._try()
        return [e] if e else []


def iter_file(path: Path):
    p = EntryParser()
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            yield from p.feed_line(line)
    yield from p.poll()


class Tailer:
    def __init__(self, path: Path, on_reset=None):
        self.path = Path(path)
        self.on_reset = on_reset
        self.fh = None
        self.inode = None
        self.pos = 0
        self.partial = ""
        self.parser = EntryParser()

    def _open(self) -> bool:
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return False
        if self.fh is not None and st.st_ino == self.inode and st.st_size >= self.pos:
            return True
        if self.fh is not None:
            self.fh.close()
            if self.on_reset:
                self.on_reset()
        self.fh = open(self.path, "rb")
        self.inode, self.pos, self.partial, self.parser = st.st_ino, 0, "", EntryParser()
        return True

    def read(self, max_bytes: int = 8 * 1024 * 1024) -> list[tuple[str, object]]:
        """New entries since the last call (reads at most max_bytes per call)."""
        if not self._open():
            return []
        self.fh.seek(self.pos)
        data = self.fh.read(max_bytes)
        self.pos += len(data)
        out = []
        if data:
            text = self.partial + data.decode("utf-8", errors="replace")
            lines = text.split("\n")
            self.partial = lines.pop()
            for line in lines:
                out += self.parser.feed_line(line + "\n")
        if self.partial and not self.parser.done and not ENTRY_START.match(self.partial):
            # The last line has no newline yet; use it if it completes the JSON.
            self.parser.buf.append(self.partial)
            e = self.parser._try()
            if e:
                out.append(e)
                self.partial = ""
            else:
                self.parser.buf.pop()
        out += self.parser.poll()
        return out

    def at_end(self) -> bool:
        try:
            return self.pos >= os.stat(self.path).st_size
        except FileNotFoundError:
            return True
