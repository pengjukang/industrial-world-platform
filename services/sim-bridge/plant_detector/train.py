"""Trains the plant detector on the runs of make_data.py. Needs PyTorch; takes a few minutes.

    python plant_detector/train.py <folder> [--out <folder>] [--passes 40]
    python plant_detector/train.py --score <folder of other runs> [--weights <file>]

The fixed rules of condition.py look at the same runs with the same sensor noise, so both can be compared.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import condition
import numpy as np
from make_data import read
from net import CLASSES, EVERY, NAMES, WEIGHTS, WINDOW, Detector, channels, shown, windows

MARGIN_SEC = 15  # from the start of a fault until a name is expected
CLEAR_STRAINER = 2.0  # from here on a strainer counts as clogging; below 1.15 as clean
WARMEST_COOLANT_C = 28.0  # of a battery in make_data.py
TRIES = (0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.98, 0.99)


def targets(unit: dict) -> np.ndarray:
    """The right class at every second, or -1 where nobody can tell: a converter or a battery that does nothing shows no fault."""
    t, v, kind = np.arange(len(next(iter(unit["values"].values())))), unit["values"], unit["kind"]
    y = np.zeros(len(t), dtype=np.int64)
    if not kind:
        return y
    y[t >= unit["start"]] = -1
    here = t >= unit["start"] + MARGIN_SEC
    last = lambda x: np.convolve(x, np.ones(60) / 60)[: len(x)]  # noqa: E731 - mean of the last minute
    name = CLASSES[unit["family"]][kind]
    if unit["family"] == "sst":
        here &= last(v["power_kw"]) > 2000
    elif unit["family"] == "dcdc":
        here &= last(np.abs(v["power_kw"])) > 500
    elif unit["family"] == "bms":
        here &= np.sqrt(last(v["string_a"] ** 2)) > 60 if name == "cell" else last(v["cell_avg_c"]) > WARMEST_COOLANT_C + 3
    elif name == "strainer":
        here &= unit["strainer"] >= CLEAR_STRAINER
    else:
        here &= last(v["power_kw"]) > 50
    y[here] = kind
    return y




def load(files: list[Path], noise: float, seed: int) -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {f: [] for f in CLASSES}
    for file in files:
        for unit in read(file, noise, seed):
            unit["x"], unit["y"] = channels(unit["family"], unit["values"]), targets(unit)
            found[unit["family"]].append(unit)
    return found


def train_family(family: str, fit: list[dict], held: list[dict], passes: int, done: int, total: int) -> tuple[dict, float]:
    import torch
    from torch import nn

    class Net(nn.Module):
        def __init__(self, signals: int) -> None:
            super().__init__()
            self.c1, self.c2 = nn.Conv1d(signals, 32, 9, 2), nn.Conv1d(32, 48, 7, 2)
            self.d1, self.d2, self.drop = nn.Linear(144, 48), nn.Linear(48, len(CLASSES[family])), nn.Dropout(0.2)

        def forward(self, x: "torch.Tensor") -> "torch.Tensor":
            h = torch.relu(self.c2(torch.relu(self.c1(x))))
            return self.d2(self.drop(torch.relu(self.d1(torch.cat([h.amax(2), h.mean(2), h[:, :, -1]], 1)))))

    device = "cuda" if torch.cuda.is_available() else "cpu"
    torch.manual_seed(0)
    x = torch.tensor(np.stack([u["x"] for u in fit]), device=device)
    y = np.stack([u["y"][WINDOW - 1 :] for u in fit])
    # Every class is drawn equally often, as most machines are healthy most of the time
    places = [torch.tensor(np.argwhere(y == k), device=device) for k in range(len(CLASSES[family]))]
    share = 512 // len(places)
    cx = torch.tensor(np.concatenate([windows(u["x"])[::3] for u in held]).copy(), device=device)
    cy = torch.tensor(np.concatenate([u["y"][WINDOW - 1 :][::EVERY][::3] for u in held]), device=device)
    took = torch.arange(WINDOW, device=device)
    net = Net(x.shape[1]).to(device)
    steps = passes * 100
    optimizer = torch.optim.AdamW(net.parameters(), 1e-3, weight_decay=1e-3)
    schedule = torch.optim.lr_scheduler.OneCycleLR(optimizer, 3e-3, total_steps=steps)
    best, kept = 1e9, None
    for step in range(steps):
        at = torch.cat([p[torch.randint(len(p), (share,), device=device)] for p in places])
        label = torch.arange(len(places), device=device).repeat_interleave(share)
        batch = x[at[:, 0][:, None], :, at[:, 1][:, None] + took].transpose(1, 2)
        loss = nn.functional.cross_entropy(net.train()(batch), label, label_smoothing=0.01)
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
        schedule.step()
        if step % 100 == 99:
            net.eval()
            with torch.no_grad():
                error = float(nn.functional.cross_entropy(net(cx), cy, ignore_index=-1))
            if error < best:
                best, kept = error, {k: v.clone() for k, v in net.state_dict().items()}
            print(f"  pass {done + (step + 1) // 100} of {total}: error on plants it does not learn from {error:.4f}, best {best:.4f}", flush=True)
    return {k: v.cpu().numpy() for k, v in kept.items()}, best


def judge(units: list[dict], said: list[np.ndarray]) -> dict:
    """For each machine: was it named, how soon after it could be seen, and was there a false alarm before or another name."""
    table: dict[str, dict] = {}
    false = healthy = wrong = 0
    for unit, verdict in zip(units, said, strict=True):
        t = np.arange(len(verdict)) * EVERY + WINDOW - 1
        y = unit["y"][WINDOW - 1 :][::EVERY]
        healthy += 1
        false += bool(((verdict != 0) & (t < unit["start"])).any())
        wrong += bool(((verdict != 0) & (verdict != unit["kind"]) & (t >= unit["start"])).any())
        seen = np.flatnonzero(y == unit["kind"]) if unit["kind"] else []
        if len(seen) < 12:  # never visible for a minute
            continue
        entry = table.setdefault(CLASSES[unit["family"]][unit["kind"]], {"runs": 0, "named_right": 0, "sec": []})
        entry["runs"] += 1
        right = np.flatnonzero((verdict == unit["kind"]) & (t >= unit["start"]))
        if len(right):
            entry["named_right"] += 1
            entry["sec"].append(max(0.0, float(t[right[0]] - t[seen[0]])))
    for entry in table.values():
        sec = entry.pop("sec")
        entry["sec_to_name_median"] = round(float(np.median(sec))) if sec else None
    return {"by_kind": table, "machines": healthy, "false_alarms": false, "wrong_names": wrong}


def network_says(detector: Detector, family: str, units: list[dict], alarm_at: float | None = None) -> list[np.ndarray]:
    return [shown(detector.probabilities(family, windows(u["x"])), alarm_at or detector.alarm_at[family]) for u in units]


RULE_NAMES = {"Junctions": ("sst", "cooling"), "power modules run": ("dcdc", "module"), "Junctions warmer than their losses": ("dcdc", "cooling"),
              "One cell falls": ("bms", "cell"), "The cooling carries": ("bms", "cooling"), "No coolant flow": ("cdu", "pump"), "strainer lets": ("cdu", "strainer")}


def rules_say(family: str, units: list[dict]) -> list[np.ndarray]:
    """The fixed rules, which know the modules' own count and get the last minute, as in the live data center."""
    said = []
    for u in units:
        v, out = dict(u["values"]), []
        n = len(next(iter(v.values())))
        if family == "dcdc":
            off = (np.arange(n) >= u["start"]) & (u["kind"] == 1)
            v |= {"modules_on": np.where(off, 3.0, 4.0), "limit_kw": np.where(off, 1875.0, 2500.0)}
        for end in range(WINDOW, n + 1, EVERY):
            last = {k: x[end - 60 : end] for k, x in v.items()}
            now = {k: float(x[-1]) for k, x in last.items()} | {"worst_cell": "", "online": True, "throughput_kwh": 0.0}
            _, found, _ = condition.JUDGES[family](last, now)
            names = [kind for f in found for text, (fam, kind) in RULE_NAMES.items() if fam == family and text in f["finding"]]
            out.append(CLASSES[family].index(names[0]) if names else 0)
        said.append(shown(np.eye(len(CLASSES[family]))[out], 0.5))  # three looks that agree, as for the network
    return said


def score(folder: str, weights: Path, rules: bool = True) -> dict:
    files = sorted(Path(folder).glob("run_????.npz"))
    units, detector = load(files, 1.0, 9), Detector(weights)
    report: dict = {"runs": len(files), "network": {f: judge(units[f], network_says(detector, f, units[f])) for f in CLASSES}}
    if rules:
        report["rules"] = {f: judge(units[f], rules_say(f, units[f])) for f in CLASSES}
    for who in ("network", "rules") if rules else ("network",):
        parts = report[who].values()
        report[f"{who}_total"] = {"faults": sum(k["runs"] for p in parts for k in p["by_kind"].values()),
                                  "named_right": sum(k["named_right"] for p in parts for k in p["by_kind"].values()),
                                  "false_alarms": sum(p["false_alarms"] for p in parts), "wrong_names": sum(p["wrong_names"] for p in parts), "machines": sum(p["machines"] for p in parts)}
    return report


def main(folder: str, out: Path, passes: int) -> None:
    files = sorted(Path(folder).glob("run_????.npz"))
    cut = round(0.8 * len(files))
    fit = [load(files[:cut], size, n) for n, size in enumerate((0.3, 1.0, 2.0))]
    held = load(files[cut:], 1.0, 7)
    saved, place = {}, out / "weights.npz"
    for n, family in enumerate(CLASSES):
        print(f"learning {family}", flush=True)
        weights, _ = train_family(family, [u for part in fit for u in part[family]], held[family], passes, n * passes, len(CLASSES) * passes)
        saved |= {f"{family}.{k}": v for k, v in weights.items()} | {f"{family}.alarm_at": 0.5}
    np.savez_compressed(place, **saved)
    detector = Detector(place)
    for family in CLASSES:
        def harm(at: float, family: str = family) -> float:
            found = judge(held[family], network_says(detector, family, held[family], at))
            return 5 * found["false_alarms"] + sum(k["runs"] - k["named_right"] for k in found["by_kind"].values())

        saved[f"{family}.alarm_at"] = min(TRIES, key=harm)
    np.savez_compressed(place, **saved)
    (out / "report.json").write_text(json.dumps({"plants": {"training": cut, "validation": len(files) - cut}, "classes": NAMES}, indent=1) + "\n")
    print("learned; alarm thresholds " + ", ".join(f"{f} {saved[f'{f}.alarm_at']}" for f in CLASSES), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--out", type=Path, default=Path(__file__).parent)
    ap.add_argument("--passes", type=int, default=30)
    ap.add_argument("--score", action="store_true")
    ap.add_argument("--weights", type=Path, default=WEIGHTS)
    a = ap.parse_args()
    if a.score:
        print(json.dumps(score(a.folder, a.weights)))
    else:
        a.out.mkdir(parents=True, exist_ok=True)
        main(a.folder, a.out, a.passes)
