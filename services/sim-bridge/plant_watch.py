"""The second neural fault detector at work on the live data center: every few seconds it looks at the last two minutes of
what each SST, battery converter, battery container and coolant unit measures."""

from __future__ import annotations

import importlib.util
import logging
from pathlib import Path
from typing import Any

import numpy as np

from blocks import block_of
from condition import SIGNALS, ConditionHistory, family

logger = logging.getLogger("uvicorn.error")
FOLDER = Path(__file__).parent / "plant_detector"

_spec = importlib.util.spec_from_file_location("plant_detector_net", FOLDER / "net.py")
net = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(net)


class PlantWatch:
    def __init__(self) -> None:
        self.detector: Any = None
        self.alarms: dict[str, Any] = {}
        self.said: dict[str, dict[str, Any]] = {}
        self._seen: tuple[int, int] = (0, 0)
        self.state = "not trained"

    def load(self, folder: Path) -> None:
        self.detector, self.alarms, self.said = None, {}, {}
        if (folder / "weights.npz").exists():
            try:
                self.detector = net.Detector(folder / "weights.npz")
            except (OSError, KeyError, ValueError) as exc:
                logger.warning("The detector of the live data center could not be read: %s", exc)
        self.state = "starting" if self.detector else "not trained"

    def look(self, history: ConditionHistory) -> None:
        """Called with every new record; looks once every few seconds."""
        seconds, known = len(history.rows), (id(history), history._count)  # noqa: SLF001
        if self.detector is None or known == self._seen or history._count % (net.EVERY * 10) != 1:  # noqa: SLF001
            return
        if self._seen[0] != id(history):
            self.alarms, self.said = {}, {}
        self._seen = known
        if seconds < net.WINDOW:
            self.state = "starting"
            return
        self.state = "watching"
        last = np.array([history.rows[i] for i in range(seconds - net.WINDOW, seconds)], dtype=float)
        columns = {(i, k): n for n, (i, k) in enumerate((i, k) for i in history.ids for k in SIGNALS[family(i) or ""])}
        for kind, classes in net.CLASSES.items():
            ids = [i for i in history.ids if family(i) == kind]
            x = np.stack([net.channels(kind, {k: last[:, columns[i, k]] for k in net.SIGNALS[kind]}) for i in ids])
            for i, p in zip(ids, self.detector.probabilities(kind, x), strict=True):
                alarm = self.alarms.setdefault(i, net.Alarm(self.detector.alarm_at[kind]))
                name = classes[alarm.add(p)]
                if name == "normal":
                    self.said.pop(i, None)
                else:
                    self.said[i] = {"id": i, "sst": block_of(i), "fault": name, "name": net.NAMES[kind][name], "probability": round(float(p[alarm.now]), 2)}

    def report(self) -> dict[str, Any]:
        return {
            "state": self.state, "found": sorted(self.said.values(), key=lambda f: f["id"]),
            "about": "Neural network on the last 2 minutes of each machine's measured values, trained on simulated runs of this model only. It knows "
            f"{sum(len(c) - 1 for c in net.CLASSES.values())} kinds of fault in SSTs, battery converters, battery containers and coolant units; an idle "
            "battery or converter shows none. It looks every 5 seconds and names a fault after three looks that agree.",
        }
