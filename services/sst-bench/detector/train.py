"""Trains the fault detector on the runs of make_data.py and writes weights.npz and report.json.

    python detector/train.py <folder> [rounds of 200 batches]      needs PyTorch, unlike everything else here
    python detector/train.py --fresh <folder>                      scores the finished detector on plants made afterwards
    python detector/train.py <folder> [rounds] --out <folder>      as the training worker does it: writes there, no comparison without physics
    python detector/train.py --score <folder> [weights.npz]        prints the score of a detector as JSON and changes nothing

Plants are split into training (70 %), validation (15 %, for the alarm threshold and when to stop) and test (15 %). All
numbers of the report are of the test plants. Their results did guide decisions about the design (which faults are classes,
how an alarm clears), so the numbers that count are those under fresh_plants.
"""

import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
from net import CLASSES, NAMES, SAMPLE_SEC, WEIGHTS, WINDOW, Detector, channels, dead, shown, windows
from torch import nn

AFTER_SEC = 0.0005  # a fault is expected to be seen from this long after its start
OVER_SEC = 0.03  # a grid fault has left the window, and the plant has settled, this long after its end
HOLD = 3
NOISE = 0.01  # of the sensors, in parts of a signal's usual size
RECORDS = 220  # every run has at least these
MOST_FALSE_PER_HOUR_TRIES = (0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.98, 0.99, 0.995, 0.999)
device = "cuda" if torch.cuda.is_available() else "cpu"


class Net(nn.Module):
    def __init__(self, signals: int) -> None:
        super().__init__()
        self.c1, self.c2, self.c3 = nn.Conv1d(signals, 48, 5), nn.Conv1d(48, 64, 5, 2), nn.Conv1d(64, 64, 3, 2)
        self.d1, self.d2, self.drop = nn.Linear(192, 96), nn.Linear(96, len(CLASSES)), nn.Dropout(0.2)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        for conv in (self.c1, self.c2, self.c3):
            x = torch.relu(conv(x))
        x = torch.cat([x.amax(2), x.mean(2), x[:, :, -1]], 1)
        return self.d2(self.drop(torch.relu(self.d1(x))))


def load(files: list[Path], physics: bool, noise: float = 0.0, seed: int = 0) -> list[dict]:
    runs, rng = [], np.random.default_rng(seed)
    for file in files:
        with np.load(file) as d:
            keys = [str(k) for k in d["keys"]]

            def add(x: np.ndarray, kind: str, start: float, end: float, size: float) -> None:
                cols = {k: x[:, n] for n, k in enumerate(keys)}  # noqa: B023 - used at once
                name = "bus_short" if kind == "bus_fault" else kind  # one name for both places
                label = CLASSES.index(name) if name in CLASSES else 0  # starting and load steps are normal
                runs.append({"x": channels(cols, physics, noise, rng), "dead": dead(cols)[WINDOW - 1 :], "t": cols["t"], "kind": kind, "label": label, "start": start, "end": end,
                             "size": size})

            for i, kind in enumerate(d["label"]):
                if kind == "module":
                    continue  # in the first runs; net.py says why it is no class
                add(d["x"][i, :RECORDS], str(kind), float(d["start"][i]), float(d["end"][i]), float(d["size"][i]))
            # The first 0.1 s, in which the load comes up. Repeated to the length of the others.
            first = d["settling"][:200]
            add(np.concatenate([first, first[-1:].repeat(RECORDS - len(first), 0)]), "starting", 9.0, 9.0, 0.0)
            # Steady running after it, where it was recorded
            for a in range(200, len(d["settling"]) - RECORDS + 1, RECORDS - WINDOW):
                add(d["settling"][a : a + RECORDS], "normal", 9.0, 9.0, 0.0)
    return runs


def targets(run: dict) -> np.ndarray:
    """The right name at the end of each window, or -1 where none is: while a grid fault leaves the window again, and after
    a short circuit, when breakers and controls are still at work."""
    t = run["t"][WINDOW - 1 :]
    y = np.where(t >= run["start"] + AFTER_SEC, run["label"], 0)
    # A branch breaker has cut the short circuit within the first sample. Once that has left the window, what is left is a
    # feeder without load or a lost battery; the alarm keeps the name (net.Alarm).
    if run["kind"] in ("feeder_short", "battery_short"):
        y[t >= run["start"] + WINDOW * SAMPLE_SEC] = CLASSES.index("battery_off") if run["kind"] == "battery_short" else 0
        return y
    y[t >= run["end"]] = -1
    if run["kind"] in ("sag", "unbalance", "harmonics", "frequency"):
        y[t >= run["end"] + OVER_SEC] = 0
    if run["kind"] == "starting":
        y[200 - WINDOW + 1 :] = -1
    return y


def train(runs: list[dict], check: list[dict], physics: bool, epochs: int, seed: int = 0) -> Net:
    torch.manual_seed(seed)
    x = torch.tensor(np.stack([r["x"] for r in runs]), device=device)
    y = torch.tensor(np.stack([targets(r) for r in runs]), device=device)
    cx = torch.tensor(np.concatenate([windows(r["x"], 4) for r in check]).copy(), device=device)
    cy = torch.tensor(np.concatenate([targets(r)[::4] for r in check]), device=device)
    net = Net(x.shape[1]).to(device)
    steps = epochs * 200
    optimizer = torch.optim.AdamW(net.parameters(), 2e-3, weight_decay=1e-3)
    schedule = torch.optim.lr_scheduler.OneCycleLR(optimizer, 4e-3, total_steps=steps)
    best, kept, took = 1e9, None, torch.arange(WINDOW, device=device)
    for step in range(steps):
        r = torch.randint(len(x), (1024,), device=device)
        n = torch.randint(y.shape[1], (1024,), device=device)
        batch = x[r][torch.arange(1024, device=device)[:, None], :, n[:, None] + took].transpose(1, 2)
        # Besides the noise that the runs already have, a small gain error per signal
        batch = batch * (1 + 0.01 * torch.randn(1024, batch.shape[1], 1, device=device)) + 0.003 * torch.randn_like(batch)
        loss = nn.functional.cross_entropy(net.train()(batch), y[r, n], label_smoothing=0.01, ignore_index=-1)
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
        schedule.step()
        if step % 200 == 199:
            net.eval()
            with torch.no_grad():
                held = sum(float(nn.functional.cross_entropy(net(cx[i : i + 8192]), cy[i : i + 8192], reduction="sum", ignore_index=-1)) for i in range(0, len(cx), 8192)) / len(cx)
            if held < best:
                best, kept = held, {k: v.clone() for k, v in net.state_dict().items()}
            if step % 1000 == 999:
                print(f"  pass {(step + 1) // 200} of {epochs}: error on plants it does not learn from {held:.4f}, best {best:.4f}", flush=True)
    net.load_state_dict(kept)
    print(f"  validation loss {best:.4f}", flush=True)
    return net.eval()


def probabilities(net: Net, runs: list[dict]) -> list[np.ndarray]:
    out = []
    with torch.no_grad():
        for r in runs:
            x = torch.tensor(windows(r["x"]).copy(), device=device)
            out.append(torch.softmax(net(x), 1).cpu().numpy())
    return out


def evaluate(runs: list[dict], p: list[np.ndarray], alarm_at: float) -> dict:
    """What an operator would see: false alarms while all is well, and for each fault whether and how soon it is named."""
    kinds: dict[str, dict] = {}
    false_runs, quiet_sec, mixed, over = 0, 0.0, {}, [0, 0]
    for run, q in zip(runs, p, strict=True):
        t, lead = run["t"][WINDOW - 1 :], shown(q, run["dead"], alarm_at, HOLD)
        before = t < run["start"] if run["label"] else t < (0.0995 if run["kind"] == "starting" else 9.0)
        quiet_sec += before.sum() * SAMPLE_SEC
        false_runs += bool((lead[before] != 0).any())
        entry = kinds.setdefault(run["kind"], {"runs": 0, "named": 0, "noticed": 0, "delays": []})
        entry["runs"] += 1
        if run["end"] < 9 and run["kind"] in ("sag", "unbalance", "harmonics", "frequency"):
            left = lead[t >= run["end"] + OVER_SEC]
            if len(left):
                over[0] += 1
                over[1] += bool(left[-1] == 0)
        during = (t >= run["start"]) & (t < run["end"])
        after = lead[during]
        if not run["label"]:
            entry["false"] = entry.get("false", 0) + bool((lead[before] != 0).any())  # without the repeated end of a start
            continue
        entry["noticed"] += bool((after != 0).any())
        right = np.flatnonzero(after == run["label"])
        # The name that stands at the end counts, not one that was shown in passing.
        if len(right) and after[-1] == run["label"]:
            entry["named"] += 1
            entry["delays"].append(float(t[during][right[0]] - run["start"]) * 1000)
        else:
            name = CLASSES[int(after[-1])]
            mixed[f"{run['kind']} shown as {name}"] = mixed.get(f"{run['kind']} shown as {name}", 0) + 1
    table = {}
    for kind, e in sorted(kinds.items()):
        if "false" in e:
            table[kind] = {"runs": e["runs"], "false_alarms": e["false"]}
        else:
            table[kind] = {"runs": e["runs"], "noticed": e["noticed"], "named_right": e["named"],
                           "ms_to_name_median": round(float(np.median(e["delays"])), 1) if e["delays"] else None,
                           "ms_to_name_95": round(float(np.percentile(e["delays"], 95)), 1) if e["delays"] else None}
    faults = [v for v in table.values() if "noticed" in v]
    return {"faults": sum(v["runs"] for v in faults), "noticed": sum(v["noticed"] for v in faults),
            "named_right": sum(v["named_right"] for v in faults), "runs_with_false_alarm": false_runs, "runs": len(runs),
            "quiet_seconds": round(quiet_sec, 2), "ended_faults": over[0], "back_to_normal": over[1], "by_kind": table, "mixed_up": dict(sorted(mixed.items(), key=lambda e: -e[1])[:12])}


def threshold(runs: list[dict], p: list[np.ndarray]) -> float:
    """The lowest one with the fewest false alarms plus missed names, a false alarm counting five times."""
    def harm(at: float) -> float:
        found = evaluate(runs, p, at)
        return 5 * found["runs_with_false_alarm"] + found["faults"] - found["named_right"]

    return min(MOST_FALSE_PER_HOUR_TRIES, key=harm)


def main(folder: str, epochs: int = 40, out: Path | None = None) -> None:
    files = sorted(Path(folder).glob("plant_????.npz"))
    order = np.random.default_rng(7).permutation(len(files))
    a, b = round(0.7 * len(files)), round(0.85 * len(files))
    split = [[files[i] for i in order[s]] for s in (slice(a), slice(a, b), slice(b, None))]
    print(f"plants: {[len(s) for s in split]}, on {device}", flush=True)
    report: dict = {"plants": dict(zip(("training", "validation", "test"), map(len, split), strict=True)), "classes": NAMES}
    for physics in (False, True) if out is None else (True,):
        started = time.time()
        fit = [run for n, size in enumerate((0.3, 1, 2)) for run in load(split[0], physics, size * NOISE, n)]
        held, test, rough = load(split[1], physics, NOISE, 3), load(split[2], physics), load(split[2], physics, 3 * NOISE, 4)
        net = train(fit, held, physics, epochs=epochs)
        at = threshold(held, probabilities(net, held))
        found = evaluate(test, probabilities(net, test), at)
        noisy = evaluate(rough, probabilities(net, rough), at)
        report["with_physics" if physics else "signals_only"] = {"alarm_at": at, **found, "with_3_times_more_noise": {
            k: noisy[k] for k in ("noticed", "named_right", "runs_with_false_alarm")}}
        print(f"physics {physics}: {time.time() - started:.0f} s, alarm at {at}, named {found['named_right']}/{found['faults']}, "
              f"noticed {found['noticed']}, false {found['runs_with_false_alarm']}/{found['runs']}; noisy {noisy['named_right']}, {noisy['runs_with_false_alarm']}", flush=True)
    weights = {k: v.cpu().numpy() for k, v in net.state_dict().items()}
    place = out or WEIGHTS.parent
    np.savez_compressed(place / WEIGHTS.name, **weights, physics=True, alarm_at=at, hold=HOLD)
    # The NumPy version must say the same as PyTorch.
    sample = windows(test[3]["x"])
    gap = np.abs(Detector(place / WEIGHTS.name).probabilities(sample) - probabilities(net, test[3:4])[0]).max()
    assert gap < 1e-4, gap
    (place / "report.json").write_text(json.dumps(report, indent=1) + "\n")


def score(folder: str, weights: Path = WEIGHTS) -> dict:
    files = sorted(Path(folder).glob("plant_????.npz"))
    detector, noise, scores = Detector(weights), {"with_sensor_noise": NOISE, "with_3_times_more_noise": 3 * NOISE}, {}
    for name, size in {"": 0.0, **noise}.items():
        runs = load(files, True, size, 5)
        scores[name] = evaluate(runs, [detector.probabilities(windows(r["x"])) for r in runs], detector.alarm_at)
    found = scores[""] | {name: {k: scores[name][k] for k in ("noticed", "named_right", "runs_with_false_alarm")} for name in noise}
    return {"plants": len(files), **found}


def fresh(folder: str) -> None:
    place = Path(__file__).with_name("report.json")
    report = json.loads(place.read_text()) | {"fresh_plants": score(folder)}
    place.write_text(json.dumps(report, indent=1) + "\n")
    print(json.dumps(report["fresh_plants"]))


if __name__ == "__main__":
    if sys.argv[1] == "--fresh":
        fresh(sys.argv[2])
    elif sys.argv[1] == "--score":
        print(json.dumps(score(sys.argv[2], *map(Path, sys.argv[3:4]))))
    elif "--out" in sys.argv:
        main(sys.argv[1], int(sys.argv[2]), Path(sys.argv[-1]))
    else:
        main(sys.argv[1], *map(int, sys.argv[2:3]))
