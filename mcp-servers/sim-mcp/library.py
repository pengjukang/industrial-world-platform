"""Search in the SST's specifications and control code, which scripts/build_library.py has collected."""

from __future__ import annotations

import json
import math
import os
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

PATH = Path(os.environ.get("FORGEWORLD_LIBRARY", Path(__file__).resolve().parents[2] / "library" / "library.json"))
MISSING = ("The specifications and the control code are not on this machine. They are collected with scripts/build_library.py. "
           "Answer from microgrid_handbook and say that the specifications were not available.")
PAGE = 6000  # characters, so that a small model keeps the overview
SOURCES = {
    "this_sst": "design basis, review and module specification of the 35 kV SST of this data center",
    "spec_pack": "design, hardware, plant, controls and test specifications of the 13.8 kV delta SST, another machine",
    "settings": "every setting of plant and controllers of the 35 kV SST of this data center, from src/pinn_sst/sst_params.py",
    "code": "control code of the 35 kV SST, in C and Python",
}


def _words(text: str) -> list[str]:
    found = []
    for word in re.findall(r"[A-Za-z]+-\d+\w*|[A-Za-z_]\w*|\d+(?:\.\d+)?", text):
        found.append(word.lower())
        if "_" in word:
            found += [p for p in word.lower().split("_") if p]
    return [w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w for w in found]


def source_of(entry: dict[str, Any]) -> str:
    return {"code": "code", "setting": "settings"}[entry["kind"]] if entry["kind"] != "document" else "this_sst" if entry["machine"].startswith("35 kV") else "spec_pack"


class Library:
    def __init__(self, data: dict[str, Any]) -> None:
        self.entries, self.files, self.compiler = data["entries"], data["files"], data["compiler"]
        self.version = f"model {data['commits']['model']}, specifications {data['commits']['specs']}, collected {data['built']}"
        self.by_id = {e["id"].lower(): e for e in self.entries}
        self.counts = [Counter(_words(self.text(e)) + 4 * _words(e["title"] + " " + e["id"])) for e in self.entries]
        self.sizes = [sum(c.values()) for c in self.counts]
        self.mean = sum(self.sizes) / max(1, len(self.sizes))
        self.spread = Counter(w for c in self.counts for w in c)

        self.settings = self._settings()

    def _settings(self) -> dict[str, str]:
        """The value that each parameter of the C controller starts with, and where it is given."""
        constants = {m[1]: m[2] for lines in self.files.values() for x in lines if (m := re.match(r"#define\s+(\w+)\s+([-\d.][\w.+-]*)", x))}
        found = {}
        for path, lines in self.files.items():
            for n, line in enumerate(lines, 1):
                for name, value in re.findall(r"\bp->(\w+)\s*=\s*([^;]+);", line):
                    if "default" in self.function_at(path, n):
                        value = re.sub(r"\b[A-Z_]{4,}\b", lambda m: constants.get(m[0], m[0]), value)
                        remark = line.partition("//")[2].strip() if line.count(";") == 1 else ""
                        found[name] = f"{value.strip()}{f' ({remark})' if remark else ''}, {path}:{n}"
        return found

    def text(self, entry: dict[str, Any]) -> str:
        return entry["text"] if entry["kind"] != "code" else "\n".join(self.files[entry["file"]][entry["line"] - 1 : entry["end"]])

    def search(self, query: str, source: str = "", count: int = 6) -> list[dict[str, Any]]:
        """Ranked with BM25: rare words of the question count most."""
        wanted = set(_words(query))
        scored = []
        for n, (entry, words) in enumerate(zip(self.entries, self.counts, strict=True)):
            if source and source_of(entry) != source:
                continue
            score = 0.0
            for w in wanted & words.keys():
                rare = math.log(1 + (len(self.entries) - self.spread[w] + 0.5) / (self.spread[w] + 0.5))
                score += rare * words[w] * 2.2 / (words[w] + 1.2 * (0.25 + 0.75 * self.sizes[n] / self.mean))
            if score > 0:
                scored.append((score, n))
        return [self._hit(self.entries[n], wanted) for _, n in sorted(scored, reverse=True)[:count]]

    def _hit(self, entry: dict[str, Any], wanted: set[str]) -> dict[str, Any]:
        numbered = [(n, x.strip()) for n, x in enumerate(self.text(entry).splitlines()[1:], entry["line"] + 1) if x.strip()]
        lines = [x for _, x in numbered]
        best = max(range(len(lines)), key=lambda i: len(wanted & set(_words(lines[i]))), default=0)
        line = numbered[best][0] if numbered else entry["line"]
        return {"id": entry["id"], "title": entry["title"], "about": entry["machine"], "where": f"{entry['file']}:{entry['line'] if entry['kind'] == 'setting' else line}",
                "says": (" | ".join(lines) if entry["kind"] == "setting" else " ".join(lines[best : best + 2]))[:350]}

    def read(self, name: str, part: int = 1) -> dict[str, Any]:
        name = name.strip()
        entry = self.by_id.get(name.lower()) or self.by_id.get(f"setting {name.lower().removeprefix('p.')}")
        lines = re.fullmatch(r"(.+?):(\d+)(?:-(\d+))?", name)
        if entry is None and lines:
            path = next((f for f in self.files if f.endswith(lines[1])), None)
            if path:
                first = max(1, int(lines[2]))
                last = min(len(self.files[path]), int(lines[3] or first + 80))
                entry = {"id": name, "title": path, "machine": "", "file": path, "line": first, "end": last, "kind": "code"}
        if entry is None:
            # A function by its own name, when it is the only one
            same = [e for e in self.entries if e["kind"] == "code" and re.split(r"[:.]", e["id"])[-1].lower() == name.lower().rstrip("()")]
            if len(same) != 1:
                near = [e["id"] for e in same] or [h["id"] for h in self.search(name)]
                return {"ok": False, "error": f"No section '{name}'", "did_you_mean": near}
            entry = same[0]
        text = self.text(entry)
        if entry["kind"] == "code":
            text = "\n".join(f"{n}: {x}" for n, x in enumerate(text.split("\n"), entry["line"]))
        pages = self._pages(text)
        part = min(max(1, part), len(pages))
        used = {n: self.settings[n] for n in re.findall(r"\bp->(\w+)", pages[part - 1]) if n in self.settings}
        if used and "ts_step" in self.settings:
            used["ts_step"] = self.settings["ts_step"]
        return {"id": entry["id"], "title": entry["title"], "about": entry["machine"], "where": f"{entry['file']}:{entry['line']}",
                "part": f"{part} of {len(pages)}", "version": self.version, "text": pages[part - 1],
                **({"settings_used": used, "step": "ts_step is the time in seconds between two runs of the controller"} if used else {})}

    @staticmethod
    def _pages(text: str) -> list[str]:
        pages = [""]
        for line in text.splitlines(keepends=True):
            if pages[-1] and len(pages[-1]) + len(line) > PAGE:
                pages.append("")
            pages[-1] += line
        return pages

    def function_at(self, path: str, line: int) -> str:
        inside = [e for e in self.entries if e["kind"] == "code" and e["file"] == path and e["line"] <= line <= e["end"]]
        return min(inside, key=lambda e: e["end"] - e["line"])["id"].rsplit(":", 1)[1] if inside else ""

    def trace(self, name: str) -> dict[str, Any]:
        """Where a variable, constant or function of the control code is set and where it is used."""
        word = re.compile(rf"(?<!\w){re.escape(name.strip())}(?!\w)")
        sets = re.compile(rf"(?<!\w){re.escape(name.strip())}(?!\w)(\[[^]]*\])*\s*([-+*/|&]?=(?!=)|\+\+|--)|#define\s+{re.escape(name.strip())}\b")
        groups: dict[str, list[str]] = {"set_at": [], "used_at": []}
        for path, lines in self.files.items():
            for n, line in enumerate(lines, 1):
                if word.search(line):
                    function = self.function_at(path, n)
                    groups["set_at" if sets.search(line) else "used_at"].append(f"{path}:{n}{f' in {function}' if function else ''}: {line.strip()[:160]}")
        total = {k: len(v) for k, v in groups.items()}
        if not sum(total.values()):
            return {"ok": False, "error": f"'{name}' does not occur in the control code. Names are case sensitive; find them with search_sst_library"}
        return {"name": name, "count": total, **{k: v[:25] for k, v in groups.items()},
                "compiler": [x for x in self.compiler if word.search(x)][:5], "version": self.version}


@lru_cache(maxsize=1)
def _load(path: str, changed: float) -> Library:
    return Library(json.loads(Path(path).read_text()))


def library() -> Library | None:
    """The collected library, read again when it was built anew."""
    try:
        return _load(str(PATH), PATH.stat().st_mtime)
    except OSError:
        return None
