"""The neural fault detector (services/sst-bench/detector) at work on SST test cases: on a whole recorded run, and along
with a case while it is played. It sees measured signals only, never what was simulated or what the controller decided."""

from __future__ import annotations

import importlib.util
import json
import logging
from typing import Any

import numpy as np

from sst_tests import BENCH, Run

logger = logging.getLogger("uvicorn.error")
FOLDER = BENCH / "detector"
LOOK_BACK = 200  # records looked at again after a jump


def _load() -> tuple[Any, Any]:
    spec = importlib.util.spec_from_file_location("sst_detector_net", FOLDER / "net.py")
    net = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(net)
    if not net.WEIGHTS.exists():
        logger.warning("The fault detector has not been trained")
        return net, None
    return net, net.Detector()


net, detector = _load()
REPORT = json.loads((FOLDER / "report.json").read_text("utf-8")) if (FOLDER / "report.json").exists() else None


MODULES = 72


def _bypassed(run: Run, index: int) -> int:
    """From the SST's own count, because the network cannot see one module of 72 in the signals."""
    return MODULES - round(run.cols["act"][index])


def _cols(run: Run, start: int, end: int) -> dict[str, Any]:
    return {k: run.cols[k][start:end] for k in ("t", *net.SIGNALS)}


def _reliability(names: set[str]) -> dict[str, Any]:
    """On plants made after the detector was finished: in all, for the faults it named here, and where it is weak."""
    score = REPORT["fresh_plants"]
    faults = {net.NAMES[k]: f"noticed {v['noticed']}, named correctly {v['named_right']}, of {v['runs']}"
              for k, v in score["by_kind"].items() if "noticed" in v}
    weak = {net.NAMES[k] for k, v in score["by_kind"].items() if "noticed" in v and v["named_right"] < 0.7 * v["runs"]}
    return {
        "tested_on": f"{score['plants']} simulated plants it had never seen; no real plant",
        **{k: score[k] for k in ("faults", "noticed", "named_right", "runs", "runs_with_false_alarm")},
        "faults_named_here": {k: v for k, v in faults.items() if k in names},
        "weakest_faults": {k: v for k, v in faults.items() if k in weak},
        "not_trained_on": "starting, stopping, island operation",
    }


def of_run(run: Run) -> dict[str, Any]:
    """What the detector says about a recorded run: every change of its verdict, beside what was simulated."""
    if detector is None:
        raise ValueError("The fault detector has not been trained")
    t, verdict, p = detector.watch(_cols(run, 0, run.records))
    changes = [0, *(np.flatnonzero(np.diff(verdict)) + 1).tolist()]
    found = []
    for a, b in zip(changes, [*changes[1:], len(t)], strict=True):
        kind = int(verdict[a])
        found.append({"from_ms": round(1000 * float(t[a]), 1), "to_ms": round(1000 * float(t[b - 1]), 1),
                      "verdict": net.NAMES[net.CLASSES[kind]], "mean_probability_pct": round(100 * float(p[a:b, kind].mean()))})
    bypassed = np.array([_bypassed(run, n) for n in range(run.records)])
    modules = [{"ms": round(1000 * run.cols["t"][n], 1), "bypassed": int(bypassed[n])}
               for n in np.flatnonzero(np.diff(bypassed, prepend=0)).tolist()]
    simulated, before = [], set()
    for at, on in zip(run.cols["t"], run.on, strict=True):
        now = {text for _, text in on}
        simulated += [{"ms": round(1000 * at, 1), "starts": x} for x in sorted(now - before)]
        before = now
    return {
        "case": run.case, "verdicts": found[:30], "modules_bypassed_by_sst_count": modules[:10], "really_simulated": simulated[:10],
        "about": "Neural network on the last 20 ms of measured signals, trained on simulated runs of this SST model only. It knows "
        f"{len(net.CLASSES) - 1} kinds of fault; anything else gets the nearest name. Probabilities are its own, not a proof. It names "
        "one thing at a time, and after a fault the plant's reaction can change the name.",
        **({"reliability": _reliability({f["verdict"] for f in found})} if REPORT else {}),
    }


class Companion:
    """Follows the played case record by record."""

    def __init__(self) -> None:
        self._run: Run | None = None
        self._next, self._alarm, self._probability = 0, None, 0.0

    def at(self, run: Run, index: int) -> dict[str, Any] | None:
        if detector is None:
            return None
        if run is not self._run or index < self._next - 1 or index > self._next + LOOK_BACK:
            self._run, self._alarm = run, net.Alarm(detector.alarm_at, detector.hold)
            self._next, self._probability = max(net.WINDOW - 1, index - LOOK_BACK), 0.0
        if index >= self._next:
            # One record more than the window where there is one, for the rate of change in the first
            first = self._next - net.WINDOW
            x = net.channels(_cols(run, max(0, first), index + 1), detector.physics)[:, 1 if first >= 0 else 0 :]
            p = detector.probabilities(net.windows(x))
            for row in p:
                self._alarm.add(row)
            self._next, self._probability = index + 1, float(p[-1][self._alarm.now])
        if index < net.WINDOW - 1:
            return None
        kind = net.CLASSES[self._alarm.now]
        if kind == "normal" and (count := _bypassed(run, index)) > 0:
            return {"kind": "module", "name": f"{count} SST module{'s' if count > 1 else ''} bypassed (the SST's own count)", "probability": None}
        return {"kind": kind, "name": net.NAMES[kind], "probability": round(self._probability, 2)}
