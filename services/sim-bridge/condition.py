"""Condition of the battery converters, the battery management systems and the coolant units, from their measured values.

Each finding compares a quantity that the present load does not change (a resistance, a share) with a healthy one. Only
measured values are used, never the list of faults that were caused.
"""

from __future__ import annotations

import re
from array import array
from collections import deque
from collections.abc import Mapping
from typing import Any

import numpy as np

import components as c

EVERY = 10  # samples of the history
SIGNALS = {
    "sst": ("power_kw", "temp_c"),
    "dcdc": ("power_kw", "temp_c", "loss_kw", "modules_on", "limit_kw", "voltage_v", "battery_v"),
    "bms": ("soc_pct", "power_kw", "string_a", "cell_avg_mv", "cell_min_mv", "cell_max_mv", "cell_avg_c", "cell_max_c", "cooling_kw",
            "limit_kw", "online", "pack_v", "throughput_kwh"),
    "cdu": ("flow_lpm", "supply_c", "temp_c", "power_kw", "pump_pct", "strainer_kpa"),
}
FAMILY = {"sst": "sst", "ess_dcdc": "dcdc", "ess": "bms", "cdu": "cdu"}
NAMES = {"sst": "Solid-state transformer", "dcdc": "Battery DC/DC converter", "bms": "Battery container with its BMS", "cdu": "Coolant distribution unit"}
ABOUT = ("Simulated values. Ratings and limits of converter, battery and CDU are typical assumptions, not a maker's data. "
         "Ageing of the battery is not modelled")


def family(equipment_id: str) -> str | None:
    return FAMILY.get(c.kind_of(equipment_id) or "")


def _finding(what: str, measured: str, normal: str, cause: str, action: str) -> dict[str, str]:
    return {"finding": what, "measured": measured, "normal": normal, "likely_cause": cause, "next_step": action}


def _trend(values: np.ndarray) -> float:
    """Change per minute of values taken once a second."""
    if len(values) < 20:
        return 0.0
    return float(np.polyfit(np.arange(len(values)) / 60.0, values, 1)[0])


SST_COOLANT_C = 35.0


def sst_junction_c(power_mw: Any) -> Any:
    """Of a healthy SST, as fitted to the C model."""
    return 45.8 - 0.20 * power_mw + 0.704 * power_mw**2


def _sst(v: Mapping[str, np.ndarray], now: Mapping[str, Any]) -> tuple[str, list[dict[str, str]], dict[str, Any]]:
    on = v["power_kw"] > 500
    if not on.any():
        return "normal", [], {"junction_rise_times_usual": "too little power to judge"}
    rise, usual = v["temp_c"][on] - SST_COOLANT_C, sst_junction_c(v["power_kw"][on] / 1000) - SST_COOLANT_C
    times = float(np.median(rise / usual))
    extra = {"junction_rise_times_usual": round(times, 2)}
    if times <= 1.12:
        return "normal", [], extra
    return ("act" if times > 1.25 else "watch"), [_finding(
        "Junctions warmer than the power explains", f"{times:.2f} times the usual rise above the coolant, now {now['temp_c']:.0f} C", "below 1.1 times",
        "poor cooling: coolant flow, fouled cold plates or thermal paste", "check coolant flow and temperature of the SST; take load off it until then")], extra


def _dcdc(v: Mapping[str, np.ndarray], now: Mapping[str, Any]) -> tuple[str, list[dict[str, str]], dict[str, Any]]:
    found, state = [], "normal"
    modules = int(now["modules_on"])
    if modules < c.DCDC_MODULES:
        state = "act"
        found.append(_finding(f"{modules} of {c.DCDC_MODULES} power modules run", f"{modules} modules, limit {now['limit_kw'] / 1000:.2f} MW",
                              "4 modules, 2.50 MW", "a power module has stopped (gate driver, fuse or its own protection)",
                              "read the module's fault code, isolate the converter and replace the module"))
    heat = float((v["loss_kw"] / v["modules_on"]).mean())
    kelvin = float((v["temp_c"] - c.DCDC_COOLANT_C).mean()) / heat
    if kelvin > 1.3 * c.DCDC_K_PER_KW:
        state = "act" if now["temp_c"] >= c.DCDC_HOT_C else "watch" if state == "normal" else state
        found.append(_finding("Junctions warmer than their losses explain", f"{kelvin:.1f} K per kW, now {now['temp_c']:.0f} C",
                              f"{c.DCDC_K_PER_KW:.0f} K per kW", "poor cooling: coolant flow, fouled cold plate or thermal paste",
                              "check the coolant flow and filter of the converter; lower the battery power until then"))
    power = abs(now["power_kw"])
    extra = {"thermal_resistance_k_per_kw": round(kelvin, 2),
             "efficiency_pct": round(100 * (1 - now["loss_kw"] / power), 1) if power > 100 else None}
    return state, found, extra


def _bms(v: Mapping[str, np.ndarray], now: Mapping[str, Any]) -> tuple[str, list[dict[str, str]], dict[str, Any]]:
    found, state = [], "normal"
    amps = np.abs(v["string_a"])
    apart = np.maximum(v["cell_avg_mv"] - v["cell_min_mv"], v["cell_max_mv"] - v["cell_avg_mv"])
    factor = None
    if float(np.sqrt((amps**2).mean())) > 30:
        factor = 1 + max(0.0, float(amps @ apart / (amps @ amps))) / (c.CELL_OHM * 1000)
        if factor > 2:
            state = "act"
            found.append(_finding("One cell falls behind as the current rises", f"{now['worst_cell']}: about {factor:.1f} times the usual resistance",
                                  "below 1.5 times", "a weak cell or a loose busbar joint at it",
                                  "limit the battery power, measure the cell at rest and under load, check the joint, replace the cell module"))
    warm = float((v["cell_avg_c"] - c.BATTERY_COOLANT_C).mean())
    carried = float(v["cooling_kw"].mean()) / warm / (c.CELL_W_PER_K * c.RACKS * c.CELLS / 1000) if warm > 1 else None
    if carried is not None and carried < 0.7:
        state = "act"
        found.append(_finding("The cooling carries off too little heat", f"{carried * 100:.0f} % of the usual heat per degree", "above 90 %",
                              "the container's coolant pump, chiller or a closed valve", "restore the cooling; keep the battery near 0 MW until then"))
    if now["cell_max_c"] >= c.CELL_WARM_C:
        state = "act"
        found.append(_finding("Hottest cell too warm", f"{now['cell_max_c']:.0f} C, {now['worst_cell']}", f"below {c.CELL_WARM_C:.0f} C",
                              "see the other findings; otherwise high power for too long",
                              f"lower the battery power: the BMS cuts it from {c.CELL_DERATE_C[0]:.0f} C and disconnects at {c.CELL_DERATE_C[1]:.0f} C"))
    if not now["online"]:
        state = "act"
        found.append(_finding("The BMS has disconnected the container", "off line", "on line", "its hottest cell reached the limit",
                              "find the cause first; it reconnects when repaired and below 45 C"))
    extra = {
        "cells_apart_mv": round(float(apart.max())),
        "worst_cell_resistance_times_usual": round(factor, 1) if factor else "too little current to judge: charge or discharge the battery first",
        "equivalent_full_cycles": round(now["throughput_kwh"] / 2 / c.CONTAINER_KWH, 2),
    }
    return state, found, extra


def _cdu(v: Mapping[str, np.ndarray], now: Mapping[str, Any]) -> tuple[str, list[dict[str, str]], dict[str, Any]]:
    found, state = [], "normal"
    flow = now["flow_lpm"]
    trend = _trend(v["temp_c"])
    if flow <= 0:
        powered = now["power_kw"] > 0
        return ("act" if powered or now["temp_c"] > 50 else "watch"), [_finding(
            "No coolant flow", f"0 L/min, return {now['temp_c']:.0f} C", "1000 L/min",
            "the pump has stopped" if powered else "its row has no power, or the pump has stopped and the racks are off",
            "start the spare pump or repair it; the racks slow down at 60 C and switch off at 66 C")], {}
    clog = now["strainer_kpa"] / c.STRAINER_KPA / (flow / 1000.0) ** 2
    if clog > 1.5:
        state = "act" if clog > c.STRAINER_WATCH else "watch"
        found.append(_finding("The strainer lets less through", f"{clog:.1f} times the resistance of a clean one, pump at {now['pump_pct']:.0f} %",
                              "1.0 times, pump at 70 %", "dirt or corrosion in the strainer", "change to the spare strainer and clean it; check the coolant quality"))
    if flow < 950:
        state = "act"
        found.append(_finding("Too little coolant flow", f"{flow:.0f} L/min", "1000 L/min", "the pump is at full speed and cannot hold the flow",
                              "lower the load of its racks until the flow is back"))
    extra: dict[str, Any] = {"strainer_times_clean": round(clog, 1)}
    if state != "normal" and now["temp_c"] < 60 and trend > 0.3:
        extra["minutes_until_racks_slow_down_if_it_goes_on"] = round((60 - now["temp_c"]) / trend, 1)
    return state, found, extra


JUDGES = {"sst": _sst, "dcdc": _dcdc, "bms": _bms, "cdu": _cdu}


class ConditionHistory:
    """One value a second of the last hour."""

    def __init__(self) -> None:
        self.rows: deque[array] = deque(maxlen=3600)
        self.ids: list[str] = []
        self.latest: dict[str, dict[str, Any]] = {}
        self._count = 0

    def add(self, equipment: Mapping[str, Mapping[str, Any]]) -> None:
        if not self.ids:
            self.ids = [i for i in equipment if family(i)]
        self.latest = {i: dict(equipment[i]) for i in self.ids}
        if self._count % EVERY == 0:
            self.rows.append(array("f", [float(equipment[i][k]) for i in self.ids for k in SIGNALS[family(i) or ""]]))
        self._count += 1

    def series(self, machine: str, field: str, minutes: float) -> np.ndarray:
        """One value of one machine, one a second."""
        fields = SIGNALS.get(family(machine) or "", ())
        if machine not in self.ids or field not in fields:
            raise ValueError(f"No record of '{machine}.{field}'" + (f". Values of {machine}: {', '.join(fields)}" if fields else
                             ". For the plant or an SST use a plain signal such as sst_mw, load_mw, bus_v or junction_c with ssts=[1,2,3]. "
                             "Single machines on record: sst_1 to _3, ess_dcdc_1 to _3, ess_1 to ess_6 and cdu_1_a to cdu_12_b"))
        count = min(len(self.rows), round(minutes * 60))
        if count < 10:
            raise ValueError("The live values have been recorded for less than 10 seconds. Try again in a moment")
        column = [(i, k) for i in self.ids for k in SIGNALS[family(i) or ""]].index((machine, field))
        return np.array([self.rows[i][column] for i in range(len(self.rows) - count, len(self.rows))], dtype=float)

    def inspect(self, kind: str, minutes: float) -> dict[str, Any]:
        """kind: sst, dcdc, bms or cdu, or the id of one machine."""
        which = family(kind) or kind
        wanted = [i for i in self.ids if family(i) == which and kind in (which, i)]
        if which not in JUDGES or not wanted:
            raise ValueError(f"Nothing to inspect called '{kind}'. Use sst, dcdc, bms, cdu or an id such as sst_1, ess_dcdc_1, ess_2 or cdu_5_a")
        count = min(len(self.rows), round(minutes * 60))
        if count < 10:
            raise ValueError("The live values have been recorded for less than 10 seconds. Try again in a moment")
        data = np.array([self.rows[i] for i in range(len(self.rows) - count, len(self.rows))], dtype=float)
        columns = {(i, k): n for n, (i, k) in enumerate((i, k) for i in self.ids for k in SIGNALS[family(i) or ""])}
        units, healthy = [], []
        for i in wanted:
            values = {k: data[:, columns[i, k]] for k in SIGNALS[which]}
            now = self.latest[i]
            # The latest minute decides, so that a fault is not hidden by the time before it.
            state, found, extra = JUDGES[which]({k: x[-60:] for k, x in values.items()}, now)
            measured = {k: now[k] for k in SIGNALS[which]}
            unit = {"id": i, "state": state, "findings": found, "now": measured, **extra,
                    "range": {k: [round(float(x.min()), 1), round(float(x.max()), 1)] for k, x in values.items() if k not in ("online", "modules_on")},
                    "temperature_change_per_min": round(_trend(values["cell_max_c" if which == "bms" else "temp_c"][-60:]), 1)}
            (units if state != "normal" or len(wanted) <= 6 else healthy).append(unit)
        result: dict[str, Any] = {"kind": NAMES[which], "covers_sec": count, "judged_on": "the last minute",
                                  "state": max((u["state"] for u in units + healthy), key=("normal", "watch", "act").index), "units": units}
        if healthy:
            result["normal_units"] = {"ids": self._short([u["id"] for u in healthy]),
                                      "now_lowest_and_highest": {k: [min(u["now"][k] for u in healthy), max(u["now"][k] for u in healthy)]
                                                                 for k in SIGNALS[which]}}
        return {**result, "about": ABOUT}

    @staticmethod
    def _short(ids: list[str]) -> str:
        return ", ".join(re.sub(r"^cdu_", "", i) for i in ids) + " (each cdu_...)" if len(ids) > 3 else ", ".join(ids)

    def overview(self) -> dict[str, str]:
        """The state of each family in a few words, for the general analysis."""
        said = {}
        for kind in JUDGES:
            try:
                found = self.inspect(kind, 1)
            except ValueError:
                continue
            bad = [f"{u['id']} ({u['state']}): {u['findings'][0]['finding']}" for u in found["units"] if u["findings"]]
            said[kind] = "; ".join(bad[:4]) or "normal"
        return said
