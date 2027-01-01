"""Permanent record of what was proposed, decided and done: by the agent, and by people in the Studio.

One JSON object a line, only ever appended. Every line carries a checksum over itself and the line before it, so that
a changed or missing line shows. Nothing in the services can delete or edit it.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

KINDS = ("proposed", "approved", "declined", "stopped", "done", "failed", "refused", "command")
MOST_TEXT = 2000


def _checksum(before: str, entry: dict[str, Any]) -> str:
    return hashlib.sha256((before + json.dumps(entry, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()


def _short(value: Any) -> Any:
    """Long values are cut, so that one request cannot fill the disk."""
    if isinstance(value, str):
        return value if len(value) <= MOST_TEXT else value[:MOST_TEXT] + "…"
    text = json.dumps(value, ensure_ascii=False, default=str)
    return json.loads(text) if len(text) <= 2 * MOST_TEXT else text[:MOST_TEXT] + "…"


class ActionLog:
    """Without a file it keeps nothing, as in tests of other parts."""

    def __init__(self, file: Path | None = None) -> None:
        self.file, self.lock = None, threading.Lock()
        self._last = ""
        if file:
            self.open(file)

    def open(self, file: Path) -> None:
        self.file = file
        if file.exists():
            lines = file.read_bytes().splitlines(keepends=True)
            if lines and not lines[-1].endswith(b"\n"):  # power was lost while writing; the rest of the line starts a new one
                with file.open("ab") as out:
                    out.write(b"\n")
            self._last = next((e["sum"] for e in reversed(self._read()) if "sum" in e), "")

    def _read(self) -> list[dict[str, Any]]:
        if not self.file or not self.file.exists():
            return []
        found = []
        for line in self.file.read_text("utf-8", errors="replace").splitlines():
            try:
                entry = json.loads(line)
                found.append(entry if isinstance(entry, dict) else {"damaged": True})
            except ValueError:
                found.append({"damaged": True})
        return found

    def add(self, kind: str, by: str, action: str, *, id: str | None = None, **more: Any) -> str:
        """Returns the id that joins the lines of one action."""
        if kind not in KINDS:
            raise ValueError(f"Unknown kind '{kind}'")
        entry = {"at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "id": id or uuid.uuid4().hex[:12], "kind": kind,
                 "by": by, "action": action, **{k: _short(v) for k, v in more.items() if v is not None}}
        if not self.file:
            return entry["id"]
        with self.lock:
            entry["sum"] = _checksum(self._last, entry)
            self.file.parent.mkdir(parents=True, exist_ok=True)
            with self.file.open("a", encoding="utf-8") as out:
                out.write(json.dumps(entry, ensure_ascii=False) + "\n")
                out.flush()
                os.fsync(out.fileno())
            self._last = entry["sum"]
        return entry["id"]

    def intact(self) -> dict[str, Any]:
        """Whether every line is as it was written, and follows the one before it."""
        before = ""
        with self.lock:
            entries = self._read()
        for number, entry in enumerate(entries, 1):
            said = entry.pop("sum", None)
            if said != _checksum(before, entry):
                return {"ok": False, "lines": len(entries), "first_bad_line": number}
            before = said
        return {"ok": True, "lines": len(entries)}

    def latest(self, count: int = 50, by: str | None = None) -> list[dict[str, Any]]:
        """The last actions, newest first, with the lines of each joined."""
        with self.lock:
            entries = self._read()
        actions: dict[str, dict[str, Any]] = {}
        for entry in entries:
            if entry.get("damaged"):
                continue
            action = actions.setdefault(entry["id"], {k: entry[k] for k in ("id", "at", "by", "action")} | {"steps": []})
            for key, value in entry.items():
                if key not in ("id", "at", "by", "action", "kind", "sum", "detail"):
                    action[key] = value
            action["steps"].append({"at": entry["at"], "kind": entry["kind"], **({"detail": entry["detail"]} if "detail" in entry else {})})
            action["result"] = entry["kind"]
        found = [a for a in actions.values() if not by or a["by"] == by]
        return found[::-1][:count]
