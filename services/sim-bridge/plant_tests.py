"""Test cases for the whole AI data center: grid, three SSTs, batteries with their converters, racks and cooling.

Each case is a list of what happens when, carried out on a data center of its own, and of what must hold. A case of
minutes is computed within seconds by a separate process, so that the live values never wait. Playing one runs the same
data center again, at the chosen speed, in place of the live one.

    python plant_tests.py GRID_LOSS     prints the recorded values and the checks as JSON
"""

from __future__ import annotations

import json
import logging
import math
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import load_profiles

logger = logging.getLogger("uvicorn.error")

STEP = 0.1  # s, one frame
SPEEDS = (1, 2, 5)
RECORD_MAX = 600  # points of a recorded curve
LIVE_AFTER_SEC = 15.0
JOBS = 3
BUS_V = (700, 900)  # what the SST dashboard allows when the grid breaker opens
SYSTEM, CONVERTER, SCHEDULER = "plant", "dcdc", "jobs"
GROUPS = {SYSTEM: "Whole data center", CONVERTER: "Battery converter, BMS and cells", SCHEDULER: "Job scheduler"}
SIGNALS = {
    "grid_mw": ("Grid power", "MW", 2), "load_mw": ("Load", "MW", 2), "battery_mw": ("Battery power", "MW", 2),
    "served_pct": ("Load served", "%", 0), "bus_min_v": ("Lowest 800 V bus", "V", 0), "bus_max_v": ("Highest 800 V bus", "V", 0),
    "soc_pct": ("Battery charge", "%", 1), "converter_c": ("Converter temperature", "°C", 0), "cell_c": ("Hottest cell", "°C", 1),
    "coolant_c": ("Hottest coolant return", "°C", 1), "limit_mw": ("Battery power limit", "MW", 2), "sst1": ("SST 1 served", "%", 0),
    "compute_pct": ("Computing done", "%", 0), "high_pct": ("Slowest high-priority job", "%", 0), "low_pct": ("Fastest low-priority job", "%", 0),
    "sst2": ("SST 2 served", "%", 0), "sst3": ("SST 3 served", "%", 0),
}
POWER, BUS, SERVED = ["grid_mw", "load_mw", "battery_mw"], ["bus_min_v", "bus_max_v"], ["served_pct"]

Check = list[Any]  # [passed, text]


class Result:
    """The recorded values of a case, and what was found in them."""

    def __init__(self, cols: dict[str, list[float]], alarms: list[tuple[float, str, str, str]]) -> None:
        self.cols, self.alarms, self.checks = cols, alarms, []

    def add(self, ok: bool, text: str) -> None:
        self.checks.append([bool(ok), text])

    def part(self, key: str, a: float = 0.0, b: float = math.inf) -> list[float]:
        return [v for t, v in zip(self.cols["t"], self.cols[key], strict=True) if a < t <= b]

    def within(self, key: str, low: float, high: float, a: float = 0.0, b: float = math.inf, when: str = "") -> None:
        part, (name, unit, digits) = self.part(key, a, b), SIGNALS[key]
        self.add(min(part) >= low and max(part) <= high,
                 f"{name}{when}: {min(part):.{digits}f} to {max(part):.{digits}f} {unit} (limits {low:g} to {high:g})")

    def bus(self) -> None:
        low, high = min(self.cols["bus_min_v"]), max(self.cols["bus_max_v"])
        self.add(low >= BUS_V[0] and high <= BUS_V[1], f"800 V bus: {low:.0f} to {high:.0f} V (limits {BUS_V[0]} to {BUS_V[1]})")

    def served_after(self, event: float, within: float) -> None:
        """All load is back in time, and stays."""
        short = [t for t, v in zip(self.cols["t"], self.cols["served_pct"], strict=True) if t > event and v < 99.5]
        late = (short[-1] - event) if short else 0.0
        self.add(late <= within, f"All load served again after {late:.1f} s (at most {within:g} s)")

    def alarm_at(self, machine: str, words: str = "") -> float | None:
        return next((t for t, i, _, text in self.alarms if i == machine and words in text), None)

    def alarm(self, machine: str, words: str, after: float, within: float) -> None:
        t = self.alarm_at(machine, words)
        self.add(t is not None and after <= t <= after + within,
                 f"Alarm of {machine} " + (f"{t - after:.1f} s after the fault (at most {within:g} s)" if t is not None else "never came"))

    def warned_before(self, machine: str, early: str, late: str) -> None:
        first, then = self.alarm_at(machine, early), self.alarm_at(machine, late)
        if first is None or then is None:
            self.add(False, f"{machine}: {'no early warning' if first is None else 'the limit was never reached'}")
        else:
            self.add(first < then, f"Warning {then - first:.0f} s before the protection acts")

    def quiet(self, allowed: tuple[str, ...] = ()) -> None:
        others = sorted({i for _, i, _, _ in self.alarms if not i.startswith(allowed or ("-",))})
        self.add(not others, "No alarm elsewhere" if not others else f"Alarms elsewhere: {', '.join(others[:5])}")


Event = tuple[float, str, Callable[[Any], Any], list[str]]  # time, what happens, how, and the machines it happens to


@dataclass(frozen=True)
class Case:
    title: str
    note: str
    t_end: float
    events: tuple[Event, ...]
    check: Callable[[Result], None]
    panels: tuple[tuple[str, list[str]], ...]
    start: dict[str, Any] | None = None  # controls that differ from the usual ones
    soc: float = 0.60
    area: str = SYSTEM


def fault(t: float, text: str, machine: str, kind: str | None = None) -> Event:
    return t, text, lambda plant: plant.inject_disturbance(equipment_id=machine, kind=kind), [machine]


def controls(t: float, text: str, machines: list[str], **patch: Any) -> Event:
    return t, text, lambda plant: plant.update_controls(patch), machines


def repaired(t: float, text: str, close: tuple[str, ...] = ()) -> Event:
    def act(plant: Any) -> None:
        plant.clear_faults()
        if close:
            plant.update_controls({"breakers": dict.fromkeys(close, True)})
    return t, text, act, []


USUAL = (("Power", POWER), ("800 V buses", BUS), ("Load served", SERVED))
EACH = (("Power", POWER), ("Load served by each SST", ["sst1", "sst2", "sst3"]), ("800 V buses", BUS))
CONVERTER_PANELS = (("Battery power and its limit", ["battery_mw", "limit_mw"]), ("Converter temperature", ["converter_c"]), ("Load served", SERVED))
CELL_PANELS = (("Battery power and its limit", ["battery_mw", "limit_mw"]), ("Hottest cell", ["cell_c"]), ("Load served", SERVED))


def _normal(r: Result) -> None:
    r.bus()
    r.within("served_pct", 100, 100)
    r.quiet()


def _ride_through(r: Result) -> None:
    r.bus()
    r.within("served_pct", 99.5, 100)
    r.within("grid_mw", 0, 0.01, 10.1, 40, " in the outage")
    r.alarm("grid_line", "lost", 10, 0.2)


def _grid_loss(r: Result) -> None:
    r.bus()
    r.within("served_pct", 20, 60, 11, 40, " in the outage")
    r.served_after(40, 10)
    r.alarm("grid_line", "lost", 10, 0.2)


def _long_outage(r: Result) -> None:
    r.within("soc_pct", 19.5, 100)
    dark = [t for t, v in zip(r.cols["t"], r.cols["bus_min_v"], strict=True) if v < 500]
    r.add(bool(dark), f"The battery carried the load for {dark[0] - 5:.0f} s, then the bus was switched off" if dark else "The bus never went off, so the restart was not tested")
    r.served_after(700, 15)
    r.add(max(r.cols["bus_max_v"]) <= BUS_V[1], f"Highest bus voltage {max(r.cols['bus_max_v']):.0f} V (at most {BUS_V[1]})")


def _one_sst(r: Result) -> None:
    r.bus()
    r.within("sst1", 100, 100)
    r.within("sst3", 100, 100)
    r.within("sst2", 20, 60, 11, 40, " on its battery")
    r.served_after(40, 10)
    r.quiet(("hv_sst_2", "dc_main_2"))


def _no_battery(r: Result) -> None:
    r.bus()
    r.within("served_pct", 100, 100)
    r.quiet(("dc_battery_1",))


def _feeder(r: Result) -> None:
    r.bus()
    r.within("sst2", 100, 100)
    r.within("sst3", 100, 100)
    r.within("load_mw", 0.88 * r.part("load_mw", 5, 10)[-1], 0.95 * r.part("load_mw", 5, 10)[-1], 11, 29, " without row 3")
    r.quiet(("dc_feeder_3", "rack_3_", "cdu_3_"))


def _pump(r: Result) -> None:
    r.bus()
    r.alarm("cdu_1_a", "pump failed", 10, 0.2)
    r.within("coolant_c", 0, 75)
    r.within("sst2", 100, 100)
    r.within("sst3", 100, 100)
    r.quiet(("cdu_1_a",))


def _strainer(r: Result) -> None:
    r.bus()
    r.warned_before("cdu_5_b", "pressure drop", "run slower")
    r.within("coolant_c", 0, 75)
    r.quiet(("cdu_5_b",))


def _ems(r: Result) -> None:
    r.bus()
    r.within("served_pct", 100, 100)
    grid = r.part("grid_mw", 15)
    highest = max(sum(grid[i : i + 20]) / 20 for i in range(len(grid) - 19))
    r.add(highest <= 24.0, f"Grid power over any 2 s: at most {highest:.2f} MW (limit 24)")
    r.add(max(grid) <= 25.2, f"Shortest peak {max(grid):.2f} MW (at most 5 % above the limit)")


def _smooth(r: Result) -> None:
    before, after = r.part("grid_mw", 5, 20), r.part("grid_mw", 60)
    a, b = max(before) - min(before), max(after) - min(after)
    r.add(b <= 0.6 * a, f"Swing of the grid power: {a:.1f} MW before, {b:.1f} MW after (at most 60 % of it)")
    r.bus()
    r.within("served_pct", 100, 100)


def _double(r: Result) -> None:
    r.bus()
    r.within("sst1", 20, 50, 21, 50, " with one battery container")
    r.served_after(50, 10)


def _module(r: Result) -> None:
    r.bus()
    r.within("limit_mw", 6.80, 6.95, 10.2, 49.9, " after the fault")
    over = max(b - limit for b, limit in zip(r.cols["battery_mw"], r.cols["limit_mw"], strict=True))
    r.add(min(r.cols["battery_mw"]) >= 0 and over <= 0.02, f"Battery power stays {-over:.2f} MW or more below what its converters allow at that moment")
    r.within("served_pct", 20, 40, 21, 50, " in the outage")
    r.alarm("ess_dcdc_1", "module is off", 10, 0.2)
    r.served_after(50, 10)


def _job_order(r: Result, a: float, b: float) -> None:
    """What the scheduler adds: in the outage the important jobs go on and the others wait."""
    r.within("high_pct", 20, 100, a, b, " in the outage")
    r.within("low_pct", 0, 1, a, b, " in the outage")
    before = r.part("compute_pct", 2, 5)
    r.add(min(before) >= 60, f"Computing that the power budget leaves before the fault: {min(before):.0f} % (at least 60 %)")


def _with_jobs(case: str, a: float, b: float) -> Case:
    """A case again, with the scheduler and its power budget. The same limits hold."""
    usual = CASES[case]

    def check(r: Result) -> None:
        usual.check(r)
        _job_order(r, a, b)

    return replace(usual, title=f"{usual.title}, with the scheduler", note=f"As {case}, but the job scheduler holds each SST's load within its power budget and pauses low-priority jobs first.",
                   check=check, start={**(usual.start or {}), "scheduler": "budget"}, panels=(*usual.panels[:2], usual.panels[-1], JOB_PANEL), area=SCHEDULER)


def _stagger(r: Result) -> None:
    before, after = r.part("grid_mw", 5, 20), r.part("grid_mw", 25)
    r.add(max(after) <= 0.9 * max(before), f"Grid peak: {max(before):.1f} MW before, {max(after):.1f} MW after (at most 90 % of it)")
    a, b = max(before) - min(before), max(after) - min(after)
    r.add(b <= 0.2 * a, f"Swing of the grid power: {a:.1f} MW before, {b:.1f} MW after (at most 20 % of it)")
    r.within("compute_pct", 99, 100, 25)
    r.within("served_pct", 100, 100)
    r.bus()


def _converter_heat(r: Result) -> None:
    r.warned_before("ess_dcdc_1", "runs hot", "limits its power")
    r.within("converter_c", 0, 145)
    r.bus()


def _cell(r: Result) -> None:
    r.warned_before("ess_1", "cell voltages far apart", "a cell is too hot")
    r.within("cell_c", 0, 66)
    r.bus()


def _charge(r: Result) -> None:
    gained = r.cols["soc_pct"][-1] - r.cols["soc_pct"][0]
    r.add(gained > 1, f"Battery charge rose by {gained:.1f} points (at least 1)")
    r.within("battery_mw", -7.55, 0.1, 5)
    r.within("served_pct", 100, 100)
    r.bus()


JOB_PANEL = ("Computing and priorities", ["compute_pct", "high_pct", "low_pct"])
STEADY = {"load_profile": "steady"}
GRID_BACK = repaired(40, "The grid is back")
CASES: dict[str, Case] = {
    "PLANT_TRAINING": Case("Training load, nothing fails", "All racks swing together between computing and waiting.", 60, (), _normal, USUAL),
    # Only where the file is there, see load_profiles.py
    **({"PLANT_DGX_H100": Case("DGX H100 training load, nothing fails", "All racks follow the DGX H100 rack profile together, once through: start, training steps with pauses, and idle at the end.",
                               220, (), _normal, USUAL, {"load_profile": "DGX H100"})} if "DGX H100" in load_profiles.PROFILES else {}),
    "PLANT_LOAD_STEPS": Case("Racks from 25 to 100 % and back", "The set power of all racks jumps.", 40, (
        controls(10, "Racks to 100 %", ["dc_main_1", "dc_main_2", "dc_main_3"], rack_load_pct=100.0),
        controls(25, "Racks to 25 %", ["dc_main_1", "dc_main_2", "dc_main_3"], rack_load_pct=25.0)), _normal, USUAL, {**STEADY, "rack_load_pct": 25.0}),
    "PLANT_RIDE_THROUGH": Case("Grid loss at 20 % load", "The batteries can carry this load: nothing may be shed in 30 s without the grid.", 60, (
        fault(10, "The 35 kV supply is lost", "grid_line"), GRID_BACK), _ride_through, USUAL, {**STEADY, "rack_load_pct": 20.0}),
    "PLANT_GRID_LOSS": Case("Grid loss at full load", "The batteries carry about a quarter of the load, the rest is shed. The grid returns after 30 s.", 65, (
        fault(10, "The 35 kV supply is lost", "grid_line"), GRID_BACK), _grid_loss, USUAL, STEADY),
    "PLANT_LONG_OUTAGE": Case("Outage until the batteries are empty", "Starts at 45 % charge. The batteries stop at their reserve of 20 % and the buses go off; the grid returns at 700 s and everything starts again.", 740, (
        fault(5, "The 35 kV supply is lost", "grid_line"), repaired(700, "The grid is back")), _long_outage,
        (("Power", POWER), ("800 V buses", BUS), ("Battery charge", ["soc_pct"]), ("Load served", SERVED)), STEADY, 0.45),
    "PLANT_SST_LOST": Case("One of three SSTs trips", "SST 2 trips at full load. Its rows run on their battery; the other two blocks must not notice.", 65, (
        fault(10, "SST 2 trips", "hv_sst_2"), repaired(40, "SST 2 is switched on again", ("hv_sst_2",))), _one_sst, EACH, STEADY),
    "PLANT_BATTERY_LOST": Case("A battery trips at full load", "The breaker of battery 1 trips. The SST carries the training swings alone.", 40, (
        fault(10, "Battery 1 trips", "dc_battery_1"),), _no_battery, USUAL),
    "PLANT_ROW_LOST": Case("The breaker of one row trips", "Row 3 loses its supply. All other rows must run on.", 45, (
        fault(10, "The breaker of row 3 trips", "dc_feeder_3"), repaired(30, "Row 3 is switched on again", ("dc_feeder_3",))), _feeder, EACH, STEADY),
    "PLANT_PUMP_FAILS": Case("A coolant pump stops", "The pump for 8 racks of row 1 stops. These racks must slow down or switch off before the coolant boils the margin away; no others may.", 180, (
        fault(10, "The pump of CDU 1 A stops", "cdu_1_a"),), _pump, (("Hottest coolant return", ["coolant_c"]), *EACH[:2]), STEADY),
    "PLANT_STRAINER": Case("A coolant strainer clogs", "Within three minutes. The pressure drop must give a warning before the racks have to slow down.", 420, (
        fault(10, "The strainer of CDU 5 B clogs", "cdu_5_b", "strainer"),), _strainer, (("Hottest coolant return", ["coolant_c"]), *EACH[:2]), STEADY),
    "PLANT_GRID_LIMIT": Case("Energy management: grid limit", "Training load. From 10 s the grid power must stay below 24 MW, the batteries give the rest.", 90, (
        controls(10, "Grid limit 24 MW", ["ess_dcdc_1", "ess_dcdc_2", "ess_dcdc_3"], ems_mode="limit_grid", grid_limit_mw=24.0),), _ems, USUAL),
    "PLANT_SMOOTH": Case("Energy management: even grid power", "Training load. From 20 s the batteries take up the swings.", 100, (
        controls(20, "Batteries even out the grid power", ["ess_dcdc_1", "ess_dcdc_2", "ess_dcdc_3"], ems_mode="smooth"),), _smooth, USUAL),
    "PLANT_TWO_FAULTS": Case("Grid loss with a weak battery", "Battery container 1 has already lost its cooling and a converter module of battery 1 is off when the grid fails at full load.", 75, (
        fault(5, "A converter module of battery 1 fails", "ess_dcdc_1"), fault(5, "Battery container 1 loses its cooling", "ess_1", "cooling"),
        fault(20, "The 35 kV supply is lost", "grid_line"), repaired(50, "All is repaired")), _double, EACH, STEADY),
    "BATTERY_MODULE": Case("A converter module fails, then the grid", "Battery converter 1 runs on with three of its four modules and a lower power limit, and the load is shed to match.", 75, (
        fault(10, "A power module of converter 1 stops", "ess_dcdc_1"), fault(20, "The 35 kV supply is lost", "grid_line"), repaired(50, "All is repaired")),
        _module, CONVERTER_PANELS, STEADY, area=CONVERTER),
    "BATTERY_CONVERTER_HEAT": Case("Converter cooling fails at full power", "The batteries deliver 7.5 MW. Converter 1 must warn, then lower its power before it reaches its highest temperature.", 180, (
        fault(20, "The heat sinks of converter 1 no longer cool well", "ess_dcdc_1", "cooling"),), _converter_heat, CONVERTER_PANELS, {**STEADY, "battery_mw": 7.5}, 0.9, CONVERTER),
    "BATTERY_WEAK_CELL": Case("A weak cell at full power", "One cell of container 1 gets six times the resistance. The BMS must see the voltage first and keep the cell below 65 °C.", 600, (
        fault(20, "A cell of battery container 1 becomes weak", "ess_1", "cell"),), _cell, CELL_PANELS, {**STEADY, "battery_mw": 7.5}, 0.9, CONVERTER),
    "BATTERY_CHARGE": Case("Charging for an outage", "Half load. The energy management charges the batteries towards 90 % within the converters' limit.", 180, (
        controls(5, "Charge to 90 %", ["ess_dcdc_1", "ess_dcdc_2", "ess_dcdc_3"], ems_mode="reserve", reserve_pct=90.0),), _charge,
        (("Battery power and its limit", ["battery_mw", "limit_mw"]), ("Battery charge", ["soc_pct"]), ("800 V buses", BUS)), {**STEADY, "rack_load_pct": 50.0}, 0.5, CONVERTER),
}

CASES |= {
    "JOBS_STAGGER": Case("Training swings shifted against each other", "All rows swing together until the scheduler starts at 20 s. The batteries stand by.", 60, (
        controls(20, "The scheduler shifts the swings of the jobs", ["dc_main_1", "dc_main_2", "dc_main_3"], scheduler="priority"),), _stagger, (*USUAL[:2], JOB_PANEL), area=SCHEDULER),
    "JOBS_GRID_LOSS": _with_jobs("PLANT_GRID_LOSS", 11, 40),
    "JOBS_SST_LOST": _with_jobs("PLANT_SST_LOST", 11, 40),
    "JOBS_TWO_FAULTS": _with_jobs("PLANT_TWO_FAULTS", 21, 50),
    "JOBS_BATTERY_MODULE": _with_jobs("BATTERY_MODULE", 21, 50),
}


class Bench:
    """A data center of its own that goes through one case."""

    def __init__(self, case: str) -> None:
        from datacenter import AiDatacenter  # which plays these cases and so needs this module first

        self.case = CASES[case]
        self.plant = AiDatacenter()
        self.plant.tests = None  # a test within a test makes no sense
        self.plant.plant_tests = None
        self.plant.update_controls(self.case.start or {})
        for block in self.plant.blocks:
            block.soc = self.case.soc
        for _ in range(20):  # the plant settles at its load
            self.plant.step(STEP)
        self.start = self.plant.time_sec
        self.waiting = list(self.case.events)
        self.on: list[list[str]] = []
        self.frame = self.plant.last_frame

    @property
    def t(self) -> float:
        return self.plant.time_sec - self.start

    @property
    def ended(self) -> bool:
        return self.t >= self.case.t_end - STEP / 2

    def step(self) -> dict[str, Any]:
        while self.waiting and self.t >= self.waiting[0][0] - 1e-6:
            _, text, act, machines = self.waiting.pop(0)
            act(self.plant)
            if not self.plant.faults:
                self.on = []
            self.on += [[machine, text] for machine in machines]
        self.frame = self.plant.step(STEP)
        return self.frame

    def values(self) -> dict[str, float]:
        dc, machines = self.frame["datacenter"], self.frame["equipment"]

        def hottest(start: str, key: str) -> float:
            return max(m[key] for i, m in machines.items() if i.startswith(start) and key in m)

        running = dc["jobs"]["running"] if dc["jobs"] else []
        served = dc["served_pct"]  # without the scheduler it is the same for all
        hit = [j for j in running if dc["ssts"][j["sst"] - 1]["served_pct"] < 99] or running  # where the supply is short
        speeds = {p: [j["speed_pct"] for j in hit if j["priority"] == p] for p in ("high", "low")}
        return {
            "t": round(self.t, 1), "compute_pct": dc["jobs"]["compute_pct"] if running else served,
            "high_pct": min(speeds["high"], default=served), "low_pct": max(speeds["low"], default=served), **{k: dc[k] for k in ("grid_mw", "load_mw", "battery_mw", "bus_min_v", "bus_max_v", "soc_pct", "coolant_c")},
            "served_pct": dc["served_pct"], "converter_c": hottest("ess_dcdc_", "temp_c"), "cell_c": hottest("ess_", "cell_max_c"),
            "limit_mw": dc["battery_limit_mw"], **{f"sst{s['sst']}": s["served_pct"] for s in dc["ssts"]},
        }


def compute(case: str) -> dict[str, Any]:
    bench, cols, alarms, seen = Bench(case), {}, [], set()
    while not bench.ended:
        frame = bench.step()
        for key, value in bench.values().items():
            cols.setdefault(key, []).append(value)
        for a in frame["alarms"]:
            if (key := (a["equipmentId"], a["message"])) not in seen:
                seen.add(key)
                alarms.append((round(bench.t, 1), a["equipmentId"], a["severity"], a["message"]))
    result = Result(cols, alarms)
    bench.case.check(result)
    return {"case": case, "check": result.checks, "alarms": alarms, "cols": thinned(cols)}


def thinned(cols: dict[str, list[float]]) -> dict[str, list[float]]:
    """Few enough points to draw. Each group keeps its lowest and highest value, so that no dip is lost."""
    n = len(cols["t"])
    size = max(1, math.ceil(2 * n / RECORD_MAX))
    if size < 3:
        return cols
    out: dict[str, list[float]] = {"t": []}
    for a in range(0, n, size):
        t = cols["t"][a : a + size]
        out["t"] += [t[0], t[-1]]
        for key, values in cols.items():
            if key != "t":
                part = values[a : a + size]
                low, high = part.index(min(part)), part.index(max(part))
                out.setdefault(key, []).extend([part[min(low, high)], part[max(low, high)]])
    return out


class PlantTests:
    """Runs the cases in separate processes, a few at a time, keeps the results, and plays one."""

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder
        self.lock = threading.RLock()
        self.results: dict[str, dict[str, Any]] = {}
        self.revision = 0
        self._queue: list[str] = []
        self._batch: list[str] = []
        self._broken: set[str] = set()
        self._workers: dict[str, subprocess.Popen[str]] = {}
        self.played: str | None = None
        self.bench: Bench | None = None
        self.speed, self._held = 2, 0.0
        self._load()

    def _load(self) -> None:
        for case in CASES if self.folder else ():
            file = self.folder / f"{case}.json"
            try:
                if file.exists():
                    self.results[case] = json.loads(file.read_text("utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning("The saved result of %s could not be read: %s", case, exc)

    # ── Computing ───────────────────────────────────────────────────────────

    def start(self, cases: list[str]) -> None:
        if unknown := [c for c in cases if c not in CASES]:
            raise ValueError(f"Unknown system test '{unknown[0]}'")
        with self.lock:
            self.stop()
            self._queue, self._batch, self._broken = list(cases), list(cases), set()
            self._next()

    def _next(self) -> None:
        self.revision += 1
        while self._queue and len(self._workers) < JOBS:
            case = self._queue.pop(0)
            worker = subprocess.Popen([sys.executable, "-B", str(Path(__file__)), case], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True, preexec_fn=lambda: os.nice(10))
            self._workers[case] = worker
            threading.Thread(target=self._wait, args=(case, worker), daemon=True).start()

    def _wait(self, case: str, worker: subprocess.Popen[str]) -> None:
        out, errors = worker.communicate()
        with self.lock:
            if self._workers.get(case) is not worker:
                return  # stopped meanwhile
            del self._workers[case]
            try:
                found = json.loads(out)
                found["passed"] = all(ok for ok, _ in found["check"])
                found["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                self.results[case] = found
                if self.folder:
                    self.folder.mkdir(parents=True, exist_ok=True)
                    new = self.folder / f"{case}.json.new"
                    new.write_text(json.dumps(found), "utf-8")
                    new.replace(self.folder / f"{case}.json")
            except (ValueError, KeyError) as exc:
                self._broken.add(case)
                logger.error("The system test %s failed: %s", case, errors.strip()[-300:] or exc)
            except OSError as exc:
                logger.error("The system test %s could not be saved: %s", case, exc)
            self._next()

    def stop(self) -> None:
        with self.lock:
            workers, self._workers = self._workers, {}
            self._queue, self._batch = [], []
            for worker in workers.values():
                worker.kill()
            self.revision += 1

    def status(self, case: str) -> str:
        if case in self._workers:
            return "computing"
        return "queued" if case in self._queue else "failed" if case in self._broken else "done" if case in self.results else "not run"

    def progress(self) -> dict[str, Any]:
        with self.lock:
            ran = [c for c in self._batch if self.status(c) in ("done", "failed")]
            return {"revision": self.revision, "total": len(self._batch), "done": len(ran),
                    "passed": sum(bool(self.results[c]["passed"]) for c in ran if c not in self._broken)}

    def overview(self) -> dict[str, Any]:
        with self.lock:
            return {"speeds": SPEEDS, "signals": SIGNALS, "cases": [{
                "id": k, "title": c.title, "note": c.note, "area": c.area, "group": GROUPS[c.area], "t_end": c.t_end, "status": self.status(k),
                "panels": [{"title": title, "keys": keys} for title, keys in c.panels],
                **{x: self.results.get(k, {}).get(x) for x in ("passed", "check", "finished_at")},
            } for k, c in CASES.items()]}

    def result(self, case: str) -> dict[str, Any] | None:
        return self.results.get(case)

    # ── Playing ─────────────────────────────────────────────────────────────

    def play(self, case: str) -> None:
        if case not in CASES:
            raise ValueError(f"Unknown system test '{case}'")
        self.played, self.bench, self._held = case, Bench(case), 0.0
        self.revision += 1

    def leave(self) -> None:
        self.played, self.bench = None, None
        self.revision += 1

    def set_speed(self, speed: float) -> None:
        if speed not in SPEEDS:
            raise ValueError(f"speed must be one of {', '.join(map(str, SPEEDS))}")
        self.speed = int(speed)

    def step(self, dt: float) -> dict[str, Any]:
        """The frame of the played case, in place of the live one."""
        bench = self.bench
        if bench.ended:
            self._held += dt
        elif dt > 0:
            for _ in range(self.speed):
                if not bench.ended:
                    bench.step()
        shown: dict[str, Any] = {
            "case": self.played, "title": bench.case.title, "t": round(bench.t, 1), "t_end": bench.case.t_end, "speed": self.speed,
            "state": "finished" if bench.ended else "playing", "on": bench.on,
        }
        if bench.ended:
            shown["live_in"] = math.ceil(max(0.0, LIVE_AFTER_SEC - self._held))
        frame = {**bench.frame, "system_test": shown}
        if self._held >= LIVE_AFTER_SEC:
            self.leave()
        return frame


if __name__ == "__main__":
    print(json.dumps(compute(sys.argv[1])))
