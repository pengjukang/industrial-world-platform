"""Findings from the data center's data, short enough for a person or a small language model: statistics of the live
values of the last hour, what happened when, and what an SST test case did."""

from __future__ import annotations

import math
import re
from array import array
from collections import deque
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

import numpy as np

from blocks import BLOCKS
from condition import ConditionHistory

HISTORY_SEC = 3600
SAMPLE_SEC = 0.1

# Live signals: name and unit
LIVE = {
    "grid_mw": ("Power from the grid", "MW"),
    "sst_mw": ("SST output to the 800 V bus", "MW"),
    "battery_mw": ("Battery power, discharging is positive", "MW"),
    "load_mw": ("Racks and cooling", "MW"),
    "loss_kw": ("SST losses", "kW"),
    "grid_kv": ("Grid voltage", "kV"),
    "bus_v": ("800 V bus", "V"),
    "junction_c": ("Hottest SST junction", "°C"),
    "soc_pct": ("Battery charge", "%"),
    "served_pct": ("Load served", "%"),
    "battery_limit_mw": ("Power the battery may give", "MW"),
    "battery_kwh": ("Size of the connected battery", "kWh"),
    "coolant_c": ("Hottest coolant return", "°C"),
}
# The signals of a test case that answer most questions; the others can be asked for by key.
TEST_SIGNALS = {
    "vbus": ("800 V bus", "V"), "vp": ("Grid voltage, positive sequence", "pu"), "ipk": ("Grid current, peak", "pu"),
    "P": ("Grid power", "MW"), "Pload": ("Load power", "MW"), "Pbat": ("Battery power", "MW"),
    "served": ("Load allowed by the controller", "%"), "lmax": ("Highest module link voltage", "V"),
    "lmin": ("Lowest module link voltage", "V"), "tj": ("Hottest junction", "°C"), "i_flt": ("Fault current", "kA"),
    "f": ("Measured frequency", "Hz"),
}
# On/off and stepwise signals of a test case, reported as events: what 1 and 0 mean
TEST_STATES = {
    "brk": ("Grid breaker closed", "Grid breaker open"), "dcbrk": ("800 V main breaker closed", "800 V main breaker open"),
    "cf1": ("Feeder 1 closed", "Feeder 1 open"), "cf2": ("Feeder 2 closed", "Feeder 2 open"),
    "cf3": ("Feeder 3 closed", "Feeder 3 open"), "cf4": ("Feeder 4 closed", "Feeder 4 open"),
    "cb": ("Battery breaker closed", "Battery breaker open"),
    "lcut": ("Load supplies switched off", "Load supplies back"), "t_ov": ("PRT-01 over-voltage trip", "PRT-01 reset"),
    "t_np": ("PRT-02 unequal half-links trip", "PRT-02 reset"), "al_iso": ("PRT-05 insulation alarm", "PRT-05 cleared"),
    "t81r": ("81R frequency-change signal", "81R cleared"), "t47": ("47 negative-sequence trip", "47 cleared"),
    "island": ("Island detected", "Island cleared"),
}
# Measured at one instant, so their spectrum starts with the grid frequency
AC_SIGNALS = {"va", "vb", "vc", "ia", "ib", "ic"}
MAX_EVENTS = 40

# Limits of one SST for the live checks: normal band, and where the SST's own control or protection acts
BUS_NORMAL_V = (780.0, 820.0)
JUNCTION_DERATING_C = 140.0
SST_MW, BATTERY_MW, BATTERY_RESERVE_PCT, BATTERY_FULL_PCT = 9.72, 2.5, 20.0, 95.0
SUPPLY_MARGIN = 0.95  # part of the supply that may be used, as in the load shedding


def outlook(col: Mapping[str, np.ndarray], t: np.ndarray) -> dict[str, Any]:
    """What lies ahead for one SST if the last minute goes on, and if the grid were lost now."""
    last = t >= t[-1] - 60
    soc = float(col["soc_pct"][-1])
    battery = float(col["battery_mw"][last].mean())
    size, limit = float(col["battery_kwh"][-1]), float(col["battery_limit_mw"][-1])
    ahead: dict[str, Any] = {"battery_mean_mw": _round(battery)}
    if battery > 0.02:
        ahead["min_to_battery_reserve"] = _round(max(0.0, soc - BATTERY_RESERVE_PCT) / 100 * size / battery / 1000 * 60)
    elif battery < -0.02:
        ahead["min_to_battery_full"] = _round(max(0.0, BATTERY_FULL_PCT - soc) / 100 * size / -battery / 1000 * 60)
    served = np.maximum(col["served_pct"], 1.0) / 100
    demand = float((col["load_mw"] / served)[last].max())
    if demand > 0.1:
        # Shed in steps of 5 %, never below 20 %, as the SST control does
        share = min(1.0, max(0.2, math.floor(limit * SUPPLY_MARGIN / demand * 20 + 1e-6) / 20))
        typical = float((col["load_mw"] / served)[last].mean()) * share
        ahead["if_grid_is_lost_now"] = {
            "load_served_pct": round(100 * share),
            "minutes_to_battery_reserve": _round(max(0.0, soc - BATTERY_RESERVE_PCT) / 100 * size / typical / 1000 * 60),
            "what_happens": "the battery has nothing to give: every rack goes off at once" if limit <= 0 else "the SST stops and the battery brings the 800 V bus back to 800 V within seconds; the load is cut at once to the share "
            "served, and the minutes hold for that reduced load; at the reserve the battery stops and every rack is off",
        }
        ahead["sst_spare_mw"] = _round(SST_MW * SUPPLY_MARGIN - float(col["sst_mw"][last].max()))
    for key in ("junction_c", "coolant_c"):
        values = col[key][last]
        if len(values) >= 300:
            third = len(values) // 3
            ahead[f"{key}_change_per_min"] = _round(float(values[-third:].mean() - values[:third].mean()) * 1.5)
    return ahead


def checks(col: Mapping[str, np.ndarray]) -> list[dict[str, Any]]:
    bus, junction, sst = col["bus_v"], float(col["junction_c"].max()), float(col["sst_mw"].max())
    low, high = BUS_NORMAL_V
    found = [
        ("800 V bus stayed between 780 and 820 V", bool(bus.min() >= low and bus.max() <= high), f"{bus.min():.0f} to {bus.max():.0f} V"),
        ("SST below its rating of 9.72 MW", sst <= SST_MW, f"highest {sst:.2f} MW"),
        ("SST junction below 140 C, where it starts to limit power", junction < JUNCTION_DERATING_C, f"highest {junction:.0f} C"),
        ("All of the load served", bool(col["served_pct"].min() >= 99.9), f"lowest {col['served_pct'].min():.0f} %"),
        ("Battery may give its full 2.5 MW", bool(col["battery_limit_mw"].min() >= BATTERY_MW - 0.01), f"lowest {col['battery_limit_mw'].min():.2f} MW"),
        ("Battery above its reserve of 20 %", bool(col["soc_pct"][-1] > BATTERY_RESERVE_PCT), f"{col['soc_pct'][-1]:.0f} %"),
    ]
    return [{"check": what, "ok": ok, "measured": value} for what, ok, value in found]


def plant_checks(cols: Sequence[Mapping[str, np.ndarray]]) -> list[dict[str, Any]]:
    """The checks of all SSTs together; the values are named one by one where they differ."""
    found = []
    for same in zip(*(checks(col) for col in cols), strict=True):
        values = [c["measured"] for c in same]
        text = values[0] if len(set(values)) == 1 else ", ".join(f"SST {n}: {v}" for n, v in enumerate(values, 1))
        found.append({"check": f"Every SST: {same[0]['check']}", "ok": all(c["ok"] for c in same), "measured": text})
    return found


def plant_outlook(cols: Sequence[Mapping[str, np.ndarray]], t: np.ndarray) -> dict[str, Any]:
    weakest = min(range(len(cols)), key=lambda n: (cols[n]["served_pct"][-1], cols[n]["soc_pct"][-1]))
    return {"holds_for": f"SST {weakest + 1}. No other SST serves less or has less charge", **outlook(cols[weakest], t)}


def _round(x: float) -> float | None:
    return None if not math.isfinite(x) else float(f"{x:.4g}")


def _stats(values: np.ndarray) -> dict[str, Any]:
    good = values[np.isfinite(values)]
    if not len(good):
        return {"mean": None}
    return {"mean": _round(good.mean()), "min": _round(good.min()), "max": _round(good.max()), "start": _round(good[0]),
            "end": _round(good[-1])}


def swing_period(values: np.ndarray, sample_sec: float) -> float | None:
    """Seconds between the swings of a signal that repeats itself, or None when it does not."""
    x = values - values.mean()
    power = float(x @ x)
    if len(x) < 40 or power < 1e-9:
        return None
    size = 2 * len(x)
    spectrum = np.fft.rfft(x, size)
    again = np.fft.irfft(spectrum * spectrum.conj(), size)[: len(x) // 2] / power
    below = np.flatnonzero(again < 0)
    if not len(below):
        return None
    best = below[0] + int(again[below[0] :].argmax())
    return round(best * sample_sec, 2) if again[best] > 0.4 else None


class History:
    """The live values of the last hour, ten a second, and the alarms that came and went."""

    def __init__(self) -> None:
        size = round(HISTORY_SEC / SAMPLE_SEC)
        self.t: deque[float] = deque(maxlen=size)
        # The plant as a whole, then each SST
        self.rows: tuple[deque[array], ...] = tuple(deque(maxlen=size) for _ in range(1 + BLOCKS))
        self.events: deque[tuple[float, str]] = deque(maxlen=200)
        self._alarms: set[str] = set()
        self.condition = ConditionHistory()

    def add(self, frame: Mapping[str, Any]) -> None:
        now = frame["time_sec"]
        if self.t and now <= self.t[-1]:
            if now == self.t[-1]:
                return  # paused
            self.__init__()  # the simulation was reset
        plant = frame["datacenter"]
        self.t.append(now)
        self.condition.add(frame["equipment"])
        for rows, state in zip(self.rows, (plant, *plant["ssts"]), strict=True):
            state = {"grid_kv": plant["grid_kv"], **state}
            rows.append(array("f", [math.nan if state[k] is None else state[k] for k in LIVE]))
        alarms = {a["message"] for a in frame["alarms"]}
        alarms = {re.sub("supply is short, .*", "supply is short, its load is reduced", a) for a in alarms}
        self.events.extend((now, f"Started: {a}") for a in sorted(alarms - self._alarms))
        self.events.extend((now, f"Ended: {a}") for a in sorted(self._alarms - alarms))
        self._alarms = alarms

    def values(self, key: str, minutes: float, sst: int = 0) -> np.ndarray:
        """One signal of an SST (1, 2 or 3), or of the whole plant (0)."""
        rows = self.rows[sst]
        if key not in LIVE:
            raise ValueError(f"Unknown live signal {key}. Signals: {', '.join(LIVE)}")
        count = min(len(rows), round(minutes * 60 / SAMPLE_SEC))
        if count < 100:
            raise ValueError("The live values have been recorded for less than 10 seconds. Try again in a moment")
        column = list(LIVE).index(key)
        return np.array([rows[i][column] for i in range(len(rows) - count, len(rows))], dtype=float)

    def analyze(self, minutes: float, sst: int = 0) -> dict[str, Any]:
        """Of an SST (1, 2 or 3) with its bus, battery and racks, or of the whole plant (0)."""
        if not self.t:
            return {"covers_sec": 0, "signals": {}, "events": []}
        now = self.t[-1]
        t = np.array(self.t)
        first = int(np.searchsorted(t, now - minutes * 60))
        t = t[first:]

        def columns(rows: deque[array]) -> dict[str, np.ndarray]:
            return dict(zip(LIVE, np.array([rows[i] for i in range(first, len(rows))], dtype=float).T, strict=True))

        col = columns(self.rows[sst])
        each = [] if sst else [columns(rows) for rows in self.rows[1:]]
        signals = {k: {"name": LIVE[k][0], "unit": LIVE[k][1], **_stats(v)} for k, v in col.items()}
        hours = np.diff(t, prepend=t[0]) / 3600.0
        battery = col["battery_mw"]
        energy = {
            "from_grid_kwh": _round(1000 * float(col["grid_mw"] @ hours)),
            "to_load_kwh": _round(1000 * float(col["load_mw"] @ hours)),
            "sst_losses_kwh": _round(float(col["loss_kw"] @ hours)),
            "battery_discharged_kwh": _round(1000 * float(np.maximum(battery, 0) @ hours)),
            "battery_charged_kwh": _round(1000 * float(np.maximum(-battery, 0) @ hours)),
        }
        on = col["grid_mw"] > 0.1
        efficiency = _round(100 * col["sst_mw"][on].sum() / col["grid_mw"][on].sum()) if on.any() else None
        load = col["load_mw"]
        # The last two minutes are enough for a rhythm of seconds.
        period = swing_period(load[-1200:], SAMPLE_SEC)
        return {
            "components": self.condition.overview(),
            "of": f"SST {sst}" if sst else f"whole plant, {BLOCKS} SSTs",
            "covers_sec": round(float(now - t[0]), 1),
            "until": datetime.now().strftime("%H:%M:%S"),
            "checks": checks(col) if sst else plant_checks(each),
            "outlook": outlook(col, t) if sst else plant_outlook(each, t),
            "signals": signals,
            "energy": energy,
            "sst_efficiency_pct": efficiency,
            "load_swing": {"peak_to_peak_mw": _round(float(np.ptp(load[-1200:]))), "period_sec": period},
            "events": [{"sec_ago": round(now - at, 1), "what": what} for at, what in self.events if at >= t[0]][-MAX_EVENTS:],
        }


def _window(cols: Mapping[str, Sequence[float]], t_from: float, t_to: float | None) -> slice:
    t = np.asarray(cols["t"])
    window = slice(int(np.searchsorted(t, t_from - 1e-9)), None if t_to is None else int(np.searchsorted(t, t_to + 1e-9)))
    if not len(t[window]):
        raise ValueError(f"No values in that part. The case covers 0 to {t[-1]:g} s")
    return window


def _known(run: Any, keys: Sequence[str]) -> list[str]:
    """The recorded names of the signals; capitals may differ where that leaves no doubt."""
    found, unknown = [], []
    for key in keys:
        alike = [key] if key in run.cols else [k for k in run.cols if k.lower() == key.lower()]
        (found if len(alike) == 1 else unknown).append(alike[0] if len(alike) == 1 else key)
    if unknown:
        raise ValueError(f"Unknown signal {', '.join(unknown)}. Signals: {', '.join(sorted(run.cols))}")
    return found


def part_of(run: Any, key: str, t_from: float, t_to: float | None) -> tuple[np.ndarray, float]:
    key = _known(run, [key])[0]
    window = _window(run.cols, t_from, t_to)
    return np.asarray(run.cols[key])[window], float(run.cols["t"][window][0])


def analyze_test(run: Any, modes: Mapping[str, str], keys: Sequence[str], t_from: float, t_to: float | None) -> dict[str, Any]:
    """Extremes with their times, and every switching, trip and change of mode in order."""
    keys = _known(run, keys)
    window = _window(run.cols, t_from, t_to)
    t = np.asarray(run.cols["t"])[window]
    signals = {}
    for key in keys or TEST_SIGNALS:
        values = np.asarray(run.cols[key])[window]
        name, unit = TEST_SIGNALS.get(key, (key, ""))
        entry = {"name": name, "unit": unit, **_stats(values)}
        if np.isfinite(values).any():
            entry |= {"min_at_ms": round(1000 * float(t[np.nanargmin(values)]), 1),
                      "max_at_ms": round(1000 * float(t[np.nanargmax(values)]), 1)}
        signals[key] = entry

    events: list[tuple[float, str]] = []
    shown: set[str] = set()
    for at, on in zip(t, run.on[window], strict=True):
        now = {text for _, text in on}
        events += [(at, f"Disturbance starts: {x}") for x in sorted(now - shown)]
        events += [(at, f"Disturbance ends: {x}") for x in sorted(shown - now)]
        shown = now
    for key, (yes, no) in TEST_STATES.items():
        values = np.asarray(run.cols[key])[window] > 0.5
        events += [(t[i], yes if values[i] else no) for i in np.flatnonzero(np.diff(values)) + 1]
    for key, text in (("mode", lambda v: f"Mode: {modes.get(str(int(v)), int(v))}"), ("act", lambda v: f"{int(v)} modules in service")):
        values = np.asarray(run.cols[key])[window]
        events += [(t[i], text(values[i])) for i in np.flatnonzero(np.diff(values)) + 1]
    events.sort(key=lambda e: e[0])
    return {
        "part_ms": [round(1000 * float(t[0]), 1), round(1000 * float(t[-1]), 1)],
        "mode_at_start": modes.get(str(int(run.cols["mode"][window][0]))),
        "signals": signals,
        "events": [{"ms": round(1000 * float(at), 1), "what": what} for at, what in events[:MAX_EVENTS]],
        "more_events": max(0, len(events) - MAX_EVENTS),
    }


def extremes(run: Any, key: str) -> dict[str, Any]:
    if key not in run.cols:
        raise ValueError(f"Unknown signal {key}. Signals: {', '.join(sorted(run.cols))}")
    return _stats(np.asarray(run.cols[key]))
