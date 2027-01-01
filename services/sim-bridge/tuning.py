"""Search for better controller gains of the SST or of the battery's DC/DC converter, on the full SST model (services/sst-bench/tune.py).

Every candidate runs on a strong and on a weak grid and is judged by the worse of the two, compared with the design. The
best one is then checked on two plants whose reactor and capacitor differ from the design. The result is a proposal:
nothing in the twin or in the SST project is changed.
"""

from __future__ import annotations

import json
import logging
import math
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from sst_tests import BENCH, CATALOGUE

logger = logging.getLogger("uvicorn.error")
GAINS = {"energy_p": (0.4, 2.5), "energy_i": (0.25, 3.0), "feedforward": (0.4, 3.0), "bus_trim": (0.3, 2.5), "current_p": (0.75, 1.25)}
# Design value and how it is written. Droop: 20 to 50 V at rated current is what the model's own design check allows. Response
# time: the inner current loop is not in the model and is laid out for 2 kHz, so the droop must not be faster than five times that.
DCDC_GAINS = {"droop": (0.5, 1.23), "response_time": (0.4, 3.0), "restoration": (0.3, 3.0)}
DCDC_DESIGN = {"droop": (40.6, "V at rated current"), "response_time": (1.0, "ms"), "restoration": (25.0, "1/s, integral gain in the SST controller that takes the load back from the battery")}
PLANTS = {"strong_low_lc": "a strong grid with reactor and capacitor 15 % low", "weak_high_lc": "a weak grid with reactor and capacitor 15 % high"}
SEARCH_ON, CHECK_ON = ("strong", "weak"), ("strong_low_lc", "weak_high_lc")
ROUNDS = ((9, 1.0), (8, 0.45), (6, 0.2))  # candidates, and how far around the best so far
# What the score adds up, with the share each has; 1.0 is the design
WEIGHTS = {"dip_v": 0.35, "overshoot_v": 0.2, "sag_dip_v": 0.1, "ripple_v": 0.15, "link_over_v": 0.1, "grid_current_pu": 0.1}
# Small values must not decide: below the floor a change does not matter.
FLOOR = {"dip_v": 10, "overshoot_v": 10, "sag_dip_v": 15, "ripple_v": 2, "link_over_v": 40, "grid_current_pu": 0.5}
DCDC_WEIGHTS = {"dip_v": 0.2, "overshoot_v": 0.2, "grid_loss_dip_v": 0.25, "grid_loss_error_v": 0.15, "ripple_v": 0.05, "battery_overshoot_mw": 0.15}
DCDC_FLOOR = {"dip_v": 10, "overshoot_v": 10, "grid_loss_dip_v": 5, "grid_loss_error_v": 2, "ripple_v": 1, "battery_overshoot_mw": 0.05}
LINK_V = 1490.0
WORSE_ALLOWED = 1.1  # no single value may get more than 10 % worse than the design


@dataclass(frozen=True)
class Converter:
    name: str
    gains: dict[str, tuple[float, float]]
    weights: dict[str, float]
    floor: dict[str, float]


CONVERTERS = {"sst": Converter("SST controller", GAINS, WEIGHTS, FLOOR), "dcdc": Converter("DC/DC converter of the battery", DCDC_GAINS, DCDC_WEIGHTS, DCDC_FLOOR)}


def _run(gains: dict[str, float], plant: str, converter: str = "sst") -> dict[str, float]:
    env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    done = subprocess.run([sys.executable, "-B", str(BENCH / "tune.py"), json.dumps(gains), plant, converter], capture_output=True, text=True,
                          timeout=900, env=env, check=False, preexec_fn=lambda: os.nice(12))
    if done.returncode:
        raise RuntimeError(done.stderr.strip()[-300:])
    found = json.loads(done.stdout)
    return {**found, "link_over_v": round(found["link_max_v"] - LINK_V, 1)} if converter == "sst" else found


def cost(found: dict[str, float], design: dict[str, float], converter: str = "sst") -> float:
    weights, floor = CONVERTERS[converter].weights, CONVERTERS[converter].floor
    if found["tripped"]:
        return 99.0
    parts = {k: max(found[k], floor[k]) / max(design[k], floor[k]) for k in weights}
    return sum(weights[k] * parts[k] for k in weights) + 5 * sum(max(0.0, q - WORSE_ALLOWED) for q in parts.values())


class Tuning:
    def __init__(self, file: Path | None = None, jobs: int | None = None, run: Any = _run, converter: str = "sst") -> None:
        self.converter, self.gains = converter, CONVERTERS[converter].gains
        self.file, self.jobs, self._run = file, jobs or int(os.environ.get("FORGEWORLD_SST_JOBS", 4)), run
        self.lock = threading.Lock()
        self.status: dict[str, Any] = {"state": "not run"}
        self._began = 0.0
        if file and file.exists():
            try:
                saved = json.loads(file.read_text("utf-8"))
                if saved.get("engine") == CATALOGUE["engine"]:  # the controllers of another engine may differ
                    self.status = saved
            except (OSError, ValueError) as exc:
                logger.warning("The saved tuning result could not be read: %s", exc)

    @property
    def total(self) -> int:
        return 2 * (1 + sum(n for n, _ in ROUNDS)) + 2 * len(CHECK_ON)

    def progress(self) -> dict[str, Any]:
        """The status, and while it searches also how long it has taken and may still take."""
        with self.lock:
            status, minutes = dict(self.status), (time.monotonic() - self._began) / 60
        if status["state"] == "searching":
            done, total = status["runs_done"], status["runs_total"]
            status |= {"minutes_so_far": round(minutes), "minutes_left_about": max(1, math.ceil(minutes / done * (total - done))) if done >= 4 else None}
        return status

    def start(self, gains: list[str]) -> None:
        unknown = [g for g in gains if g not in self.gains]
        if unknown:
            raise ValueError(f"Unknown gain '{unknown[0]}'. Gains: {', '.join(self.gains)}")
        with self.lock:
            if self.status["state"] == "searching":
                raise ValueError("A search is already running")
            self._began = time.monotonic()
            self.status = {"state": "searching", "runs_done": 0, "runs_total": self.total}
        threading.Thread(target=self._search, args=(gains or list(self.gains),), daemon=True).start()

    def _verdict(self, best_cost: float, check: dict[str, float], before: dict[str, Any], after: dict[str, Any]) -> str:
        percent = 100 * (1 - best_cost)
        if best_cost >= 0.97:
            return f"Keep the design: the best of {sum(n for n, _ in ROUNDS)} combinations is only {percent:.1f} % better, too little to matter"
        plant = max(check, key=lambda p: check[p])
        if check[plant] < 1.0:
            return f"Worth trying: {percent:.0f} % better than the design"
        floor = CONVERTERS[self.converter].floor
        worse = max(floor, key=lambda k: max(after[plant][k], floor[k]) / max(before[plant][k], floor[k]))
        return (f"Keep the design: the best combination is {percent:.0f} % better on the nominal plant but worse on {PLANTS[plant]}, where "
                f"{worse} goes from {before[plant][worse]:g} to {after[plant][worse]:g}")

    def _settings(self, best: dict[str, float]) -> dict[str, Any]:
        """What the multiples mean, and which of them stopped at the end of the range that was searched."""
        edge = [n for n, x in best.items() if x != 1.0 and min(abs(np.log(x / limit)) for limit in self.gains[n]) < 0.1]
        found: dict[str, Any] = {"at_the_edge_of_the_range": edge} if edge else {}
        if self.converter == "dcdc":
            found["settings"] = {n: f"{v:g} now, {v * best.get(n, 1.0):.3g} found, {unit}" for n, (v, unit) in DCDC_DESIGN.items()}
            found["limits_of_the_model"] = (
                "The inner current loop and the switching of the DC/DC converter are not in this model, so their gains cannot be tuned here. The "
                "model may judge a fast response too kindly: confirm it on the switching model. The droop also shares the load between battery and SST.")
        return found

    def _evaluate(self, pool: ThreadPoolExecutor, settings: list[dict[str, float]], plants: tuple[str, ...]) -> list[dict[str, Any]]:
        def one(job: tuple[dict[str, float], str]) -> dict[str, float]:
            found = self._run(*job, self.converter)
            with self.lock:
                self.status = {**self.status, "runs_done": self.status["runs_done"] + 1}
            return found

        found = list(pool.map(one, [(s, p) for s in settings for p in plants]))
        return [dict(zip(plants, found[i * len(plants) :], strict=False)) for i in range(len(settings))]

    def _search(self, names: list[str]) -> None:
        try:
            rng = np.random.default_rng(1)
            with ThreadPoolExecutor(self.jobs) as pool:
                design = self._evaluate(pool, [{}], SEARCH_ON)[0]
                best, best_cost, best_found = dict.fromkeys(names, 1.0), 1.0, design
                for count, reach in ROUNDS:
                    low, high = (np.log([self.gains[n][i] for n in names]) for i in (0, 1))
                    # Spread evenly along every gain, in random combinations
                    even = (np.array([rng.permutation(count) for _ in names]).T + rng.random((count, len(names)))) / count
                    middle = (low + high) / 2 if reach == 1.0 else np.log([best[n] for n in names])
                    picks = np.clip(middle + reach * (even - 0.5) * (high - low), low, high)
                    settings = [dict(zip(names, np.exp(x).round(3).tolist(), strict=True)) for x in picks]
                    for setting, found in zip(settings, self._evaluate(pool, settings, SEARCH_ON), strict=True):
                        worst = max(cost(found[p], design[p], self.converter) for p in SEARCH_ON)
                        if worst < best_cost:
                            best, best_cost, best_found = setting, worst, found
                before, after = self._evaluate(pool, [{}, best], CHECK_ON)
            check = {p: round(cost(after[p], before[p], self.converter), 3) for p in CHECK_ON}
            better = best_cost < 0.97 and all(c < 1.0 for c in check.values())
            result = {
                "state": "done", "engine": CATALOGUE["engine"], "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "better_than_design": better,
                "verdict": self._verdict(best_cost, check, before, after),
                "gains_as_multiples_of_design": best, "score": round(best_cost, 3), "score_other_plants": check,
                "design": {**design, **before}, "proposed": {**best_found, **after}, "runs_done": self.total, "runs_total": self.total,
                **self._settings(best),
                "about": "Score 1.0 is the design, lower is better. A proposal only: try it on all SST test cases before using it.",
            }
        except Exception as exc:  # noqa: BLE001 - a failed search is a result to report
            logger.exception("The tuning search failed")
            result = {"state": "failed", "error": str(exc)}
        if self.file:
            try:
                self.file.parent.mkdir(parents=True, exist_ok=True)
                new = self.file.with_name(self.file.name + ".new")
                new.write_text(json.dumps(result), "utf-8")
                new.replace(self.file)
            except OSError as exc:
                logger.warning("The tuning result could not be saved: %s", exc)
        with self.lock:
            self.status = result
