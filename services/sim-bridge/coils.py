"""
Quality history of the coils made by the hot strip mill.

Each coil arrives once, when it is finished, with its thickness, F7 exit temperature (FDT)
and coiling temperature (CT) every few metres from head to tail. Coils of the simulation, of the
real plant and of a simulated PLC are kept in separate histories.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Callable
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


def _result(values: list[float], target: float | None, tolerance: float) -> dict[str, Any]:
    inside = None if target is None else sum(abs(v - target) <= tolerance for v in values)
    return {
        "mean": round(sum(values) / len(values), 4),
        "min": min(values),
        "max": max(values),
        "within_pct": None if inside is None else round(100 * inside / len(values), 1),
    }


def _grade(results: dict[str, Any], targets: dict[str, Any], limits: dict[str, Any]) -> str | None:
    """Grade the coil by its averages, like the HMI does. None when too little is known."""
    off = {n: abs(r["mean"] - targets[n]) for n, r in results.items() if r and targets[n] is not None}
    if any(off[n] > limits[n]["reject"] for n in off):
        return "reject"
    if any(off[n] > limits[n]["marginal"] for n in off):
        return "marginal"
    return "good" if len(off) == len(limits) else None


FIELDS = ("coil", "finished_at", "grade", "width_mm", "length_m", "weight_t", "targets", "spacing_m")


def summarize(coil: dict[str, Any]) -> dict[str, Any]:
    """Check one finished coil of the simulation and work out how well it met its targets."""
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
        results[name] = _result(values, target, limit["marginal"])
    return {
        "key": f"{coil['finished_at']}-{coil['coil']}",
        "source": "simulation",
        **{k: coil[k] for k in FIELDS},
        "results": results,
        "limits": LIMITS,
        "quality": _grade(results, coil["targets"], LIMITS),
    }


def summarize_plant(coil: dict[str, Any]) -> dict[str, Any]:
    """The same for a coil from signals, where anything may be missing."""
    limits, results = coil.get("limits") or LIMITS, {}
    for name in LIMITS:
        values = [_number(v) for v in coil["profile"][name] if v is not None]
        results[name] = _result(values, coil["targets"][name], limits[name]["marginal"]) if values else None
    return {
        # Coil numbers of a plant may be any text, so they are not part of the address.
        "key": f"{coil['source']}-{coil['finished_at']}",
        "source": coil["source"],
        **{k: coil[k] for k in FIELDS},
        "results": results,
        "limits": limits,
        "quality": _grade(results, coil["targets"], limits),
    }


class CoilHistory:
    """The latest coils, kept in a file (one per line) when a path is given."""

    def __init__(self, path: Path | None = None,
                 summarize: Callable[[dict[str, Any]], dict[str, Any]] = summarize) -> None:
        self.path = path
        self.summarize = summarize
        self.coils: dict[str, dict[str, Any]] = {}
        self._lines = 0
        if path and path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                self._lines += 1
                try:
                    coil = json.loads(line)
                    self._keep({**self.summarize(coil), "profile": coil["profile"]})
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
        record = {**self.summarize(coil), "profile": coil["profile"]}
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
