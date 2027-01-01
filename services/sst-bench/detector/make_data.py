"""Simulates faults of random size at random moments in randomly set plants: the data the fault detector learns from.

    python detector/make_data.py <folder> --plants 90 --jobs 6

Every plant (load, grid strength, voltage, background harmonics, reactor and capacitor tolerances, ...) settles once and
then forks: each kind of disturbance goes on from that same moment. One file per plant, so that training and test can be
split by plant. A fixed seed per plant makes the data repeatable, and an interrupted run goes on where it stopped.
"""

import argparse
import glob
import io
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
from worker import RECORD_STEPS, engine

SETTLE_SEC = 0.1
BEFORE_SEC, AFTER_SEC = 0.02, 0.07
REC = RECORD_STEPS * engine.DT
KINDS = ("normal", "load_step", "load_step", "sag", "unbalance", "harmonics", "weak_grid", "frequency", "grid_open", "dispatch",
         "earth", "bus_short", "bus_fault", "feeder_short", "battery_short", "battery_off")
# Plants from number 1000 on get their grid power on request, also export, and the battery makes the difference. Those from
# number 2000 on run for 0.5 s first, mostly at high load, and only every second one gets its power on request
BATTERY_PU = 0.25
ENDING = ("sag", "unbalance", "harmonics", "frequency", "bus_short", "bus_fault", "feeder_short")  # some of these are over after a while
HOT_C, HOT_PAUSES = 92.0, 6


def chip_c() -> float:
    found = [0.0]
    for path in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
        try:
            found.append(int(Path(path).read_text()) / 1000)
        except (OSError, ValueError):
            pass
    return max(found)


def on_request(rng: np.random.Generator, load: float) -> float:
    return float(np.clip(load + rng.uniform(-BATTERY_PU, BATTERY_PU), -BATTERY_PU, 1.0))


def plant(rng: np.random.Generator, by_request: bool) -> dict:
    p = {
        "load": rng.uniform(0.15, 1.0),
        "k_l": rng.uniform(0.85, 1.15),
        "k_c": rng.uniform(0.85, 1.15),
        "base": {
            "V_pos_seq_pu": rng.uniform(0.96, 1.04),
            "V_neg_seq_pu": rng.uniform(0.0, 0.015),
            "delta_neg_rad": rng.uniform(-np.pi, np.pi),
            "f_grid_Hz": rng.uniform(49.9, 50.1),
            "V_harm_pu": engine.HARM * rng.uniform(0.0, 0.25),
            "SCR_step_pu": 10.0 / np.exp(rng.uniform(np.log(3.5), np.log(10.0))) - 1.0,
            "dP_pole_unbal": rng.uniform(-0.05, 0.05),
            "T_cool_in_degC": rng.uniform(30.0, 45.0),
        },
    }
    if by_request:
        p["load"] = rng.choice([0.0, rng.uniform(0.0, 1.0)], p=[0.1, 0.9])
        p["base"]["P_ref_pu"] = on_request(rng, p["load"])
    return p


def disturbance(kind: str, rng: np.random.Generator, p: dict):
    """(size for the record, function of the seconds since it began that gives the changed inputs)"""
    base, ohm = p["base"], float(np.exp(rng.uniform(np.log(1e-3), np.log(0.03))))
    if kind == "load_step":
        to = rng.uniform(0.15, 1.0)
        new = {"load": to} | ({"P_ref_pu": on_request(rng, to)} if "P_ref_pu" in base else {})
        return to, lambda s: new
    if kind == "dispatch":
        power = on_request(rng, p["load"])
        return power, lambda s: {"P_ref_pu": power}
    if kind == "sag":
        v, n = rng.uniform(0.3, 0.88), rng.choice([0.0, rng.uniform(0.02, 0.2)])
        return v, lambda s: {"V_pos_seq_pu": v, "V_neg_seq_pu": n}
    if kind == "unbalance":
        n = rng.uniform(0.04, 0.2)
        return n, lambda s: {"V_neg_seq_pu": n}
    if kind == "harmonics":
        k = rng.uniform(0.5, 1.5)
        return k, lambda s: {"V_harm_pu": engine.HARM * k}
    if kind == "weak_grid":
        scr = rng.uniform(1.5, 2.3)
        return scr, lambda s: {"SCR_step_pu": 10.0 / scr - 1.0}
    if kind == "frequency":
        rate = rng.uniform(3.0, 12.0) * rng.choice([-1, 1])
        return rate, lambda s: {"f_grid_Hz": base["f_grid_Hz"] + float(np.clip(rate * s, -1.5, 1.5))}
    if kind == "grid_open":
        return 1, lambda s: {"breaker_open_ext": True}
    if kind == "earth":
        r, pole = float(np.exp(rng.uniform(np.log(5), np.log(2000)))), int(rng.integers(1, 3))
        return r, lambda s: {"gnd_fault_pole": pole, "R_fault_gnd": r}
    if kind == "bus_short":
        return ohm, lambda s: {"dc_fault_active": True, "R_fault_dc": ohm}
    if kind == "bus_fault":  # between the breakers, so that the battery feeds it too
        return ohm, lambda s: {"dc_bus_fault": True, "R_fault_dc": ohm}
    if kind == "feeder_short":
        n = int(rng.integers(1, 5))
        return n + ohm, lambda s: {"dc_feeder_fault": n, "R_fault_dc": ohm}
    if kind == "battery_short":
        return ohm, lambda s: {"bess_fault": True, "R_fault_dc": ohm}
    if kind == "battery_off":
        return 1, lambda s: {"bess_offline": True}
    return 0, lambda s: {}


def one_plant(job: tuple[int, str]) -> str:
    number, folder = job
    out = Path(folder) / f"plant_{number:04d}.npz"
    if out.exists():
        return f"{number} exists"
    os.nice(10)
    started, rng = time.time(), np.random.default_rng([20261231, number])
    p = plant(rng, by_request=1000 <= number < 2000 or number % 2 == 1 and number > 2000)
    settle = 0.5 if number >= 2000 else SETTLE_SEC
    if number >= 2000:
        p["load"] = max(p["load"], rng.uniform(0.3, 1.05))
    now = {"from": 1e9, "to": 1e9, "change": lambda s: {}}

    def inputs(t: float) -> dict:
        x = {"load": p["load"], **p["base"]}
        return x | now["change"](t - now["from"]) if now["from"] <= t < now["to"] else x

    engine.SCENARIOS["VARIED"] = ("", "", inputs, {"g": "", "t": 9.0, "v": [], "k_l": p["k_l"], "k_c": p["k_c"], "check": None})
    bench = engine.LiveEngine("VARIED", "AVG")
    bench.advance(round(settle / engine.DT))
    runs, labels, starts, ends, sizes, keys = [], [], [], [], [], None
    settling = np.array([list(q.values()) for q in bench.rows], dtype=np.float32)
    for index, kind in enumerate(KINDS):
        for _ in range(HOT_PAUSES):  # a hot machine gets time to cool, but the work goes on
            if chip_c() <= HOT_C:
                break
            time.sleep(2)
        r = np.random.default_rng([20261231, number, index])
        size, change = disturbance(kind, r, p)
        begin = settle + BEFORE_SEC + r.uniform(0, 0.02)  # any phase angle of the grid
        end = begin + r.uniform(0.01, 0.035) if kind in ENDING and r.random() < 0.4 else 9.0
        read, write = os.pipe()
        if (child := os.fork()) == 0:
            code = 1
            try:
                os.close(read)
                now.update({"from": begin, "to": end, "change": change})
                skip = len(bench.rows) - round(0.02 / REC)
                bench.advance(round((begin + AFTER_SEC - settle) / engine.DT))
                rows = bench.rows[skip:]
                buffer = io.BytesIO()
                np.savez(buffer, keys=list(rows[0]), x=np.array([list(q.values()) for q in rows], dtype=np.float32))
                with os.fdopen(write, "wb") as pipe:
                    pipe.write(buffer.getvalue())
                code = 0
            finally:
                os._exit(code)
        os.close(write)
        with os.fdopen(read, "rb") as pipe:
            data = pipe.read()
        if os.waitpid(child, 0)[1] or not data:
            print(f"plant {number}, {kind}: failed", flush=True)
            continue
        with np.load(io.BytesIO(data)) as found:
            keys, x = found["keys"], found["x"]
        runs.append(x)
        labels.append(kind)
        starts.append(begin)
        ends.append(end)
        sizes.append(size)
    length = min(len(x) for x in runs)
    new = out.with_suffix(".new.npz")
    np.savez_compressed(new, keys=keys, x=np.stack([x[:length] for x in runs]), label=labels, start=starts, end=ends, size=sizes, settling=settling,
                        load=p["load"], scr=10.0 / (1 + p["base"]["SCR_step_pu"]), k_l=p["k_l"], k_c=p["k_c"])
    new.replace(out)
    return f"{number} {len(runs)} runs in {time.time() - started:.0f} s, chip {chip_c():.0f} C"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--plants", type=int, default=200)
    ap.add_argument("--first", type=int, default=0)
    ap.add_argument("--jobs", type=int, default=6)
    a = ap.parse_args()
    Path(a.folder).mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(a.jobs) as pool:
        for text in pool.map(one_plant, [(n, a.folder) for n in range(a.first, a.first + a.plants)]):
            print(time.strftime("%H:%M"), text, flush=True)
