"""Wideband stability of the data center at its two interfaces, from a frequency sweep on the full SST model.

Recorders at the 35 kV connection (POC) measure how the SST answers small injected voltages (services/sst-bench/sweep.py).
That gives its admittance matrix Y in the dq frame. With the grid impedance Z the loop is L = Z Y; the generalised Nyquist
criterion on the eigenvalues of L tells whether grid and SST are stable together, and with what margin. Middlebrook's
criterion, |Z| |Y| below 1/2 at every frequency, is simpler and stricter than needed. At the 800 V bus the same is done
with one quantity: output impedance of SST and battery against the input impedance of the rack supplies.
"""

from __future__ import annotations

import json
import logging
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from blocks import BLOCKS
from sst_tests import BENCH, CATALOGUE, MODEL
from stability_plots import PLOTS
from tuning import DCDC_GAINS, GAINS, PLL_GAINS

logger = logging.getLogger("uvicorn.error")
RUNS = ("none", "positive", "negative", "bus")
MIDDLEBROOK = 0.5  # 6 dB between the impedances
GOOD_DB, GOOD_DEG = 6.0, 30.0  # usual targets for gain and phase margin
FINE = 1500  # points between the measured ones, for the crossings
STEADY_PU = 0.02  # the grid current may move this much by itself
KEPT = 20  # studies that are saved
ABOUT = (
    "Small-signal result from 2 Hz to 5 kHz on the averaged 50 Hz, 9.3 MW SST model, not on the live twin. All connected SSTs are taken "
    "as equal and as sharing the grid. The grid is a resistance and a reactance: cable capacitance, filters and other plants nearby "
    "would add resonances. Switching ripple is not in the model."
)
TO_DQ = np.array([[0.5, 0.5], [-0.5j, 0.5j]])  # from (d + jq, d - jq) to (d, q)


def setting_of(scr: float, load_pct: float, battery_mw: float, ssts: int, gains: dict[str, float]) -> dict[str, Any]:
    """What one SST has to be simulated with. `scr` is the strength of the grid in ratings of all three SSTs, which share it."""
    unknown = [g for g in gains if g not in {**GAINS, **DCDC_GAINS, **PLL_GAINS}]
    if unknown:
        raise ValueError(f"Unknown gain '{unknown[0]}'. Gains: {', '.join([*GAINS, *DCDC_GAINS, *PLL_GAINS])}")
    load = round(load_pct / 100, 2)
    setting = {"scr": round(scr, 2), "load": load, "ssts": ssts, "scr_per_sst": round(scr * BLOCKS / ssts, 2)}
    if battery_mw:
        setting |= {"battery_mw": battery_mw, "grid_pu": round(load - battery_mw / ssts / MODEL["mw"], 4)}
    return setting | ({"gains": gains} if gains else {})


def db(x: Any) -> Any:
    return 20 * np.log10(np.maximum(np.abs(x), 1e-12))


def grid_dq(f: np.ndarray, f1: float, r: float, l: float) -> np.ndarray:  # noqa: E741
    """Grid impedance seen from the turning frame, as the matrix for (d + jq, d - jq)."""
    z = np.zeros((len(f), 2, 2), complex)
    z[:, 0, 0], z[:, 1, 1] = r + 2j * np.pi * (f + f1) * l, r + 2j * np.pi * (f - f1) * l
    return z


def passive_dq(f: np.ndarray, base: dict[str, Any]) -> np.ndarray:
    """det(1 + Z Y) with only resistors, reactors and the damping branch in place of the SST. It is stable for certain, and at
    both ends of the sweep it points where the SST's own does, so it shows how far a stable curve turns."""
    det = np.ones(len(f), complex)
    for s in (2j * np.pi * (f + float(base["f1"])), 2j * np.pi * (f - float(base["f1"]))):
        c, r = float(base["c_damp"]), float(base["r_damp"])
        y = s * c / (1 + s * r * c) + 1 / (float(base["z_base"]) + s * float(base["l_s"]))
        det *= 1 + (float(base["r_g"]) + s * float(base["l_g"])) * y
    return det


def measure(runs: dict[str, Any]) -> dict[str, Any]:
    """Impedances from the four records. Everything that is there without an injection is subtracted."""
    base = runs["none"]
    f, f1 = np.asarray(base["f"]), float(base["f1"])
    turn = np.exp(-1j * np.angle(base["v0"]))  # d axis along the voltage at the POC

    def pair(name: str) -> np.ndarray:
        columns = []
        for kind in ("positive", "negative"):
            up, down = ((runs[kind][name + side] - base[name + side]) * turn for side in "12")
            columns.append(np.stack([up, np.conj(down)], axis=-1))
        return np.stack(columns, axis=-1)

    e, v, i = pair("e"), pair("v"), pair("i")
    y, z = i @ np.linalg.inv(v), grid_dq(f, f1, float(base["r_g"]), float(base["l_g"]))
    # The voltage over the known grid impedance, as recorded and as the recorded current gives it
    wrong = np.linalg.norm(e - v - z @ i, axis=(1, 2)) / np.linalg.norm(e - v, axis=(1, 2))
    bus, load, draw = (runs["bus"][k] - base[k] for k in ("bus", "load", "draw"))
    return {"f": f, "y": y, "z": z, "recorder_error": wrong, "y_rack": load / bus, "z_bus": -bus / (load + draw)}


def _between(f: np.ndarray, values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    fine = np.geomspace(f[0], f[-1], FINE)
    flat = values.reshape(len(f), -1)
    found = np.stack([np.interp(np.log(fine), np.log(f), flat[:, k]) for k in range(flat.shape[1])], axis=1)
    return fine, found.reshape(len(fine), *values.shape[1:])


def _loci(loop: np.ndarray) -> np.ndarray:
    """Eigenvalues, each followed from one frequency to the next."""
    found = np.linalg.eigvals(loop)
    for k in range(1, len(found)):
        if np.abs(found[k] - found[k - 1]).sum() > np.abs(found[k][::-1] - found[k - 1]).sum():
            found[k] = found[k][::-1]
    return found


def margins(f: np.ndarray, loop: np.ndarray, stable_one: Callable[[np.ndarray], np.ndarray] | None = None) -> dict[str, Any]:
    """Margins of the loop, a matrix or a number per frequency, by its Nyquist curves around -1. stable_one: det(1 + L) of
    a loop known to be stable with the same ends, needed when L does not end on the real axis."""
    f, loop = _between(f, loop)
    curves = _loci(loop) if loop.ndim == 3 else loop[:, None]
    gain: list[tuple[float, float]] = []
    lowest: list[tuple[float, float]] = []
    phase: list[tuple[float, float]] = []
    for c in curves.T:
        crossed = np.nonzero((np.diff(np.sign(c.imag)) != 0) & (c.real[:-1] < 0))[0]
        for k in crossed:
            at = abs(float(c.real[k]))
            (gain if at < 1 else lowest).append((float(-db(at)), float(f[k])))
        for k in np.nonzero(np.diff(np.sign(np.abs(c) - 1)) != 0)[0]:
            phase.append((float(180 - abs(np.degrees(np.angle(c[k])))), float(f[k])))
    away = np.abs(1 + curves)
    k = int(np.argmin(away.min(axis=1)))
    det = np.prod(1 + curves, axis=1)
    turns = np.unwrap(np.angle(det)) - (np.unwrap(np.angle(stable_one(f))) if stable_one else 0.0)
    # Both ends of the curve are real, or those of a stable one are taken off, so the winding from 0 Hz to the highest frequency is a whole number of half turns
    half_turns = round(float(turns[-1] - turns[0]) / math.pi)
    return {
        "stable": half_turns == 0, "encirclements": -half_turns,
        "gain_margin": min(gain) if gain else None, "gain_reduction_margin": max(lowest) if lowest else None,
        "phase_margin": min(phase) if phase else None,
        "distance": (float(away.min()), float(f[k])), "curves": curves, "f": f,
    }


def _pair(found: tuple[float, float] | None, unit: str) -> dict[str, float] | None:
    return None if found is None else {unit: round(found[0], 1), "at_hz": float(f"{found[1]:.3g}")}


def _ranges(f: np.ndarray, over: np.ndarray) -> list[str]:
    edges = np.flatnonzero(np.diff(np.concatenate([[0], over.astype(int), [0]])))
    return [f"{f[a]:.0f} to {f[b - 1]:.0f} Hz" for a, b in edges.reshape(-1, 2)]


def _judge(m: dict[str, Any]) -> str:
    if not m["stable"]:
        return "unstable"
    good = m["distance"][0] >= 0.5 and (m["gain_margin"] is None or m["gain_margin"][0] >= GOOD_DB) and (
        m["gain_reduction_margin"] is None or -m["gain_reduction_margin"][0] >= GOOD_DB) and (
        m["phase_margin"] is None or m["phase_margin"][0] >= GOOD_DEG)
    return "stable with good margins" if good else "stable, but with a small margin"


def assess(runs: dict[str, Any], setting: dict[str, Any]) -> dict[str, Any]:
    """The report and the curves for the plots."""
    base = runs["none"]
    point = {
        "grid_mw_per_sst": round(float(base["p_mw"]), 2), "battery_mw_per_sst": round(float(base["bat_mw"]), 2),
        "bus_v": round(float(base["vbus"]), 1), "load_served_pct": round(float(base["served"])),
    }
    if not bool(base["grid_connected"]) or float(base["swing"]) > STEADY_PU:
        moves = (f"the grid current already moves by {100 * float(base['swing']):.0f} % of its rated value, mostly at {float(base['swing_hz']):.0f} Hz"
                 if bool(base["grid_connected"]) else "the SST already leaves normal grid operation")
        return {"verdict": "no steady operation", "operating_point": point, "explanation": f"Without any injection {moves} at this "
                "setting. Margins exist only for steady operation, so there are none: take a stronger grid, less load or other gains."}
    m = measure(runs)
    f, z, y = m["f"], m["z"], m["y"]
    turned = TO_DQ @ y @ np.linalg.inv(TO_DQ)
    sst = np.stack([1 / turned[:, 0, 0], 1 / turned[:, 1, 1]])
    ratio = np.linalg.norm(z, 2, axis=(1, 2)) * np.linalg.norm(y, 2, axis=(1, 2))
    bus_loop = m["z_bus"] * m["y_rack"]
    poc, bus = margins(f, z @ y, lambda at: passive_dq(at, base)), margins(f, bus_loop)
    worst = int(ratio.argmax())
    report = {
        "verdict": _judge(poc) if "good" not in _judge(poc) else _judge(bus),
        "operating_point": point,
        "poc_35kv": {
            "state": _judge(poc), "encirclements_of_minus_1": poc["encirclements"],
            "gain_margin": _pair(poc["gain_margin"], "db"), "phase_margin": _pair(poc["phase_margin"], "deg"),
            "closest_to_minus_1": {"distance": round(poc["distance"][0], 2), "at_hz": float(f"{poc['distance'][1]:.3g}")},
            "middlebrook_met": bool((ratio < MIDDLEBROOK).all()),
            "middlebrook_ratio_over_half_at": _ranges(f, ratio >= MIDDLEBROOK),
            "largest_ratio": {"db": round(float(db(ratio[worst])), 1), "at_hz": round(float(f[worst]))},
        },
        "bus_800v": {
            "state": _judge(bus), "gain_margin": _pair(bus["gain_margin"], "db"), "phase_margin": _pair(bus["phase_margin"], "deg"),
            "closest_to_minus_1": {"distance": round(bus["distance"][0], 2), "at_hz": float(f"{bus['distance'][1]:.3g}")},
            "middlebrook_met": bool((np.abs(bus_loop) < MIDDLEBROOK).all()),
            "largest_ratio": {"db": round(float(db(bus_loop).max()), 1), "at_hz": round(float(f[np.abs(bus_loop).argmax()]))},
            "rack_impedance_at_low_frequency_mohm": round(float((1 / m["y_rack"][f < 50]).real.mean()) * 1e3),
        },
        "recorder_check": f"voltage over the known grid impedance: {100 * m['recorder_error'].max():.1f} % off at the worst frequency, {100 * np.median(m['recorder_error']):.1f} % in the middle",
    }
    if poc["stable"] and poc["gain_margin"]:
        scr = setting["scr"] / 10 ** (poc["gain_margin"][0] / 20)
        report["poc_35kv"]["instability_expected_below_scr"] = round(scr, 1)
        report["poc_35kv"]["about_that_scr"] = (f"with the gains as they are now and swinging near {poc['gain_margin'][1]:.0f} Hz; the "
                                                "controller changes its gains when it measures a weaker grid, so sweep again there")
    keep = np.linspace(0, FINE - 1, 500).astype(int)
    curves = {
        "f": f, "z_grid_db": db(z[:, 0, 0]), "z_grid_deg": np.degrees(np.angle(z[:, 0, 0])),
        "sst_db": db(sst), "sst_deg": np.degrees(np.angle(sst)), "ratio_db": db(ratio), "bus_ratio_db": db(bus_loop),
        "z_bus_db": db(m["z_bus"] * 1e3), "z_rack_db": db(1e3 / m["y_rack"]),
        "nyquist": [[poc["curves"].T[:, keep].real, poc["curves"].T[:, keep].imag], [bus["curves"].T[:, keep].real, bus["curves"].T[:, keep].imag]],
    }
    return {**report, "curves": {k: _plain(v) for k, v in curves.items()}}


def meaning(name: str, found: dict[str, Any]) -> str:
    """What the Middlebrook result of a connection says, for readers who take "not met" for a danger."""
    sides = ("The grid is the source and the SSTs are the load." if name == "poc_35kv" else
             "SST and battery are the source and the racks are the load.")
    if found["middlebrook_met"]:
        return f"{sides} Met: the source impedance stays below half the load impedance at every frequency, so stability is certain without looking further."
    verdict = ("The Nyquist margins decide, and they say: " + found["state"] + ".")
    return (f"{sides} Not met: in the frequencies listed the source impedance is over half the load impedance. That alone means neither "
            f"instability nor a risk, because the criterion is sufficient but not necessary. {verdict}"
            + (" At a converter's grid connection this is usual at high frequency, where both sides are inductive." if name == "poc_35kv" else ""))


def no_margin(found: dict[str, Any]) -> dict[str, str]:
    """A margin without a number is unlimited, not missing: the curve never comes to where it would be read."""
    size = 10 ** (found["largest_ratio"]["db"] / 20)
    return {
        "phase_margin": "unlimited, which is the best case: the loop never reaches size 1 (0 dB) between 2 Hz and 5 kHz, and the phase margin is read there"
        + (f"; at most it is {size:.2g}, at {found['largest_ratio']['at_hz']} Hz. No phase shift could make it unstable" if size < 1 else ""),
        "gain_margin": "unlimited: no curve crosses the negative real axis between 2 Hz and 5 kHz, and the gain margin is read there",
    }


def _plain(value: Any) -> Any:
    return [_plain(v) for v in value] if isinstance(value, list) else np.round(value, 4).tolist()


def _run(kind: str, setting: dict[str, Any], folder: Path) -> None:
    env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    done = subprocess.run([sys.executable, "-B", str(BENCH / "sweep.py"), kind, json.dumps(setting), str(folder / f"{kind}.npz")],
                          capture_output=True, text=True, timeout=1200, env=env, check=False, preexec_fn=lambda: os.nice(12))
    if done.returncode:
        raise RuntimeError(done.stderr.strip()[-300:])


def record(setting: dict[str, Any], folder: Path) -> dict[str, dict[str, Any]]:
    """The four records of one setting, one after the other."""
    found = {}
    for kind in RUNS:
        _run(kind, setting, folder)
        with np.load(folder / f"{kind}.npz") as file:
            found[kind] = dict(file)
    return found


class StabilityStudies:
    def __init__(self, folder: Path | None = None, jobs: int | None = None, run: Any = _run) -> None:
        self.folder, self.jobs, self._run = folder, jobs or int(os.environ.get("FORGEWORLD_SST_JOBS", 4)), run
        self.lock = threading.Lock()
        self.studies: dict[str, dict[str, Any]] = {}
        self.status: dict[str, Any] = {"state": "not run"}
        for file in sorted(folder.glob("*.json")) if folder and folder.exists() else []:
            try:
                self.studies[file.stem] = json.loads(file.read_text("utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning("A saved stability study could not be read: %s", exc)
        if self.studies:
            self.status = self._public(self.studies[max(self.studies)])

    @staticmethod
    def _public(study: dict[str, Any]) -> dict[str, Any]:
        shown = {k: v for k, v in study.items() if k != "curves"}
        for name in ("poc_35kv", "bus_800v"):
            if "middlebrook_met" in shown.get(name, {}):
                shown[name] = {**shown[name], "middlebrook_meaning": meaning(name, shown[name])}
                shown[name] |= {k: why for k, why in no_margin(shown[name]).items() if not shown[name][k]}
        return shown

    def start(self, setting: dict[str, Any]) -> dict[str, Any]:
        """Starts a sweep, or gives the finished one of the same engine and setting."""
        with self.lock:
            if self.status["state"] == "sweeping":
                raise ValueError("A sweep is already running")
            for study in reversed(self.studies.values()):
                if study["setting"] == setting and study["engine"] == CATALOGUE["engine"]:
                    self.status = self._public(study)
                    return self.status
            self.status = {"state": "sweeping", "setting": setting, "runs_done": 0, "runs_total": len(RUNS)}
            started = dict(self.status)
        threading.Thread(target=self._sweep, args=(setting,), daemon=True).start()
        return started

    def _sweep(self, setting: dict[str, Any]) -> None:
        began = time.monotonic()
        try:
            with tempfile.TemporaryDirectory() as name, ThreadPoolExecutor(self.jobs) as pool:
                folder = Path(name)

                def one(kind: str) -> None:
                    self._run(kind, setting, folder)
                    with self.lock:
                        self.status = {**self.status, "runs_done": self.status["runs_done"] + 1}

                list(pool.map(one, RUNS))
                runs = {}
                for kind in RUNS:
                    with np.load(folder / f"{kind}.npz") as file:
                        runs[kind] = {k: file[k] for k in file.files}
            study = {"state": "done", "id": datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"), "engine": CATALOGUE["engine"],
                     "setting": setting, "seconds": round(time.monotonic() - began), **assess(runs, setting), "about": ABOUT}
            if "curves" in study:
                study["plots"] = [f"stability/{study['id']}/{name}" for name in PLOTS]
        except Exception as exc:  # noqa: BLE001 - a failed sweep is a result to report
            logger.exception("The stability sweep failed")
            with self.lock:
                self.status = {"state": "failed", "setting": setting, "error": str(exc)}
            return
        if self.folder:  # saved before it is reported as done
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                new = self.folder / f"{study['id']}.new"
                new.write_text(json.dumps(study), "utf-8")
                new.replace(self.folder / f"{study['id']}.json")
            except OSError as exc:
                logger.warning("The stability study could not be saved: %s", exc)
        with self.lock:
            self.studies[study["id"]] = study
            self.status = self._public(study)
            old = sorted(self.studies)[:-KEPT]
            for name in old:
                del self.studies[name]
        for name in old if self.folder else []:
            (self.folder / f"{name}.json").unlink(missing_ok=True)

    def plot(self, study: str, name: str) -> str:
        with self.lock:
            found = self.studies.get(study)
        if not found or "curves" not in found or name not in PLOTS:
            raise KeyError(f"{study}/{name}")
        return PLOTS[name](found["curves"], found["setting"])
