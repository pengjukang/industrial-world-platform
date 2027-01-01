"""Tries one setting of the SST's controller gains on one plant and prints how the 800 V bus and the grid current did.

    python tune.py '{"energy_p": 1.5}' weak

The run: 30 % load, a step to 100 %, back to 50 %, and a grid voltage sag to 70 %.
"""

import json
import sys

import numpy as np
from worker import engine

# Multipliers of the design values: what each one changes in the controller
GAINS = {
    "energy_p": ("ctl02.k_Kp_bess",),
    "energy_i": ("ctl02.k_Ki_bess",),
    "feedforward": ("ctl02.f_ff_normal", "ctl02.f_ff_weak"),
    "bus_trim": ("ctl02.Ki_bus_trim",),
    "current_p": ("ctl01.Kp_i",),
}
# short-circuit ratio of the grid, and the real reactor and link capacitor as parts of their design values
PLANTS = {"strong": (10.0, 1.0, 1.0), "weak": (3.0, 1.0, 1.0), "strong_low_lc": (10.0, 0.85, 0.85), "weak_high_lc": (3.0, 1.15, 1.15)}
UP, DOWN, SAG, BACK, END = 0.12, 0.2, 0.28, 0.33, 0.42


def set_gains(controller: object, gains: dict[str, float]) -> None:
    for name, factor in gains.items():
        for path in GAINS[name]:
            section, key = path.split(".")
            controller.ctl[section][key] *= factor


def score(c: dict[str, np.ndarray]) -> dict[str, float]:
    t, bus = c["t"], c["vbus"]

    def part(key: str, a: float, b: float) -> np.ndarray:
        return c[key][(t > a) & (t <= b)]

    after = part("vbus", UP, DOWN)
    calm = np.concatenate([part("vbus", UP + 0.05, DOWN), part("vbus", DOWN + 0.05, SAG)])
    return {
        "dip_v": round(800 - float(after.min()), 1),
        "overshoot_v": round(float(bus[t > UP].max()) - 800, 1),
        "sag_dip_v": round(800 - float(part("vbus", SAG, BACK).min()), 1),
        "ripple_v": round(float(calm.std()), 2),
        "link_max_v": round(float(part("lmax", UP, END).max()), 0),
        "grid_current_pu": round(float(part("ipk", UP, END).max()), 3),
        "tripped": float((c["mode"][t > 0.05] != 1).sum() and c["mode"][-1] != 1) or float(c["dcbrk"].min() < 1),
    }


def main(gains: dict[str, float], plant: str) -> dict[str, float]:
    scr, k_l, k_c = PLANTS[plant]

    def inputs(t: float) -> dict[str, float]:
        load = 0.3 if t < UP else 1.0 if t < DOWN else 0.5
        return {"load": load, "SCR_step_pu": 10.0 / scr - 1.0, "V_pos_seq_pu": 0.7 if SAG <= t < BACK else 1.0}

    engine.SCENARIOS["TUNE"] = ("", "", inputs, {"g": "", "t": 9.0, "v": [], "k_l": k_l, "k_c": k_c, "check": None})
    bench = engine.LiveEngine("TUNE", "AVG")
    set_gains(bench.P, gains)
    bench.advance(round(END / engine.DT))
    return score({k: np.array([r[k] for r in bench.rows]) for k in ("t", "vbus", "lmax", "ipk", "mode", "dcbrk")})


if __name__ == "__main__":
    print(json.dumps(main(json.loads(sys.argv[1]), sys.argv[2])))
