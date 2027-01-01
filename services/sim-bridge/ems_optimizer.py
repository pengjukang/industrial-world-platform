"""Tries ways of using the battery on copies of the live data center and compares what they lead to.

Run as a program, so that the live simulation is not slowed down: the state comes in as JSON, the table goes out.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from typing import Any

import numpy as np

from datacenter import BATTERY_KWH, BATTERY_RESERVE, BLOCKS, AiDatacenter, PowerBlock

WATCH_SEC, SETTLE_SEC, STEP = 60.0, 20.0, 0.1
AIMS = ("smooth_grid", "low_peak", "outage_ready", "low_wear")


def candidates(now: dict[str, Any]) -> list[dict[str, Any]]:
    reserve = now["reserve_pct"]
    return [
        {"ems_mode": "manual", "battery_mw": 0.0},
        *({"ems_mode": "smooth", "reserve_pct": r} for r in sorted({60.0, reserve})),
        *({"ems_mode": "limit_grid", "grid_limit_mw": mw, "reserve_pct": reserve} for mw in (19.5, 21.0, 22.5, 24.0, 25.5)),
        *({"ems_mode": "reserve", "reserve_pct": r} for r in (80.0, 95.0)),
    ]


def snapshot(sim: AiDatacenter) -> dict[str, Any]:
    kept = ("discharge_mw", "charge_mw", "cdu_return", "cdu_racks", "sst_on", "load_average")
    return {"controls": sim._controls_copy(), "faults": sorted(sim.faults), "time_sec": sim.time_sec,
            "blocks": [{k: copy.deepcopy(getattr(block, k)) for k in kept} | {"machines": [dict(vars(m)) for m in machines(block)], "work": block.work.dump()}
                       for block in sim.blocks]}


def machines(block: PowerBlock) -> list[Any]:
    return [block.converter, *block.containers, *block.loops]


def trial(job: tuple[dict[str, Any], dict[str, Any]]) -> dict[str, Any]:
    state, setting = job
    sim = AiDatacenter()
    sim.tests = None
    sim.controls.update({**state["controls"], "running": True, **setting})
    sim.faults.update(state["faults"])
    sim.time_sec = state["time_sec"]
    for block, values in zip(sim.blocks, state["blocks"], strict=True):
        for machine, state_of in zip(machines(block), values["machines"], strict=True):
            vars(machine).update(state_of)
        for name, value in values.items():
            if name == "work":
                block.work.load(value)
            elif name != "machines":
                setattr(block, name, copy.deepcopy(value))
    for _ in range(round(SETTLE_SEC / STEP)):
        sim.step(STEP)
    soc, rows = [b.soc for b in sim.blocks], []
    for _ in range(round(WATCH_SEC / STEP)):
        now = sim.step(STEP)["datacenter"]
        rows.append([now["grid_mw"], now["battery_mw"], now["junction_c"], now["served_pct"], now["load_mw"]])
    grid, battery, junction, served, load = np.array(rows).T
    gained = [(b.soc - was) * 100 * 3600 / WATCH_SEC for b, was in zip(sim.blocks, soc, strict=True)]
    per_hour = sum(gained) / BLOCKS
    found = {
        "setting": setting,
        "grid_peak_mw": round(float(grid.max()), 2),
        "grid_swing_mw": round(float(np.ptp(grid)), 2),
        "junction_swing_k": round(float(np.ptp(junction)), 1),
        "battery_charge_change_pct_per_hour": round(per_hour, 1),
        "battery_full_cycles_per_day": round(float(np.abs(battery).mean()) * 1000 * 24 / 2 / (BLOCKS * BATTERY_KWH), 1),
        "load_served_pct": round(float(served.min())),
    }
    left = [max(0.0, b.soc - BATTERY_RESERVE) * 100 / -rate for b, rate in zip(sim.blocks, gained, strict=True) if rate < -1]
    if left:
        found["hours_until_battery_reserve"] = round(min(left), 2)  # of the first battery to get there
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
    if "grid_line" in sim.faults:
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
