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
    "vme": 400, "feeder_gap": 1, "feeder_over": 1, "battery_over": 1, "main_over": 1,
}
AROUND = {"f": (50.0, 1.0), "vbus": (800.0, 50.0), **{k: (1490.0, 100.0) for k in ("la", "lb", "lc", "lmax", "lmin")}}
FEEDERS = (1, 2, 3, 4)
_BREAKERS = ("ilp", "i_flt", "mb", *(f"kf{j}" for j in FEEDERS), *(f"mf{j}" for j in FEEDERS))
# What a recording must hold: the signals, and what the breaker currents are calculated from
RECORDED = (*(k for k in SIGNALS if "feeder" not in k and "_over" not in k), *_BREAKERS)
# Calculated from them with the circuit's equations
PHYSICS = ("v_size", "i_size", "p_ac", "dc_power_balance", "ac_dc_balance", "link_drive", "phase_moves", "phase_bends", "phase_bends_slowly")
HISTORY = 3 * WINDOW + 1  # samples before a window that its channels look back on
CLEAR_AT, CLEAR_HOLD = 0.5, 10  # back to normal: probability, and samples in a row
BUS_STORAGE_F = 0.174  # bus capacitors and links together, as in the live twin


def breakers(cols: Mapping[str, Any]) -> dict[str, np.ndarray]:
    """What the current sensors in the solid-state breakers of the 800 V side record: the current of every feeder, and the
    highest current above the load since the last sample (kA). A breaker cuts a short circuit within one sample, so the
    other signals never show its current. The model gives one highest value for all breakers; whose it was follows from
    which branch went dead or whose arrester took up energy."""
    x = {k: np.nan_to_num(np.asarray(cols[k], dtype=np.float64)) for k in RECORDED}
    share = np.stack([x[f"kf{j}"] for j in FEEDERS])
    heat = np.stack([x[f"mf{j}"] for j in FEEDERS])
    feeder = x["ilp"] * share / np.maximum(share.sum(0), 1e-9)
    hit = ((_step(share) < 0) | (_step(heat) > 0)).any(0)
    battery = ~hit & ((_step(x["mb"]) > 0) | ((x["Pbat"] == 0) & (_step(x["Pbat"]) != 0)))
    return {"feeder_gap": feeder.max(0) - feeder.min(0), "feeder_over": x["i_flt"] * hit, "battery_over": x["i_flt"] * battery,
            "main_over": x["i_flt"] * ~(hit | battery), "feeder_least": feeder.min(0)}


def dead(cols: Mapping[str, Any]) -> np.ndarray:
    """(samples, 2): whether a feeder, and whether the battery, carries no current."""
    return np.stack([breakers(cols)["feeder_least"] < 0.02, np.abs(np.asarray(cols["Pbat"], dtype=np.float64)) < 0.01], 1)


def _step(x: np.ndarray) -> np.ndarray:
    return np.diff(x, prepend=x[..., :1])


def _phase(v: np.ndarray) -> list[np.ndarray]:
    """How the phase angle of the grid voltage moves against an even 50 Hz, as a phasor measurement unit sees it: each angle
    is that of a whole period, which takes out noise, harmonics and unbalance. The change over 10 ms, and by how much that
    itself changes within 10 and within 20 ms (0 as long as the record is too short)."""
    n = v.shape[1]
    turn = (2 * v[0] - v[1] - v[2]) / 3 + 1j * (v[1] - v[2]) / np.sqrt(3)
    total = np.concatenate([[0], np.cumsum(turn * np.exp(-2j * np.pi * 50 * SAMPLE_SEC * np.arange(n)))])
    period = np.zeros(n, complex)
    period[WINDOW - 1 :] = (total[WINDOW:] - total[:-WINDOW]) / WINDOW

    def moved(lag: int) -> np.ndarray:
        out = np.zeros(n, complex)
        out[lag:] = period[lag:] * period[:-lag].conj()
        return out

    def bent(lag: int) -> np.ndarray:
        out, step = np.zeros(n), moved(lag)
        both = step[lag:] * step[:-lag].conj()
        out[lag:] = np.where(np.abs(both) > 1e-3, np.angle(both), 0)
        return out

    first = moved(20)
    return [np.where(np.abs(first) > 0.03, np.angle(first), 0) / 0.03, bent(20) / 0.01, bent(40) / 0.03]


def channels(cols: Mapping[str, Any], physics: bool = True, noise: float = 0.0, rng: np.random.Generator | None = None) -> np.ndarray:
    """(signals, samples), each of a size near 1. `noise` is added to the measured signals, in parts of that size."""
    seen = {**cols, **breakers(cols)}
    x, out = {}, []
    for key, by in SIGNALS.items():
        middle, size = AROUND.get(key, (0.0, by))
        value = (np.nan_to_num(np.asarray(seen[key], dtype=np.float64)) - middle) / size
        if noise:
            value = value + noise * rng.standard_normal(value.shape)
        out.append(value)
        x[key] = value * size + middle
    out.append(x["Pbat"] / 0.3)  # a battery that does almost nothing, or nothing
    if physics:
        v = np.stack([x["va"], x["vb"], x["vc"]])
        i = np.stack([x["ia"], x["ib"], x["ic"]])
        # Power that flows out of the 800 V bus and that neither load nor capacitors explain: a short circuit
        energy = 0.5 * BUS_STORAGE_F * x["vbus"] ** 2 / 1e6
        rate = _step(energy) / SAMPLE_SEC
        out += [
            np.sqrt(2 / 3 * (v**2).sum(0)) - 1,
            np.sqrt(2 / 3 * (i**2).sum(0)),
            2 / 3 * (v * i).sum(0),
            (x["Pdc"] + x["Pbat"] - x["Pload"] - rate) / 5,
            (x["P"] - x["Pdc"]) / 3,
            ((x["la"] + x["lb"] + x["lc"]) / 3 / 1490 - x["vbus"] / 800) * 10,
            *_phase(v),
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
        return np.asarray(cols["t"])[WINDOW - 1 :], shown(p, dead(cols)[WINDOW - 1 :], self.alarm_at, self.hold), p


# For a tripped branch: its column of dead(), and the names that do not replace the short circuit meanwhile
KEPT = {CLASSES.index("feeder_short"): (0, (0,)), CLASSES.index("battery_short"): (1, (0, CLASSES.index("battery_off")))}


class Alarm:
    """A fault is shown once it has led with enough probability `hold` samples in a row, until another fault has done so or
    all has looked more normal than not for a while.

    The breaker of a feeder or of the battery cuts a short circuit at once and then stays open. Like the trip of a real
    breaker, such a fault stays on display until the branch carries current again."""

    def __init__(self, alarm_at: float, hold: int) -> None:
        self.alarm_at, self.hold = alarm_at, hold
        self.now, self._last, self._count = 0, -1, 0

    def add(self, p: np.ndarray, no_current: np.ndarray) -> int:
        lead = int(p.argmax())
        if p[lead] < (self.alarm_at if lead else CLEAR_AT):
            self._last, self._count = -1, 0
        else:
            self._count = self._count + 1 if lead == self._last else 1
            self._last = lead
            branch, same = KEPT.get(self.now, (0, ()))
            if self._count >= (self.hold if lead else CLEAR_HOLD) and not (lead in same and no_current[branch]):
                self.now = lead
        return self.now


def shown(p: np.ndarray, no_current: np.ndarray, alarm_at: float, hold: int) -> np.ndarray:
    alarm = Alarm(alarm_at, hold)
    return np.array([alarm.add(row, off) for row, off in zip(p, no_current, strict=True)], dtype=int)
