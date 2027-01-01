"""Tries ways of using the battery on copies of the live data center and compares what they lead to.

Run as a program, so that the live simulation is not slowed down: the state comes in as JSON, the table goes out.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from typing import Any

import numpy as np

from datacenter import BATTERY_KWH, BATTERY_RESERVE, AiDatacenter, junction_c

WATCH_SEC, SETTLE_SEC, STEP = 60.0, 20.0, 0.1
AIMS = ("smooth_grid", "low_peak", "outage_ready", "low_wear")


def candidates(now: dict[str, Any]) -> list[dict[str, Any]]:
    reserve = now["reserve_pct"]
    return [
        {"ems_mode": "manual", "battery_mw": 0.0},
        *({"ems_mode": "smooth", "reserve_pct": r} for r in sorted({60.0, reserve})),
        *({"ems_mode": "limit_grid", "grid_limit_mw": mw, "reserve_pct": reserve} for mw in (6.5, 7.0, 7.5, 8.0, 8.5)),
        *({"ems_mode": "reserve", "reserve_pct": r} for r in (80.0, 95.0)),
    ]


def snapshot(sim: AiDatacenter) -> dict[str, Any]:
    return {"controls": sim._controls_copy(), "soc": sim.soc, "faults": sorted(sim.faults), "cdu_return": sim.cdu_return,
            "cdu_racks": sim.cdu_racks, "time_sec": sim.time_sec, "sst_on": sim.sst_on,
            "load_average": sim.load_average}


def trial(job: tuple[dict[str, Any], dict[str, Any]]) -> dict[str, Any]:
    state, setting = job
    sim = AiDatacenter()
    sim.tests = None
    sim.controls = {**state["controls"], "running": True, **setting}
    sim.soc, sim.faults, sim.time_sec = state["soc"], set(state["faults"]), state["time_sec"]
    sim.cdu_return, sim.cdu_racks, sim.sst_on = list(state["cdu_return"]), list(state["cdu_racks"]), state["sst_on"]
    sim.load_average = state["load_average"]
    for _ in range(round(SETTLE_SEC / STEP)):
        sim.step(STEP)
    soc, rows = sim.soc, []
    for _ in range(round(WATCH_SEC / STEP)):
        now = sim.step(STEP)["datacenter"]
        rows.append([now["grid_mw"], now["battery_mw"], now["junction_c"], now["served_pct"], now["load_mw"]])
    grid, battery, junction, served, load = np.array(rows).T
    per_hour = (sim.soc - soc) * 100 * 3600 / WATCH_SEC
    found = {
        "setting": setting,
        "grid_peak_mw": round(float(grid.max()), 2),
        "grid_swing_mw": round(float(np.ptp(grid)), 2),
        "junction_swing_k": round(float(np.ptp(junction)), 1),
        "battery_charge_change_pct_per_hour": round(per_hour, 1),
        "battery_full_cycles_per_day": round(float(np.abs(battery).mean()) * 1000 * 24 / 2 / BATTERY_KWH, 1),
        "load_served_pct": round(float(served.min())),
    }
    if per_hour < -1:
        found["hours_until_battery_reserve"] = round(max(0.0, sim.soc - BATTERY_RESERVE) * 100 / -per_hour, 2)
    return found


def rank(table: list[dict[str, Any]], aim: str) -> list[dict[str, Any]]:
    """Best first. A setting that cannot be kept up for an hour comes after all that can."""
    target = {
        "smooth_grid": lambda r: r["grid_swing_mw"],
        "low_peak": lambda r: r["grid_peak_mw"],
        "low_wear": lambda r: r["junction_swing_k"] + 0.02 * r["battery_full_cycles_per_day"],
        "outage_ready": lambda r: -(r["setting"].get("reserve_pct", 0) if r["setting"]["ems_mode"] == "reserve" else 0),
    }[aim]
    return sorted(table, key=lambda r: (r["load_served_pct"] < 100, r.get("hours_until_battery_reserve", 99) < 1, target(r)))


def compare(sim: AiDatacenter, aim: str) -> dict[str, Any]:
    if aim not in AIMS:
        raise ValueError(f"aim must be one of {', '.join(AIMS)}")
    if not sim.grid_present:
        raise ValueError("The grid is lost: the battery holds the bus, so there is nothing to choose")
    done = subprocess.run([sys.executable, "-B", __file__], input=json.dumps(snapshot(sim)), capture_output=True, text=True,
                          timeout=90, check=False)
    if done.returncode:
        raise ValueError(f"The comparison failed: {done.stderr.strip()[-200:]}")
    table = rank(json.loads(done.stdout), aim)
    now = {k: sim.controls[k] for k in ("ems_mode", "battery_mw", "grid_limit_mw", "reserve_pct")}
    return {"aim": aim, "present_setting": now, "best_first": table, "covers": f"{WATCH_SEC:.0f} s with the present load on copies of "
            "the live twin; nothing was changed. Battery wear and prices are not modelled."}


if __name__ == "__main__":
    os.nice(5)
    given = json.loads(sys.stdin.read())
    with ProcessPoolExecutor(4) as pool:
        print(json.dumps(list(pool.map(trial, [(given, c) for c in candidates(given["controls"])]))))
