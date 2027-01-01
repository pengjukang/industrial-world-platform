"""One run of a frequency sweep on the full SST model: the recorders at the 35 kV connection and at the 800 V bus.

    python sweep.py positive '{"scr_per_sst": 10, "load": 0.95}' <file.npz>

`none` records the same run without an injection, so that the normal operation can be subtracted. `positive` and
`negative` add small voltages to the grid voltage whose vector turns at f1 + f and f1 - f: two independent disturbances,
because a converter answers a voltage at f1 + f also with a current at f1 - f. `bus` draws small currents from the 800 V
bus. Many frequencies are injected at once, each a whole number of turns in the record, so that they do not mix.
"""

import json
import sys

import numpy as np
from tune import set_gains
from worker import engine

RECORD_SEC = 0.5
SETTLE_SEC, INJECTED_BEFORE_SEC = 0.35, 0.25
GRID_PU, BUS_PU = 0.002, 0.002  # size of one injected voltage or current, in parts of the rated one
F_MIN, F_MAX, TONES = 2.0, 5000.0, 90


def tones(f1: float) -> np.ndarray:
    """Spread evenly on a logarithmic scale. Multiples of the grid frequency are left out: harmonics are there already."""
    step = 1.0 / RECORD_SEC
    f = np.unique(np.round(np.geomspace(F_MIN, F_MAX, TONES) / step)) * step
    near = np.abs(f / f1 - np.round(f / f1)) * f1 < step / 2
    return np.where(near, f + step, f)


def vector(abc: np.ndarray) -> np.ndarray:
    turn = np.exp(2j * np.pi / 3)
    return 2 / 3 * (abc[0] + turn * abc[1] + turn**2 * abc[2])


def knows_the_grid(block: object, scr: float) -> None:
    """In normal operation the controller has measured the grid and set its gains for it. Its measuring pulses would
    disturb the record, so it gets the result and sends none."""
    est = block.est
    z = est.Z_base / scr
    est.scr, est.z = scr, complex(z, 5 * z) / 26**0.5
    est.count, est.fresh = 1, True
    est.step = lambda *_: 0.0
    block.k_bw, block.di_d_max, block.k_wg_e = block._schedule(scr)


def main(kind: str, setting: dict[str, float], file: str) -> None:
    scr, load = setting["scr_per_sst"], setting["load"]
    fixed = {"load": load, "SCR_step_pu": 10.0 / scr - 1.0} | ({"P_ref_pu": setting["grid_pu"]} if "grid_pu" in setting else {})
    engine.SCENARIOS["SWEEP"] = ("", "", lambda t: fixed, {"g": "", "t": 99.0, "v": [], "check": None})
    bench = engine.LiveEngine("SWEEP", "AVG")
    plant, control, _, _ = bench.models[0]
    set_gains(bench, setting.get("gains", {}))
    knows_the_grid(control.scr_block, scr)
    dt, grid = engine.DT, plant.P.grid
    f1 = float(grid.f_nom)
    f = tones(f1)
    phase = np.random.default_rng(3).uniform(0, 2 * np.pi, len(f))
    begin, first = round(SETTLE_SEC / dt), round((SETTLE_SEC + INJECTED_BEFORE_SEC) / dt)
    count = round(RECORD_SEC / dt)
    last = first + count
    t = np.arange(last + 50) * dt
    fade = np.clip((t - t[begin]) / 0.05, 0, 1)
    signal = np.zeros(len(t), complex)
    if kind != "none":
        for one, p in zip(f, phase, strict=True):
            turning = {"positive": f1 + one, "negative": f1 - one, "bus": one}[kind]
            signal += np.exp(1j * (2 * np.pi * turning * t + p))
        signal *= fade * (BUS_PU * plant.P.sys.P_rated / plant.P.bus.V_bus_nom if kind == "bus" else GRID_PU * grid.V_phase_pk)
    record = {name: np.zeros(count, complex) for name in ("e", "v", "i")} | {name: np.zeros(count) for name in ("bus", "load", "draw")}
    n = 0

    grid_step, bus_step, plant_step = plant.grid.source.step, plant.bus.pole.step, plant.step

    def source(*args: object) -> tuple[np.ndarray, float]:
        e, theta = grid_step(*args)
        if kind in ("positive", "negative"):
            e = e + np.real(signal[n] * np.exp(-2j * np.pi / 3 * np.arange(3)))
        return e, theta

    def bus(i_p: float, i_n: float, b_p: float, b_n: float, l_p: float, l_n: float, c: float) -> tuple[float, float]:
        draw = signal[n].real if kind == "bus" else 0.0
        before = plant.bus.pole.V_pos + plant.bus.pole.V_neg
        after = bus_step(i_p, i_n, b_p, b_n, l_p + draw, l_n + draw, c)
        if first <= n < last:
            record["bus"][n - first] = (before + sum(after)) / 2
            record["load"][n - first], record["draw"][n - first] = (l_p + l_n) / 2, draw
        return after

    def step(*args: object, **more: object) -> dict:
        nonlocal n
        # At the 35 kV connection: with the damping branch, which draws its own current beside the SST's strings
        v_before, i_before = vector(plant.grid.v_pcc), vector(plant.grid.cable.i_g_cable)
        string_before = vector(plant.i_s)
        out = plant_step(*args, **more)
        if first <= n < last:
            k = n - first
            # The source holds its voltage during a step, so voltage and current belong to the middle of it
            record["e"][k] = vector(plant.grid.source.e_grid)
            record["v"][k] = (v_before + vector(plant.grid.v_pcc)) / 2
            # During the step the damping resistor already carries the strings' new current
            record["v"][k] -= grid.R_damp / 2 * (vector(plant.i_s) - string_before)
            record["i"][k] = (i_before + vector(plant.grid.cable.i_g_cable)) / 2
        n += 1
        return out

    plant.grid.source.step, plant.bus.pole.step, plant.step = source, bus, step
    bench.advance(last)
    row = bench.rows[-1]
    at = np.round(f * RECORD_SEC).astype(int)
    base = round(f1 * RECORD_SEC)
    spectra = {}
    for name in ("e", "v", "i"):
        all_bins = np.fft.fft(record[name]) / count
        spectra[name + "1"], spectra[name + "2"], spectra[name + "0"] = all_bins[base + at], all_bins[(base - at) % count], all_bins[base]
    for name in ("bus", "load", "draw"):
        all_bins = np.fft.fft(record[name]) / count
        spectra[name], spectra[name + "0"] = all_bins[at], all_bins[0]
    k_grid = scr / 10.0
    still = record["i"] * np.exp(-2j * np.pi * f1 * np.arange(count) * dt)  # the current as it would stand still
    swing = np.abs(np.fft.fft(still - still.mean())) / count
    strongest = int(swing[1 : count // 2].argmax()) + 1
    modes = [r["mode"] for r in bench.rows[-int(RECORD_SEC / dt / 50) :]]
    np.savez(file, f=f, f1=f1, r_g=grid.R_g, l_g=grid.L_g / k_grid, z_base=grid.Z_base, l_s=grid.L_s, c_damp=grid.C_damp, r_damp=grid.R_damp, p_rated=plant.P.sys.P_rated, grid_connected=all(m == 1 for m in modes),
             swing=np.std(still) / plant.P.sys.I_rated_pk, swing_hz=strongest / RECORD_SEC,
             p_mw=row["P"], q_mvar=row["Q"], vbus=row["vbus"], bat_mw=row["Pbat"], served=row["served"], scr_seen=row["scr"], **spectra)


if __name__ == "__main__":
    main(sys.argv[1], json.loads(sys.argv[2]), sys.argv[3])
