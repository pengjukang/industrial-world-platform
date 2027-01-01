"""The test cases of the 35 kV SST dashboard: computed by worker processes, and played in slow motion through the
AI data center twin.

The engine (services/sst-bench) needs 50 to 100 times longer than the time it simulates, so a case of 0.35 s takes about
half a minute. Playing starts at once and never runs ahead of what has been computed.
"""

from __future__ import annotations

import gzip
import json
import logging
import math
import os
import subprocess
import sys
import threading
from array import array
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import components
from blocks import RACKS_PER_ROW, ROWS, block_of, global_id

logger = logging.getLogger("uvicorn.error")

BENCH = Path(__file__).parents[1] / "sst-bench"
CATALOGUE = json.loads((BENCH / "cases.json").read_text("utf-8"))
CASES: dict[str, dict[str, Any]] = {c["id"]: c for c in CATALOGUE["cases"]}
MODEL = CATALOGUE["model"]
RECORD_SEC = 0.0005
MODULES_EVERY = 4
SPEEDS = (0.002, 0.005, 0.01, 0.02, 0.05)  # simulated seconds per second
HOLD_SEC = 3.0  # the end of a case stays visible this long before the next one
LIVE_AFTER_SEC = 15.0  # and this long before the live values return, when no other case follows
SHOWN_ON = 1  # the SST of the plant that plays the test cases
MODE_GRID = 1


class Run:
    """One case: its recorded columns, and the result once it is complete."""

    def __init__(self, case: str) -> None:
        self.case = case
        self.status = "queued"  # queued, computing, done, failed
        self.cols: dict[str, array] = {}
        self.on: list[list[list[str]]] = []
        self.grid: list[list[float]] = []
        self.modules: list[dict[str, list[float]]] = []
        self.transformers: dict[str, Any] | None = None  # what the controller's estimators read at the end
        self.check: list[list[Any]] | None = None
        self.finished_at: str | None = None

    @property
    def records(self) -> int:
        return len(self.on)

    def add(self, line: dict[str, Any]) -> None:
        if "check" in line:
            self.check, self.transformers = line["check"], line.get("transformers")
            return
        for key, value in line["row"].items():
            self.cols.setdefault(key, array("d")).append(value)
        self.grid.append(line["grid"])
        if "modules" in line:
            self.modules.append(line["modules"])
        self.on.append(line["on"])  # last, because it is what counts the records

    def summary(self) -> dict[str, Any]:
        passed = None if self.check is None else all(ok for ok, _ in self.check)
        return {"status": self.status, "passed": passed, "check": self.check, "finished_at": self.finished_at}

    def to_json(self) -> dict[str, Any]:
        return {"engine": CATALOGUE["engine"], "case": self.case, "finished_at": self.finished_at, "check": self.check,
                "cols": {k: list(v) for k, v in self.cols.items()}, "on": self.on, "grid": self.grid,
                "modules": self.modules, "transformers": self.transformers}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Run:
        run = cls(data["case"])
        run.status, run.check, run.finished_at = "done", data["check"], data["finished_at"]
        run.cols = {k: array("d", v) for k, v in data["cols"].items()}
        run.on, run.grid, run.modules = data["on"], data["grid"], data["modules"]
        run.transformers = data.get("transformers")
        return run


class SstTests:
    def __init__(self, folder: Path | None = None, jobs: int | None = None) -> None:
        self.folder = folder
        self.jobs = jobs or int(os.environ.get("FORGEWORLD_SST_JOBS", 4))
        self.lock = threading.RLock()
        self.results: dict[str, dict[str, Any]] = {}
        self.revision = 0  # changes whenever a result or a state does
        self._active: dict[str, Run] = {}  # queued, being computed, or played
        self._queue: list[str] = []
        self._workers: dict[str, subprocess.Popen[str]] = {}
        self._batch: list[str] = []
        self.playlist: list[str] = []
        self.position, self.speed, self._held = 0.0, 0.02, 0.0
        self._peak_from = 0
        self.companion: Any = None  # the fault detector, which watches the played case; the service sets it
        self._load_results()

    # ── Results ─────────────────────────────────────────────────────────────

    def _path(self, case: str) -> Path | None:
        return self.folder and self.folder / f"{case}.json.gz"

    def _load_results(self) -> None:
        file = self.folder and self.folder / "results.json"
        if not file or not file.exists():
            return
        try:
            saved = json.loads(file.read_text("utf-8"))
            if saved["engine"] == CATALOGUE["engine"]:
                self.results = {k: v for k, v in saved["results"].items() if k in CASES and self._path(k).exists()}
        except (ValueError, KeyError, OSError) as exc:
            logger.warning("The saved SST test results could not be read: %s", exc)

    def _save(self, run: Run) -> None:
        if not self.folder:
            return
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            text = json.dumps({"engine": CATALOGUE["engine"], "results": self.results})
            for file, data in (
                (self._path(run.case), gzip.compress(json.dumps(run.to_json()).encode(), 5)),
                (self.folder / "results.json", text.encode()),
            ):
                new = file.with_name(file.name + ".new")
                new.write_bytes(data)
                new.replace(file)
        except OSError as exc:
            logger.error("The SST test %s could not be saved: %s", run.case, exc)

    def run_of(self, case: str) -> Run | None:
        """The recorded run of a case, as far as it exists."""
        with self.lock:
            if run := self._active.get(case):
                return run
            path = self._path(case)
            if case not in self.results or not path or not path.exists():
                return None
        try:
            return Run.from_json(json.loads(gzip.decompress(path.read_bytes())))
        except (OSError, ValueError, KeyError, EOFError) as exc:
            logger.warning("The recorded SST test %s could not be read: %s", case, exc)
            return None

    def overview(self) -> dict[str, Any]:
        with self.lock:
            cases = []
            for case, info in CASES.items():
                shown = self.results.get(case) or {"status": "not run", "passed": None, "check": None, "finished_at": None}
                run = self._active.get(case)
                if run and run.status != "done":
                    shown = {**shown, "status": run.status}
                cases.append({**info, **shown})
            return {"model": MODEL, "engine": CATALOGUE["engine"], "speeds": SPEEDS, "cases": cases}

    def columns(self, case: str, keys: Iterable[str], since: int = 0) -> dict[str, Any] | None:
        run = self.run_of(case)
        if run is None:
            return None
        with self.lock:
            end = run.records
            cols = {k: [None if math.isnan(x) else x for x in run.cols[k][since:end]] for k in {"t", *keys} if k in run.cols}
            return {"case": case, "from": since, "end": end, "cols": cols, **run.summary()}

    # ── Computing ───────────────────────────────────────────────────────────

    def start(self, cases: list[str]) -> None:
        """Compute these cases again, and play them one after the other."""
        unknown = [c for c in cases if c not in CASES]
        if unknown or not cases:
            raise ValueError(f"Unknown SST test '{unknown[0]}'" if unknown else "No SST test was named")
        with self.lock:
            self.stop()
            self._active = {c: Run(c) for c in cases}
            self._queue, self._batch = list(cases), list(cases)
            self._play(list(cases))
            self._pump()

    def _pump(self) -> None:
        while self._queue and len(self._workers) < self.jobs:
            run = self._active[self._queue.pop(0)]
            run.status = "computing"
            env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
            worker = subprocess.Popen(
                [sys.executable, "-B", str(BENCH / "worker.py"), run.case],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                preexec_fn=lambda: os.nice(10),  # live values come first
            )
            self._workers[run.case] = worker
            threading.Thread(target=self._read, args=(run, worker), daemon=True).start()
        self.revision += 1

    def _read(self, run: Run, worker: subprocess.Popen[str]) -> None:
        errors: list[str] = []
        drain = threading.Thread(target=lambda: errors.extend(worker.stderr), daemon=True)
        drain.start()
        try:
            for text in worker.stdout:
                line = json.loads(text)
                with self.lock:
                    run.add(line)
        except (ValueError, KeyError) as exc:
            errors.append(repr(exc))
            worker.kill()
        code = worker.wait()
        drain.join(1)
        worker.stdout.close()
        worker.stderr.close()
        with self.lock:
            if self._workers.get(run.case) is not worker:
                return  # stopped meanwhile
            del self._workers[run.case]
            if code == 0 and run.check is not None:
                run.status, run.finished_at = "done", datetime.now(timezone.utc).isoformat(timespec="seconds")
                self.results[run.case] = run.summary()
                self._save(run)
            else:
                run.status = "failed"
                logger.error("The SST test %s failed: %s", run.case, "".join(errors[-3:]).strip() or f"exit code {code}")
            self._forget()
            self._pump()

    def _forget(self) -> None:
        """Recorded runs are read from disk again when needed."""
        if not self.folder:
            return
        keep = self.current
        for case in [c for c, r in self._active.items() if r.status == "done" and c != keep]:
            del self._active[case]

    # ── Playing ─────────────────────────────────────────────────────────────

    @property
    def current(self) -> str | None:
        return self.playlist[0] if self.playlist else None

    def _play(self, cases: list[str]) -> None:
        self.playlist, self.position, self._held, self._peak_from = cases, 0.0, 0.0, 0
        self.revision += 1

    def play(self, case: str) -> None:
        """Play a recorded case again, or one that is being computed."""
        if case not in CASES:
            raise ValueError(f"Unknown SST test '{case}'")
        run = self.run_of(case)
        if run is None or run.status == "failed":
            raise ValueError(f"'{CASES[case]['title']}' has not been run yet")
        with self.lock:
            self._active[case] = run
            self._play([case])
            self._forget()

    def set_speed(self, speed: float) -> None:
        if speed not in SPEEDS:
            raise ValueError(f"speed must be one of {', '.join(map(str, SPEEDS))}")
        self.speed = speed

    def seek(self, t: float) -> None:
        with self.lock:
            run = self._active.get(self.current or "")
            if not run or not math.isfinite(t):
                raise ValueError("No SST test is being played")
            self.position, self._held = min(max(0.0, t), run.records * RECORD_SEC), 0.0
            self._peak_from = self._index(run)

    def leave(self) -> None:
        """Back to the live values. What is being computed goes on."""
        with self.lock:
            self._play([])
            self._forget()

    def stop(self) -> None:
        with self.lock:
            workers, self._workers = self._workers, {}
            for worker in workers.values():
                worker.kill()
            self._queue, self._batch = [], []
            self._active = {c: r for c, r in self._active.items() if r.status == "done" and c == self.current}
            if self.current not in self._active:
                self._play([])
            self.revision += 1

    def _index(self, run: Run) -> int:
        return min(run.records - 1, max(0, int(self.position / RECORD_SEC + 1e-6) - 1))

    def step(self, dt: float) -> None:
        with self.lock:
            run = self._active.get(self.current or "")
            if run is None:
                return
            computed = run.records * RECORD_SEC
            self.position = min(computed, self.position + dt * self.speed)
            ended = run.status == "done" and self.position >= computed - 1e-9
            if not (ended or run.status == "failed"):
                return
            self._held += dt
            if len(self.playlist) == 1:
                if self._held >= LIVE_AFTER_SEC:
                    self._play([])
                    self._forget()
            else:
                if self._held >= HOLD_SEC or run.status == "failed":
                    self._play(self.playlist[1:])
                    if self.current not in self._active and (following := self.run_of(self.current)):
                        self._active[self.current] = following
                    self._forget()

    def progress(self) -> dict[str, Any]:
        with self.lock:
            # A case that failed to compute has no result from this batch.
            ran = [c for c in self._batch if c not in self._workers and c not in self._queue]
            broken = [c for c in ran if (r := self._active.get(c)) and r.status == "failed"]
            passed = sum(bool(self.results.get(c, {}).get("passed")) for c in ran if c not in broken)
            return {"revision": self.revision, "total": len(self._batch), "done": len(ran), "passed": passed,
                    "computing": list(self._workers)}

    def moment(self) -> dict[str, Any] | None:
        """What the played case shows now, or None when the live values are shown."""
        with self.lock:
            case = self.current
            if case is None:
                return None
            run = self._active.get(case)
            computed = run.records if run else 0
            shown: dict[str, Any] = {
                "case": case, "title": CASES[case]["title"], "note": CASES[case]["note"], "t_end": CASES[case]["t_end"],
                "computed_to": round(computed * RECORD_SEC, 4), "speed": self.speed, "following": len(self.playlist) - 1,
                "model": {"mw": MODEL["mw"], "f": MODEL["f"]}, "check": run.check if run else None,
            }
            if self._held and len(self.playlist) == 1:
                shown["live_in"] = math.ceil(max(0.0, LIVE_AFTER_SEC - self._held))
            if not computed:
                return {**shown, "state": "failed" if run and run.status == "failed" else "waiting", "t": 0.0, "on": []}
            i = self._index(run)
            values = {k: v[i] for k, v in run.cols.items()}
            first = min(self._peak_from, i)
            # Shorter than a frame, and still worth seeing
            values["i_flt"] = max(run.cols["i_flt"][first : i + 1])
            values["v_min"], values["v_max"] = min(run.cols["vbus"][first : i + 1]), max(run.cols["vbus"][first : i + 1])
            self._peak_from = i
            ended = i == computed - 1
            state = "playing"
            if ended:
                state = {"done": "finished", "failed": "failed"}.get(run.status, "computing")
            modules = run.modules[min(i // MODULES_EVERY, len(run.modules) - 1)]
            if self.companion:
                shown["detector"] = self.companion.at(run, i)
            return {**shown, "state": state, "t": values["t"], "on": [[global_id(name, SHOWN_ON), text] for name, text in run.on[i]], "values": values, "grid": run.grid[i],
                    "link": modules["link"], "bypass": modules["bypass"]}


def apply(frame: dict[str, Any], now: dict[str, Any]) -> dict[str, Any]:
    """The data center's frame with the values of the played test case in place of the live ones."""
    frame = {**frame, "faults": [], "equipment": {k: dict(v) for k, v in frame["equipment"].items()}}
    frame["sst_test"] = {k: v for k, v in now.items() if k not in ("values", "grid")}
    if "values" not in now:
        return frame
    q, (v_grid, f_grid), equipment = now["values"], now["grid"], frame["equipment"]
    alarms: list[dict[str, str]] = []

    def at(name: str) -> str:
        return global_id(name, SHOWN_ON)

    def put(equipment_id: str, **values: float | bool) -> None:
        equipment[at(equipment_id)].update(status="nominal", **{
            k: round(v, 1) if isinstance(v, float) else v for k, v in values.items()})

    def raise_alarm(equipment_id: str, severity: str, message: str) -> None:
        equipment_id = at(equipment_id)
        alarms.append({"equipmentId": equipment_id, "severity": severity, "message": message})
        if equipment[equipment_id]["status"] != "alarm":
            equipment[equipment_id]["status"] = severity

    bus = q["vbus"]
    grid_closed, dc_closed = bool(q["brk"]), bool(q["dcbrk"])
    grid_v = v_grid * MODEL["kv"] * 1000.0
    behind = q["vp"] * MODEL["kv"] * 1000.0
    amps = q["ipk"] * MODEL["i_a_rms"]
    line_amps, line_kw = (amps, q["P"] * 1000.0) if grid_closed else (0.0, 0.0)
    for name in ("grid_line", "arresters", "disconnector", "grid_metering", "hv_incoming", "hv_metering", "hv_relays"):
        put(name, voltage_v=grid_v)
        if "current_a" in equipment[name]:
            equipment[name]["current_a"] = round(line_amps, 1)
        if "power_kw" in equipment[name]:
            equipment[name]["power_kw"] = round(line_kw, 1)
    equipment["hv_incoming"]["closed"] = True
    put("hv_sst", closed=grid_closed, voltage_v=behind, current_a=line_amps, power_kw=line_kw)
    put("sst", voltage_v=(q["la"] + q["lb"] + q["lc"]) / 3, power_kw=q["Pdc"] * 1000.0, temp_c=q["tj"], current_a=amps)
    put("dc_main", closed=dc_closed, voltage_v=bus, current_a=q["ibus"] * 1000.0, power_kw=q["Pdc"] * 1000.0)

    closed = [bool(q[f"cf{row + 1}"]) for row in range(ROWS)]
    weights = [q[f"kf{row + 1}"] * closed[row] for row in range(ROWS)]
    rack_mw, rows_mw = 0.0, []
    for row in range(ROWS):
        mw = q["Pload"] * weights[row] / sum(weights) if sum(weights) > 0 else 0.0
        rows_mw.append(mw)
        on = closed[row] and bus > 500.0
        put(f"dc_feeder_{row + 1}", closed=closed[row], voltage_v=bus, power_kw=mw * 1000.0,
            current_a=mw * 1e6 / bus if on else 0.0)
        for n in range(RACKS_PER_ROW):
            put(f"rack_{row + 1}_{n + 1:02d}", power_kw=mw * 1000.0 / RACKS_PER_ROW, voltage_v=bus if on else 0.0)
        rack_mw += mw
    battery_kw = q["Pbat"] * 1000.0
    battery_closed = bool(q["cb"])
    put("dc_battery", closed=battery_closed, voltage_v=bus, power_kw=battery_kw,
        current_a=battery_kw * 1000.0 / bus if bus > 500.0 else 0.0)
    put("ess_dcdc", voltage_v=bus if battery_closed else 0.0, power_kw=battery_kw)
    for n in (1, 2):
        put(f"ess_{n}", soc_pct=q["soc"], power_kw=battery_kw / 2)
    for row in range(ROWS):
        for side in "ab":
            put(f"cdu_{row + 1}_{side}")
    for values in equipment.values():
        for detail in components.DETAILS & values.keys():  # not part of the SST's model
            del values[detail]
    # The other SSTs are not part of the test and stand still meanwhile.
    for equipment_id, values in equipment.items():
        if block_of(equipment_id) not in (None, SHOWN_ON):
            values.update({k: 0.0 for k in ("voltage_v", "current_a", "power_kw", "flow_lpm") if k in values}, status="offline")

    for equipment_id, text in now["on"]:
        raise_alarm(equipment_id, "alarm", text)
    bypassed = [i for i, off in enumerate(now["bypass"]) if off]
    for i in bypassed:
        raise_alarm("sst", "warning", f"Module {i % 24 + 1} of phase {'ABC'[i // 24]} is bypassed")
    for key, equipment_id, text in (
        ("t_ov", "sst", "PRT-01: link over-voltage"), ("t_np", "sst", "PRT-02: unequal half-links"),
        ("al_iso", "dc_main", "PRT-05: low insulation to earth"), ("t81r", "hv_relays", "81R: frequency changes too fast"),
        ("t47", "hv_relays", "47: negative-sequence voltage"), ("island", "hv_relays", "Island detected"),
        ("lcut", "dc_main", "The load supplies have switched off"),
    ):
        if q[key]:
            raise_alarm(equipment_id, "alarm" if key != "al_iso" else "warning", text)
    for is_closed, equipment_id, text in (
        (grid_closed, "hv_sst", "35 kV breaker is open"), (dc_closed, "dc_main", "800 V breaker of the SST is open"),
        (battery_closed, "dc_battery", "Battery breaker is open"),
        *((closed[r], f"dc_feeder_{r + 1}", f"800 V breaker of row {r + 1} is open") for r in range(ROWS)),
    ):
        if not is_closed:
            raise_alarm(equipment_id, "warning", text)
    if q["served"] < 99.9:
        raise_alarm("dc_main", "warning", f"Load is reduced to {q['served']:.0f} %")

    mode = int(q["mode"])
    frame["sst_test"] |= {
        "mode": MODEL["modes"].get(str(mode), str(mode)),
        "mode_ok": mode == MODE_GRID,
        "fault_ka": round(q["i_flt"], 2),
    }
    supply = "grid" if grid_closed and dc_closed else "battery" if bus > 500.0 else "off"
    power = {"grid_mw": round(line_kw / 1000.0, 2), "sst_mw": round(q["Pdc"], 2), "battery_mw": round(q["Pbat"], 2),
             "load_mw": round(q["Pload"], 2), "racks_mw": round(rack_mw, 2), "loss_kw": round(q["loss"])}
    frame["summary"] = {**frame["summary"], "total_power_mw": power["grid_mw"]}
    now_shown = {
        **power, "state": supply, "restart_sec": None, "grid_kv": round(grid_v / 1000.0, 2), "grid_hz": round(f_grid, 2),
        "bus_v": round(bus, 1), "bus_min_v": round(q["v_min"], 1), "bus_max_v": round(q["v_max"], 1),
        "link_v": round((q["la"] + q["lb"] + q["lc"]) / 3), "junction_c": round(q["tj"], 1), "soc_pct": round(q["soc"], 1),
        "battery_min": None, "served_pct": round(q["served"]), "modules": int(q["act"]),
    }
    coolant = max(e["temp_c"] for k, e in equipment.items() if k.startswith("cdu_") and block_of(k) == SHOWN_ON)
    frame["datacenter"] = {**now_shown, "coolant_c": coolant, "ssts": [{"sst": SHOWN_ON, "coolant_c": coolant, **now_shown}]}
    one = SHOWN_ON
    frame["tags"] = {
        **{k: 0.0 for k in frame["tags"]},
        "dc.grid.power": power["grid_mw"], "dc.sst.power": power["sst_mw"], "dc.battery.power": power["battery_mw"],
        f"dc.sst{one}.power": power["sst_mw"], f"dc.sst{one}.junction": round(q["tj"], 1), f"dc.bus{one}.voltage": round(bus, 1),
        f"dc.battery{one}.power": power["battery_mw"], f"dc.battery{one}.soc": round(q["soc"], 1),
        **{f"dc.row{r + 1}.power": round(rows_mw[r], 2) for r in range(ROWS)},
        **{k: v for k, v in frame["tags"].items() if k.startswith("dc.cdu_") and block_of(k.split(".")[1]) == one},
    }
    frame["alarms"] = alarms
    return frame
