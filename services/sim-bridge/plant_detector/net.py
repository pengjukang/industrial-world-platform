"""The fault detector of the live data center: one small neural network for each family of machines (SST, battery converter,
battery container, coolant unit). Each looks at the last two minutes of what the machine itself measures, one value a second.
It sees neither the faults that were caused, nor alarms, nor status words such as the number of running modules.

Runs with NumPy only. train.py makes the weights.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import numpy as np

WEIGHTS = Path(__file__).with_name("weights.npz")
WINDOW = 120
EVERY = 5  # seconds between two looks
HOLD = 3  # looks in a row before a name is shown, or taken away
# The faults of each family, as components.FAULT_KINDS names them
CLASSES = {"sst": ("normal", "cooling"), "dcdc": ("normal", "module", "cooling"), "bms": ("normal", "cell", "cooling"), "cdu": ("normal", "pump", "strainer")}
NAMES = {
    "sst": {"cooling": "SST cooled badly"},
    "dcdc": {"module": "A converter module has stopped", "cooling": "Battery converter cooled badly"},
    "bms": {"cell": "Weak cell", "cooling": "Battery container has lost its cooling"},
    "cdu": {"pump": "Coolant pump has stopped", "strainer": "Strainer is clogging"},
}
# Measured values, as the condition history records them: what is taken off, and by what it is divided
SIGNALS: dict[str, dict[str, tuple[float, float]]] = {
    "sst": {"power_kw": (5000, 5000), "temp_c": (85, 40)},
    "dcdc": {"power_kw": (0, 2500), "temp_c": (60, 30), "loss_kw": (10, 15)},
    "bms": {"string_a": (0, 300), "cell_avg_mv": (3270, 200), "cell_min_mv": (3270, 200), "cell_max_mv": (3270, 200),
            "cell_avg_c": (35, 15), "cell_max_c": (35, 15), "cooling_kw": (30, 30)},
    "cdu": {"flow_lpm": (1000, 300), "temp_c": (50, 10), "power_kw": (700, 500), "pump_pct": (70, 30), "strainer_kpa": (60, 60)},
}
# What the sensors add: random from second to second
NOISE = {"power_kw": 15, "temp_c": 0.5, "loss_kw": 0.3, "string_a": 1.5, "cell_avg_mv": 1, "cell_min_mv": 2, "cell_max_mv": 2, "cell_avg_c": 0.3,
         "cell_max_c": 0.5, "cooling_kw": 1.0, "flow_lpm": 10, "pump_pct": 0.5, "strainer_kpa": 1.0}
# Differences that a small network would otherwise have to learn from large numbers
DERIVED: dict[str, Callable[[Mapping[str, np.ndarray]], list[np.ndarray]]] = {
    "sst": lambda v: [(v["power_kw"] / 1000) ** 2 / 50 - 1],
    "dcdc": lambda v: [np.abs(v["power_kw"]) / 1250 - 1],
    "bms": lambda v: [(v["cell_avg_mv"] - v["cell_min_mv"]) / 100, (v["cell_max_mv"] - v["cell_avg_mv"]) / 100, (v["cell_max_c"] - v["cell_avg_c"]) / 5,
                      np.abs(v["string_a"]) / 150 - 1],
    "cdu": lambda v: [],
}


def channels(family: str, values: Mapping[str, Any]) -> np.ndarray:
    """(signals, seconds), each of a size near 1."""
    v = {k: np.asarray(values[k], dtype=np.float64) for k in SIGNALS[family]}
    out = [(v[k] - middle) / size for k, (middle, size) in SIGNALS[family].items()] + DERIVED[family](v)
    return np.clip(np.stack(out), -8, 8).astype(np.float32)


def windows(x: np.ndarray) -> np.ndarray:
    """(looks, signals, window), one look every EVERY seconds from the first full window on."""
    return np.lib.stride_tricks.sliding_window_view(x, WINDOW, axis=1)[:, ::EVERY].transpose(1, 0, 2)


def _relu(x: np.ndarray) -> np.ndarray:
    return np.maximum(x, 0)


def _conv(x: np.ndarray, weight: np.ndarray, bias: np.ndarray, stride: int) -> np.ndarray:
    seen = np.lib.stride_tricks.sliding_window_view(x, weight.shape[2], axis=2)[:, :, ::stride]
    return np.einsum("ncto,kco->nkt", seen, weight, optimize=True) + bias[:, None]


class Detector:
    def __init__(self, file: Path = WEIGHTS) -> None:
        with np.load(file) as saved:
            self.w = {k: saved[k] for k in saved.files}
        self.alarm_at = {f: float(self.w[f"{f}.alarm_at"]) for f in CLASSES}

    def probabilities(self, family: str, x: np.ndarray) -> np.ndarray:
        """Of every class, for windows (looks, signals, window)."""
        w = {k: self.w[f"{family}.{k}"] for k in ("c1.weight", "c1.bias", "c2.weight", "c2.bias", "d1.weight", "d1.bias", "d2.weight", "d2.bias")}
        h = _relu(_conv(x, w["c1.weight"], w["c1.bias"], 2))
        h = _relu(_conv(h, w["c2.weight"], w["c2.bias"], 2))
        h = np.concatenate([h.max(2), h.mean(2), h[:, :, -1]], axis=1)
        z = _relu(h @ w["d1.weight"].T + w["d1.bias"]) @ w["d2.weight"].T + w["d2.bias"]
        p = np.exp(z - z.max(1, keepdims=True))
        return p / p.sum(1, keepdims=True)


class Alarm:
    """A fault is shown once it has led with enough probability HOLD looks in a row, and until all has looked normal as long."""

    def __init__(self, alarm_at: float) -> None:
        self.alarm_at, self.now, self._last, self._count = alarm_at, 0, 0, 0

    def add(self, p: np.ndarray) -> int:
        lead = int(p.argmax())
        if p[lead] < (self.alarm_at if lead else 0.5):
            self._last, self._count = -1, 0
        else:
            self._count = self._count + 1 if lead == self._last else 1
            self._last = lead
            if self._count >= HOLD:
                self.now = lead
        return self.now


def shown(p: np.ndarray, alarm_at: float) -> np.ndarray:
    alarm = Alarm(alarm_at)
    return np.array([alarm.add(row) for row in p], dtype=int)
