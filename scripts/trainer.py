#!/usr/bin/env python3
"""Trains the fault detectors when the Studio or the agent asks for it.

    python3 scripts/trainer.py install [python]    once: systemd then starts this script whenever a training is ordered
    python3 scripts/trainer.py uninstall
    python3 scripts/trainer.py                     does the training that is ordered now, if there is one

The services run without PyTorch and without the graphics chip, so they only write an order into
services/sim-bridge/data/training, and this script carries it out on the machine itself. `python` is a Python with PyTorch
(default: this one). Nothing it makes goes into use by itself: that takes a click in the Studio.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import select
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
SIM = PROJECT / "services/sim-bridge"
FOLDER = SIM / "data/training"
SST, PLANT = PROJECT / "services/sst-bench/detector", SIM / "plant_detector"
SIM_PYTHON = SIM / ".venv/bin/python"
UNITS = Path.home() / ".config/systemd/user"
UNIT = "forgeworld-trainer"
# Runs to learn from and to compare on: script, then a list of (folder, first, how many)
RUNS = {
    "sst_cases": (SST / "make_data.py", "--plants", [("sst_cases", 0, 50), ("sst_cases", 1000, 60), ("sst_cases", 2000, 70), ("sst_cases_test", 4000, 30)]),
    "plant": (PLANT / "make_data.py", "--runs", [("plant", 100, 200), ("plant_test", 5000, 50)]),
}
PASSES = {"sst_cases": 60, "plant": 120}


class Stopped(Exception):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def put(file: Path, value: dict) -> None:
    new = file.with_name(file.name + ".new")
    new.write_text(json.dumps(value), "utf-8")
    new.replace(file)


class Job:
    def __init__(self, order: dict, folder: Path = FOLDER) -> None:
        self.folder, self.network = folder, order["network"]
        self.new_runs, self.python = order.get("runs") == "new", (folder / "python").read_text("utf-8").strip() if (folder / "python").exists() else sys.executable
        self.status = {"id": order["id"], "network": self.network, "runs": order.get("runs", "existing"), "started_at": now(), "pass": 0,
                       "passes": PASSES[self.network], "curve": []}
        self.last = ""

    def say(self, state: str, **more: object) -> None:
        self.status |= {"state": state, "updated_at": now(), **more}
        put(self.folder / "status.json", self.status)

    def run(self, python: str | Path, *args: object, heard=lambda line: None) -> str:
        """Run a script, pass on each line it prints, and give back the last one."""
        env = {**os.environ, "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "2", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONWARNINGS": "ignore"}
        log = self.folder / "log.txt"
        with log.open("a", encoding="utf-8") as errors:
            child = subprocess.Popen([str(python), *map(str, args)], stdout=subprocess.PIPE, stderr=errors, env=env, start_new_session=True,
                                     preexec_fn=lambda: os.nice(8))
            text, last, waiting = "", "", True
            while waiting:
                if select.select([child.stdout], [], [], 0.5)[0]:
                    part = os.read(child.stdout.fileno(), 65536).decode("utf-8", "replace")
                    waiting = bool(part)
                    *lines, text = (text + part).split("\n")
                    for line in lines:
                        last = line or last
                        heard(line)
                if (self.folder / "stop").exists():
                    os.killpg(child.pid, 15)
                    child.wait()
                    raise Stopped
            child.wait()
        if child.returncode:
            raise RuntimeError((log.read_text("utf-8").strip().splitlines() or ["the script ended with an error"])[-1][-300:])
        return text or last

    def make_runs(self) -> None:
        script, flag, parts = RUNS[self.network]
        total, done = sum(n for *_, n in parts), 0
        if self.new_runs:  # the old ones stay until the new ones are complete
            shutil.rmtree(self.folder / "runs_new", ignore_errors=True)
        base = self.folder / ("runs_new" if self.new_runs else "runs")
        for name, first, count in parts:
            def heard(line: str, before: int = done) -> None:
                if line.strip():
                    self.count = getattr(self, "count", before) + 1
                    self.say("simulating", runs_done=min(self.count, total), runs_total=total)

            self.say("simulating", runs_done=done, runs_total=total)
            self.count = done
            self.run(SIM_PYTHON, script, base / name, "--first", first, flag, count, "--jobs", 6, heard=heard)
            done += count
        if self.new_runs:
            for name in dict.fromkeys(name for name, *_ in parts):
                shutil.rmtree(self.folder / "runs" / name, ignore_errors=True)
                (self.folder / "runs").mkdir(exist_ok=True)
                (base / name).replace(self.folder / "runs" / name)

    def learn(self, out: Path) -> None:
        def heard(line: str) -> None:
            if m := re.search(r"pass (\d+) of (\d+): error on plants it does not learn from ([\d.]+)", line):
                self.status["curve"] = [*self.status["curve"], [int(m[1]), float(m[3])]]
                self.say("learning", **{"pass": int(m[1]), "passes": int(m[2])})
            elif m := re.match(r"learning (\w+)", line):
                self.status.setdefault("parts", []).append([self.status["pass"], m[1]])

        self.say("learning")
        data = self.folder / "runs" / self.network
        if self.network == "sst_cases":
            self.run(self.python, SST / "train.py", data, PASSES["sst_cases"], "--out", out, heard=heard)
        else:
            self.run(self.python, PLANT / "train.py", data, "--out", out, "--passes", PASSES["plant"] // 4, heard=heard)

    def compare(self, out: Path) -> dict:
        self.say("comparing")
        script, test = (SST if self.network == "sst_cases" else PLANT) / "train.py", self.folder / "runs" / f"{self.network}_test"
        used = self.folder / "in_use" / self.network / "weights.npz"
        used = used if used.exists() else script.with_name("weights.npz")

        def score(weights: Path) -> dict:
            if self.network == "sst_cases":
                return json.loads(self.run(self.python, script, "--score", test, weights))
            return json.loads(self.run(self.python, script, test, "--score", "--weights", weights))

        found = {"new": score(out / "weights.npz")}
        try:
            found["in_use"] = score(used) if used.exists() else None
        except RuntimeError:  # made for other inputs
            found["in_use"] = None
        return found

    def do(self) -> None:
        out = self.folder / "candidate" / self.network
        try:
            (self.folder / "log.txt").write_text("")
            self.make_runs()
            shutil.rmtree(out, ignore_errors=True)
            out.mkdir(parents=True)
            self.learn(out)
            found = self.compare(out)
            put(out / "comparison.json", {"id": self.status["id"], "trained_at": now(), **found})
            self.say("done")
        except Stopped:
            self.say("stopped")
        except Exception as exc:  # noqa: BLE001 - a failed training is a result to report
            self.say("failed", error=str(exc))


def work(folder: Path = FOLDER) -> None:
    order = folder / "order.json"
    while order.exists():
        wanted = json.loads(order.read_text("utf-8"))
        order.unlink()
        (folder / "stop").unlink(missing_ok=True)
        Job(wanted, folder).do()


def systemctl(*args: str) -> None:
    subprocess.run(["systemctl", "--user", *args], check=True)


def install(python: str) -> None:
    if subprocess.run([python, "-W", "ignore", "-c", "import torch, numpy"], check=False, capture_output=True).returncode:
        sys.exit(f"{python} has no PyTorch. Give a Python that has it: python3 scripts/trainer.py install <python>")
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / "python").write_text(python + "\n", "utf-8")
    UNITS.mkdir(parents=True, exist_ok=True)
    (UNITS / f"{UNIT}.service").write_text(
        f'[Unit]\nDescription=ForgeWorld detector training\n\n[Service]\nType=oneshot\nExecStart=/usr/bin/python3 "{Path(__file__).resolve()}"\nNice=8\n')
    (UNITS / f"{UNIT}.path").write_text(
        f"[Unit]\nDescription=Start a ForgeWorld detector training when one is ordered\n\n[Path]\nPathExists={FOLDER / 'order.json'}\n\n[Install]\nWantedBy=default.target\n")
    systemctl("daemon-reload")
    systemctl("enable", "--now", f"{UNIT}.path")
    print("On. Trainings start when they are ordered in the Studio or by the agent")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", choices=("install", "uninstall"))
    parser.add_argument("python", nargs="?", default=sys.executable)
    args = parser.parse_args()
    if args.command == "install":
        install(args.python)
    elif args.command == "uninstall":
        systemctl("disable", "--now", f"{UNIT}.path")
        for kind in ("path", "service"):
            (UNITS / f"{UNIT}.{kind}").unlink(missing_ok=True)
        systemctl("daemon-reload")
        print("Off")
    else:
        work()


if __name__ == "__main__":
    main()
