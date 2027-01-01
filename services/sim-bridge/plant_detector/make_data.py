"""Runs of one power block of the live data center's model with faults of random size at random moments: what the plant
detector learns from.

    python plant_detector/make_data.py <folder> --runs 240 --jobs 6

Every run has its own plant: resistances, cooling and coolant temperatures differ a little, as they do between machines.
Load and battery power change every one to four minutes. Each machine gets a fault of its own, or none.
"""

import argparse
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import components as c
import condition
import datacenter as dc
import numpy as np
from net import CLASSES, NOISE, SIGNALS

SECONDS = 720
FRAME_SEC = 0.2
STEP_SEC = 0.002  # coarser than the live model's: the detector sees one value a second, and those agree within its sensors' noise
MACHINES = {"sst": ("sst",), "dcdc": ("ess_dcdc",), "bms": ("ess_1", "ess_2"), "cdu": tuple(f"cdu_{r}_{s}" for r in range(1, 5) for s in "ab")}
NEVER = 10 * SECONDS


def own_plant(rng: np.random.Generator) -> None:
    """Sets this plant's own constants, and how bad its faults are. One process runs one plant at a time."""
    near = lambda spread: float(rng.uniform(1 - spread, 1 + spread))  # noqa: E731
    c.DCDC_K_PER_KW, c.DCDC_COOLANT_C = 6.0 * near(0.1), 35.0 + rng.uniform(-3, 3)
    c.CELL_OHM, c.CELL_W_PER_K, c.BATTERY_COOLANT_C = 0.0005 * near(0.15), 2.0 * near(0.1), 25.0 + rng.uniform(-3, 3)
    c.STRAINER_KPA = 30.0 * near(0.1)
    usual, coolant = near(0.04), 35.0 + rng.uniform(-2, 2)
    dc.junction_c = lambda p: coolant + (condition.sst_junction_c(abs(p)) - 35.0) * usual
    c.SST_BAD_COOLING = float(rng.uniform(1.12, 1.5))
    c.DCDC_BAD_COOLING = float(rng.uniform(1.4, 3.0))
    c.WEAK_CELL_FACTOR = float(rng.uniform(2.0, 8.0))
    c.BAD_COOLING_SHARE = float(rng.uniform(0.05, 0.5))
    c.CLOG_SEC, c.CLOGGED = float(rng.uniform(120, 900)), float(rng.uniform(6, 25))


def one_run(job: tuple[int, str]) -> str:
    number, folder = job
    out = Path(folder) / f"run_{number:04d}.npz"
    if out.exists():
        return f"{number} exists"
    os.nice(10)
    started, rng = time.time(), np.random.default_rng([20270101, number])
    own_plant(rng)
    controls = {"load_profile": str(rng.choice(dc.LOAD_PROFILES)), "rack_load_pct": 100.0, "battery_mw": 0.0, "ems_mode": "manual", "grid_limit_mw": 27.0,
                "reserve_pct": 80.0, "breakers": dict.fromkeys(dc.BREAKERS, True)}
    faults: set[str] = set()
    block = dc.PowerBlock(1, controls, faults)
    block.soc = float(rng.uniform(0.35, 0.9))
    plan = {}  # machine -> kind, start
    for family, machines in MACHINES.items():
        for machine in machines:
            kind = int(rng.integers(0, len(CLASSES[family]))) if rng.random() < 0.6 else 0
            plan[machine] = (family, kind, float(rng.uniform(150, SECONDS - 200)) if kind else NEVER)
    rows, strainer, t, change = [], [], 0.0, 0.0
    swing = float(rng.uniform(0, dc.SWING_PERIOD_SEC))  # the values may be taken at any moment of the racks' swings
    sizes = {name: n for n, name in enumerate(m for ms in MACHINES.values() for m in ms)}
    for frame in range(round(SECONDS / FRAME_SEC)):
        if t >= change:
            change = t + rng.uniform(60, 240)
            controls["rack_load_pct"] = float(rng.choice([100.0, rng.uniform(0, 100)], p=[0.4, 0.6]))
            controls["ems_mode"] = str(rng.choice(dc.EMS_MODES, p=[0.45, 0.25, 0.15, 0.15]))
            controls["battery_mw"] = float(rng.choice([0.0, rng.uniform(-7.5, 7.5)], p=[0.3, 0.7]))
            controls["grid_limit_mw"] = float(rng.uniform(15, 27))
        for machine, (family, kind, start) in plan.items():
            if kind and t >= start:
                faults.add(c.fault_name(block.id(machine), CLASSES[family][kind]))
        block.v_min = block.v_max = block.v
        for n in range(1, round(FRAME_SEC / STEP_SEC) + 1):
            block.electrical_step(STEP_SEC, swing + t + n * STEP_SEC)
        block.slow_step(FRAME_SEC)
        t += FRAME_SEC
        if frame % round(1 / FRAME_SEC) == 0:
            board = dc.Board()
            block.report(board, 35.0)
            rows.append([float(board.equipment[block.id(m)][k]) for m, (family, *_) in plan.items() for k in SIGNALS[family]])
            strainer.append([loop.resistance for loop in block.loops])
    new = out.with_suffix(".new.npz")
    np.savez_compressed(new, x=np.array(rows, dtype=np.float32), machines=list(sizes), families=[plan[m][0] for m in sizes], kinds=[plan[m][1] for m in sizes],
                        starts=[plan[m][2] for m in sizes], strainer=np.array(strainer, dtype=np.float32))
    new.replace(out)
    return f"{number} in {time.time() - started:.0f} s"


def read(file: Path, noise: float, seed: int) -> list[dict]:
    """The machines of a run: measured values with the sensors' noise, and what really happened."""
    rng, found = np.random.default_rng([seed, int(file.stem[4:])]), []
    with np.load(file) as d:
        x, column, cdu = d["x"], 0, 0
        for machine, family, kind, start in zip(d["machines"], d["families"], d["kinds"], d["starts"], strict=True):
            family, values = str(family), {}
            for k in SIGNALS[family]:
                values[k] = x[:, column].astype(np.float64) + noise * NOISE[k] * rng.standard_normal(len(x))
                column += 1
            unit = {"machine": str(machine), "family": family, "kind": int(kind), "start": float(start), "values": values}
            if family == "cdu":
                unit["strainer"], cdu = d["strainer"][:, cdu], cdu + 1
            found.append(unit)
    return found


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--runs", type=int, default=240)
    ap.add_argument("--first", type=int, default=0)
    ap.add_argument("--jobs", type=int, default=6)
    a = ap.parse_args()
    Path(a.folder).mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(a.jobs) as pool:
        for n, text in enumerate(pool.map(one_run, [(n, a.folder) for n in range(a.first, a.first + a.runs)]), 1):
            print(f"  run {n} of {a.runs}: {text}", flush=True)
