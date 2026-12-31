"""
Quality history of the coils made by the hot strip mill.

Each coil arrives once, when it is finished, with its thickness, F7 exit temperature (FDT)
and coiling temperature (CT) every few metres from head to tail.
"""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import Any

logger = logging.getLogger("uvicorn.error")

KEEP = 200
# How far a coil may be off target before the mill HMI grades it Marginal or Reject
# (Analytics.recordCoil in the HMI file).
LIMITS = {
    "thickness_mm": {"marginal": 0.02, "reject": 0.05},
    "fdt_c": {"marginal": 15, "reject": 25},
    "ct_c": {"marginal": 20, "reject": 35},
}


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Not a number: {value!r}")
    return value


def summarize(coil: dict[str, Any]) -> dict[str, Any]:
    """Check one finished coil and work out how well it met its targets."""
    if _number(coil["spacing_m"]) <= 0:
        raise ValueError("spacing_m must be positive")
    for key in ("coil", "width_mm", "length_m", "weight_t"):
        _number(coil[key])
    results = {}
    for name, limit in LIMITS.items():
        target = _number(coil["targets"][name])
        values = [_number(v) for v in coil["profile"][name] if v is not None]
        if not values:
            raise ValueError(f"No {name} readings")
        errors = [abs(v - target) for v in values]
        results[name] = {
            "mean": round(sum(values) / len(values), 4),
            "min": min(values),
            "max": max(values),
            "within_pct": round(100 * sum(e <= limit["marginal"] for e in errors) / len(errors), 1),
        }
    # Grade the coil by its averages, like the HMI does.
    off = {n: abs(r["mean"] - coil["targets"][n]) for n, r in results.items()}
    grade = "good"
    if any(off[n] > LIMITS[n]["marginal"] for n in off):
        grade = "marginal"
    if any(off[n] > LIMITS[n]["reject"] for n in off):
        grade = "reject"
    return {
        "key": f"{coil['finished_at']}-{coil['coil']}",
        **{k: coil[k] for k in ("coil", "finished_at", "grade", "width_mm", "length_m",
                                "weight_t", "targets", "spacing_m")},
        "results": results,
        "limits": LIMITS,
        "quality": grade,
    }


class CoilHistory:
    """The latest coils, kept in a file (one per line) when a path is given."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.coils: dict[str, dict[str, Any]] = {}
        self._lines = 0
        if path and path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                self._lines += 1
                try:
                    coil = json.loads(line)
                    self._keep({**summarize(coil), "profile": coil["profile"]})
                except (ValueError, KeyError, TypeError):
                    logger.warning("Skipping an unreadable line in %s", path)

    def _keep(self, coil: dict[str, Any]) -> None:
        self.coils[coil["key"]] = coil
        while len(self.coils) > KEEP:
            del self.coils[next(iter(self.coils))]

    @property
    def latest(self) -> str | None:
        return next(reversed(self.coils), None)

    def add(self, coil: dict[str, Any]) -> None:
        record = {**summarize(coil), "profile": coil["profile"]}
        if record["key"] in self.coils:
            return
        self._keep(record)
        if self.path is None:
            return
        try:
            self._save(record)
        except OSError:
            logger.exception("Could not save the coil history; keeping it in memory only")

    def _save(self, record: dict[str, Any]) -> None:
        assert self.path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self._lines >= 2 * KEEP:
            # Write a new file first, so a crash cannot lose the history.
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text("".join(json.dumps(c) + "\n" for c in self.coils.values()), "utf-8")
            temporary.replace(self.path)
            self._lines = len(self.coils)
            return
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record) + "\n")
        self._lines += 1

    def summaries(self) -> list[dict[str, Any]]:
        """Newest first, without the profiles."""
        return [{k: v for k, v in c.items() if k != "profile"} for c in reversed(self.coils.values())]
