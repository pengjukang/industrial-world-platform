"""Tries one setting of controller gains on one plant and prints how the 800 V bus and the currents did.

    python tune.py '{"energy_p": 1.5}' weak
    python tune.py '{"droop": 0.8}' weak dcdc

The run for the SST: 30 % load, a step to 100 %, back to 50 %, and a grid voltage sag to 70 %. The run for the DC/DC
converter of the battery: 30 % load, a step to 90 %, back to 20 %, and then the grid is lost, so that the battery holds
the bus alone.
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
    "pll_grid_comp": ("pll.k_pll_zg",),
}
# The PLL, which synchronises the SST with the grid: bandwidth, damping, and how much of the grid's resistance is made up for
PLL_GAINS = ("pll_speed", "pll_damping", "pll_grid_comp")
# The battery's DC/DC converter. Its inner current loop is not modelled: the response time stands for it.
DCDC_GAINS = ("droop", "response_time", "restoration")
# short-circuit ratio of the grid, and the real reactor and link capacitor as parts of their design values
PLANTS = {"strong": (10.0, 1.0, 1.0), "weak": (3.0, 1.0, 1.0), "strong_low_lc": (10.0, 0.85, 0.85), "weak_high_lc": (3.0, 1.15, 1.15)}
UP, DOWN, SAG, BACK, END = 0.12, 0.2, 0.28, 0.33, 0.42


def set_gains(bench: engine.LiveEngine, gains: dict[str, float]) -> None:
    plant, controller = bench.models[0][:2]
    for name, factor in gains.items():
        if name == "droop":  # the SST's bus reference follows the same droop, so both must have it
            plant.P.bus.R_d *= factor
            controller.P.bus.R_d *= factor
        elif name == "response_time":
            plant.P.bus.tau_bess *= factor
        elif name == "pll_speed":  # bandwidth at the same damping; the controller still lowers it with the grid strength
            controller.pll.Kp *= factor
            controller.pll.Ki *= factor**2
        elif name == "pll_damping":
            controller.pll.Kp *= factor
        elif name == "restoration":
            controller.ctl07.Ki_sec *= factor
        else:
            for path in GAINS[name]:
                section, key = path.split(".")
                controller.P.ctl[section][key] *= factor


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


def score_dcdc(c: dict[str, np.ndarray]) -> dict[str, float]:
    t, bus, battery = c["t"], c["vbus"], c["Pbat"]

    def part(x: np.ndarray, a: float, b: float) -> np.ndarray:
        return x[(t > a) & (t <= b)]

    calm = [part(bus, a + 0.05, b) for a, b in ((UP, DOWN), (DOWN, SAG), (SAG, END))]
    alone = part(battery, SAG, END)
    return {
        "dip_v": round(800 - float(part(bus, UP, DOWN).min()), 1),
        "overshoot_v": round(float(part(bus, DOWN, SAG).max()) - 800, 1),
        "grid_loss_dip_v": round(800 - float(part(bus, SAG, END).min()), 1),
        "grid_loss_error_v": round(abs(800 - float(part(bus, END - 0.02, END).mean())), 2),
        "ripple_v": round(max(float((x - np.polyval(np.polyfit(np.arange(x.size), x, 1), np.arange(x.size))).std()) for x in calm), 2),
        "battery_peak_mw": round(float(alone.max()), 3),
        "battery_overshoot_mw": round(float(alone.max() - part(battery, END - 0.02, END).mean()), 3),
        "tripped": float(c["dcbrk"].min() < 1 or part(c["served"], SAG, END).min() < 99),
    }


def main(gains: dict[str, float], plant: str, converter: str = "sst") -> dict[str, float]:
    scr, k_l, k_c = PLANTS[plant]

    def inputs(t: float) -> dict[str, float]:
        if converter == "dcdc":
            x = {"load": 0.3 if t < UP else 0.9 if t < DOWN else 0.2, "breaker_open_ext": t >= SAG}
        else:
            x = {"load": 0.3 if t < UP else 1.0 if t < DOWN else 0.5, "V_pos_seq_pu": 0.7 if SAG <= t < BACK else 1.0}
        return x | {"SCR_step_pu": 10.0 / scr - 1.0}

    engine.SCENARIOS["TUNE"] = ("", "", inputs, {"g": "", "t": 9.0, "v": [], "k_l": k_l, "k_c": k_c, "check": None})
    bench = engine.LiveEngine("TUNE", "AVG")
    set_gains(bench, gains)
    bench.advance(round(END / engine.DT))
    rows = {k: np.array([r[k] for r in bench.rows]) for k in ("t", "vbus", "lmax", "ipk", "mode", "dcbrk", "Pbat", "served")}
    return score_dcdc(rows) if converter == "dcdc" else score(rows)


if __name__ == "__main__":
    print(json.dumps(main(json.loads(sys.argv[1]), *sys.argv[2:4])))
