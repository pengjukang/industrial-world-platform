"""The fault detector: what it sees, and how it is evaluated, with NumPy only.

It looks at the last 20 ms (one period of the grid) of signals that a real plant measures too. It gets no breaker
positions, no controller alarms, and none of the values that only a simulation knows.

A bypassed SST module is not among its names: one of 72 moves these signals by less than their normal ripple (tried: 0 of
14 found). The SST's own count of modules shows it.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

WEIGHTS = Path(__file__).with_name("weights.npz")
SAMPLE_SEC = 0.0005
WINDOW = 40
CLASSES = ("normal", "sag", "unbalance", "harmonics", "weak_grid", "frequency", "grid_open", "earth", "bus_short",
           "feeder_short", "battery_short", "battery_off")
NAMES = {
    "normal": "Normal", "sag": "Grid voltage sag", "unbalance": "Unbalanced grid voltage", "harmonics": "Grid harmonics",
    "weak_grid": "Weak grid", "frequency": "Grid frequency moving", "grid_open": "Grid disconnected",
    "earth": "Earth fault on the 800 V side", "bus_short": "Short circuit on the 800 V bus",
    "feeder_short": "Short circuit on a feeder", "battery_short": "Short circuit at the battery", "battery_off": "Battery lost",
}
# Measured signals, and by what each is divided
SIGNALS = {
    "va": 1, "vb": 1, "vc": 1, "ia": 1, "ib": 1, "ic": 1, "f": None, "P": 10, "Q": 10, "vbus": None, "dpole": 50, "Pload": 10,
    "Pbat": 3, "Pdc": 10, "ibus": 12, "la": None, "lb": None, "lc": None, "lmax": None, "lmin": None, "spread": 50, "dnpmax": 50,
    "vme": 400,
}
AROUND = {"f": (50.0, 1.0), "vbus": (800.0, 50.0), **{k: (1490.0, 100.0) for k in ("la", "lb", "lc", "lmax", "lmin")}}
# Calculated from them with the circuit's equations
PHYSICS = ("v_size", "i_size", "p_ac", "dc_power_balance", "ac_dc_balance", "link_drive")
CLEAR_AT, CLEAR_HOLD = 0.5, 10  # back to normal: probability, and samples in a row
BUS_STORAGE_F = 0.174  # bus capacitors and links together, as in the live twin


def channels(cols: Mapping[str, Any], physics: bool = True) -> np.ndarray:
    """(signals, samples), each of a size near 1."""
    x = {k: np.nan_to_num(np.asarray(cols[k], dtype=np.float64)) for k in SIGNALS}
    out = []
    for key, by in SIGNALS.items():
        middle, size = AROUND.get(key, (0.0, by))
        out.append((x[key] - middle) / size)
    if physics:
        v = np.stack([x["va"], x["vb"], x["vc"]])
        i = np.stack([x["ia"], x["ib"], x["ic"]])
        # Power that flows out of the 800 V bus and that neither load nor capacitors explain: a short circuit
        energy = 0.5 * BUS_STORAGE_F * x["vbus"] ** 2 / 1e6
        rate = np.diff(energy, prepend=energy[:1]) / SAMPLE_SEC
        out += [
            np.sqrt(2 / 3 * (v**2).sum(0)) - 1,
            np.sqrt(2 / 3 * (i**2).sum(0)),
            2 / 3 * (v * i).sum(0),
            (x["Pdc"] + x["Pbat"] - x["Pload"] - rate) / 5,
            (x["P"] - x["Pdc"]) / 3,
            ((x["la"] + x["lb"] + x["lc"]) / 3 / 1490 - x["vbus"] / 800) * 10,
        ]
    return np.clip(np.stack(out), -8, 8).astype(np.float32)


def windows(x: np.ndarray, every: int = 1) -> np.ndarray:
    """(times, signals, window); the last sample of window n is sample WINDOW - 1 + n * every."""
    return np.lib.stride_tricks.sliding_window_view(x, WINDOW, axis=1)[:, ::every].transpose(1, 0, 2)


def _relu(x: np.ndarray) -> np.ndarray:
    return np.maximum(x, 0)


def _conv(x: np.ndarray, weight: np.ndarray, bias: np.ndarray, stride: int) -> np.ndarray:
    seen = np.lib.stride_tricks.sliding_window_view(x, weight.shape[2], axis=2)[:, :, ::stride]
    return np.einsum("ncto,kco->nkt", seen, weight, optimize=True) + bias[:, None]


class Detector:
    def __init__(self, file: Path = WEIGHTS) -> None:
        with np.load(file) as saved:
            self.w = {k: saved[k] for k in saved.files}
        self.physics = bool(self.w["physics"])
        self.alarm_at, self.hold = float(self.w["alarm_at"]), int(self.w["hold"])

    def probabilities(self, x: np.ndarray) -> np.ndarray:
        """Of every class, for windows (times, signals, window)."""
        w, found = self.w, []
        for start in range(0, len(x), 512):
            h = _relu(_conv(x[start : start + 512], w["c1.weight"], w["c1.bias"], 1))
            h = _relu(_conv(h, w["c2.weight"], w["c2.bias"], 2))
            h = _relu(_conv(h, w["c3.weight"], w["c3.bias"], 2))
            h = np.concatenate([h.max(2), h.mean(2), h[:, :, -1]], axis=1)
            h = _relu(h @ w["d1.weight"].T + w["d1.bias"])
            z = h @ w["d2.weight"].T + w["d2.bias"]
            z -= z.max(1, keepdims=True)
            p = np.exp(z)
            found.append(p / p.sum(1, keepdims=True))
        return np.concatenate(found)

    def watch(self, cols: Mapping[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(time, class shown, probability of each class) from the first full window on."""
        p = self.probabilities(windows(channels(cols, self.physics)))
        return np.asarray(cols["t"])[WINDOW - 1 :], shown(p, self.alarm_at, self.hold), p


class Alarm:
    """A fault is shown once it has led with enough probability `hold` samples in a row, until another fault has done so or
    all has looked more normal than not for a while."""

    def __init__(self, alarm_at: float, hold: int) -> None:
        self.alarm_at, self.hold = alarm_at, hold
        self.now, self._last, self._count = 0, -1, 0

    def add(self, p: np.ndarray) -> int:
        lead = int(p.argmax())
        if p[lead] < (self.alarm_at if lead else CLEAR_AT):
            self._last, self._count = -1, 0
        else:
            self._count = self._count + 1 if lead == self._last else 1
            self._last = lead
            if self._count >= (self.hold if lead else CLEAR_HOLD):
                self.now = lead
        return self.now


def shown(p: np.ndarray, alarm_at: float, hold: int) -> np.ndarray:
    alarm = Alarm(alarm_at, hold)
    return np.array([alarm.add(row) for row in p], dtype=int)
