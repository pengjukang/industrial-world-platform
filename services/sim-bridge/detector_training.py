"""Training of the two fault detectors, as ordered in the Studio or by the agent. The work itself is done by
scripts/trainer.py on the machine outside the services, which shares the folder data/training with this one.

A newly trained network is only a candidate. It is used when a person puts it into use, and the one before is kept."""

from __future__ import annotations

import json
import logging
import shutil
import threading
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("uvicorn.error")
NETWORKS = {
    "sst_cases": "Detector of the SST test cases: 11 grid and 800 V faults, from the last 20 ms",
    "plant": "Detector of the live data center: faults of SSTs, battery converters, batteries and coolant units, from the last 2 minutes",
}
WORKING = ("simulating", "learning", "comparing")
PATIENCE_SEC = 20  # until an order that nobody has taken means that the worker is not installed
SILENT_SEC = 1800  # a worker that has said nothing for so long was ended from outside
NOT_INSTALLED = ("The order waits: the training worker is not installed on this machine. In the project folder run once: "
                 "python3 scripts/trainer.py install <a Python with PyTorch>")


def _read(file: Path) -> Any:
    try:
        return json.loads(file.read_text("utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("%s could not be read: %s", file, exc)
        return None


def _seconds_since(text: str) -> float:
    return (datetime.now(timezone.utc) - datetime.fromisoformat(text)).total_seconds()


def total(score: dict[str, Any] | None) -> dict[str, int] | None:
    """Both networks' scores in the same words."""
    if not score:
        return None
    if "network_total" in score:
        t = score["network_total"]
        return {"faults": t["faults"], "named_right": t["named_right"], "false_alarms": t["false_alarms"], "healthy_checks": t["machines"]}
    return {"faults": score["faults"], "named_right": score["named_right"], "false_alarms": score["runs_with_false_alarm"], "healthy_checks": score["runs"]}


def by_kind(score: dict[str, Any] | None) -> dict[str, list[int]]:
    """Fault -> named right, out of."""
    if not score:
        return {}
    parts = [(f"{f}.", p["by_kind"]) for f, p in score["network"].items()] if "network" in score else [("", score["by_kind"])]
    return {prefix + kind: [v["named_right"], v["runs"]] for prefix, kinds in parts for kind, v in kinds.items() if "named_right" in v}


def verdict(new: dict[str, Any], old: dict[str, Any] | None) -> tuple[bool, str]:
    a, b = total(new), total(old)
    said = f"names {a['named_right']} of {a['faults']} faults with {a['false_alarms']} false alarms in {a['healthy_checks']} checks"
    if b is None:
        return True, f"The new network {said}. There is none in use to compare with"
    better = (a["named_right"] > b["named_right"] and a["false_alarms"] <= b["false_alarms"]) or (
        a["named_right"] == b["named_right"] and a["false_alarms"] < b["false_alarms"])
    worse = a["named_right"] <= b["named_right"] and a["false_alarms"] >= b["false_alarms"]
    word = "Better" if better else "No better" if worse else "Mixed: better in one thing and worse in the other"
    return better, f"{word}: the new network {said}; the one in use names {b['named_right']} with {b['false_alarms']}"


class Training:
    def __init__(self, folder: Path, packaged: dict[str, Path], reload: dict[str, Callable[[], None]]) -> None:
        """`packaged`: where each network's weights and report lie that come with the software."""
        self.folder, self.packaged, self.reload = folder, packaged, reload
        self._lock = threading.Lock()

    def in_use(self, network: str) -> Path:
        mine = self.folder / "in_use" / network
        return mine if (mine / "weights.npz").exists() else self.packaged[network]

    def status(self) -> dict[str, Any]:
        order, status = _read(self.folder / "order.json"), _read(self.folder / "status.json") or {"state": "not run"}
        if order:
            waited = _seconds_since(order["ordered_at"])
            return {"state": "waiting", "network": order["network"], "runs": order["runs"],
                    **({"problem": NOT_INSTALLED} if waited > PATIENCE_SEC else {})}
        if status["state"] in WORKING:
            status["minutes_so_far"] = round(_seconds_since(status["started_at"]) / 60, 1)
            if _seconds_since(status["updated_at"]) > SILENT_SEC:
                return {**status, "state": "failed", "error": "The training worker stopped without a word"}
        return status

    def report(self) -> dict[str, Any]:
        networks = {}
        for network, about in NETWORKS.items():
            used, found = self.in_use(network), _read(self.folder / "candidate" / network / "comparison.json")
            entry: dict[str, Any] = {
                "about": about, "trained": (used / "weights.npz").exists(), "from": "trained here" if used != self.packaged[network] else "came with the software",
                "can_go_back": (self.folder / "previous" / network / "weights.npz").exists() or used != self.packaged[network],
            }
            if found:
                better, text = verdict(found["new"], found.get("in_use"))
                entry["candidate"] = {"id": found["id"], "trained_at": found["trained_at"], "better": better, "verdict": text,
                                      "test_plants": found["new"].get("plants") or found["new"].get("runs"),
                                      "new": total(found["new"]), "in_use": total(found.get("in_use")), "fixed_rules": self._rules(found["new"]),
                                      "by_kind": {"new": by_kind(found["new"]), "in_use": by_kind(found.get("in_use"))}}
            networks[network] = entry
        return {"training": self.status(), "networks": networks,
                "about": "Learned from and tested on simulated plants only. A new network is used only after a person puts it into use in the Studio."}

    @staticmethod
    def _rules(score: dict[str, Any]) -> dict[str, int] | None:
        t = score.get("rules_total")
        return t and {"faults": t["faults"], "named_right": t["named_right"], "false_alarms": t["false_alarms"], "healthy_checks": t["machines"]}

    def order(self, network: str, runs: str) -> dict[str, Any]:
        with self._lock:
            if self.status()["state"] in ("waiting", *WORKING):
                raise ValueError("A training is already ordered or running")
            self.folder.mkdir(parents=True, exist_ok=True)
            new = self.folder / "order.json.new"
            new.write_text(json.dumps({"id": uuid.uuid4().hex[:12], "network": network, "runs": runs,
                                       "ordered_at": datetime.now(timezone.utc).isoformat()}), "utf-8")
            new.replace(self.folder / "order.json")
        return self.status()

    def stop(self) -> None:
        with self._lock:
            if (self.folder / "order.json").exists():
                (self.folder / "order.json").unlink(missing_ok=True)
            elif self.status()["state"] in WORKING:
                (self.folder / "stop").touch()
            else:
                raise ValueError("No training is running")

    def use(self, network: str, candidate: str) -> None:
        """Put the candidate into use, and keep what was used before."""
        with self._lock:
            place = self.folder / "candidate" / network
            found = _read(place / "comparison.json")
            if not found or found["id"] != candidate:
                raise ValueError("This newly trained network is not there any more")
            used, previous = self.folder / "in_use" / network, self.folder / "previous" / network
            shutil.rmtree(previous, ignore_errors=True)
            if used.exists():
                previous.parent.mkdir(parents=True, exist_ok=True)
                used.replace(previous)
            used.parent.mkdir(parents=True, exist_ok=True)
            report = _read(place / "report.json") or {}
            (place / "report.json").write_text(json.dumps(report | {"fresh_plants": found["new"]}), "utf-8")
            place.replace(used)
        self.reload[network]()

    def back(self, network: str) -> None:
        """To the network before, or to the one that came with the software."""
        with self._lock:
            used, previous = self.folder / "in_use" / network, self.folder / "previous" / network
            if not used.exists():
                raise ValueError("There is no earlier network")
            shutil.rmtree(used)
            if previous.exists():
                previous.replace(used)
        self.reload[network]()
