"""Runs one test case of the SST dashboard and prints a JSON line for every recorded moment.

    python worker.py --list        the cases
    python worker.py SAG_60        one case
    python worker.py SAG_60 0.02   only its first 0.02 s, which gives no result
    python worker.py SAG_60 --gains '{"energy_p": 1.5}'   with other controller gains, see tune.py
"""

import json
import os
import sys
import types
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

ENGINE = "1bcdafe"  # the commit `engine/` was copied from
RECORD_STEPS = 50  # one record every 0.5 ms, as on the dashboard
MODULES_EVERY = 4  # the values of all 72 modules every 2 ms


def _stand_in_for_torch() -> None:
    """PyTorch is large, and the engine only needs it to create two networks. One is never asked. The other, a small
    correction in the battery converter, is evaluated with NumPy from the trained weights that `_load_weights` gives it."""

    class Unused:
        def __init__(self, *_: object, **__: object) -> None: ...

        def __call__(self, *args: object, **_: object) -> object:
            return args[0] if args and callable(args[0]) else self  # also works as a decorator

        def __getattr__(self, name: str) -> object:
            if name.startswith("__"):
                raise AttributeError(name)
            return Unused()

        def __getitem__(self, _: object) -> object:
            return Unused()

        def __enter__(self) -> None: ...

        def __exit__(self, *_: object) -> None: ...

    class Module:
        def register_buffer(self, *_: object) -> None: ...

        def modules(self) -> tuple[()]:
            return ()

        def __call__(self, *_: object) -> None:
            raise RuntimeError("The SST test bench runs without PyTorch")

    torch, nn = types.ModuleType("torch"), types.ModuleType("torch.nn")
    for module in (torch, nn):
        module.__getattr__ = lambda name: Unused()  # type: ignore[method-assign]
    nn.Module, torch.nn, torch.Tensor = Module, nn, Unused
    sys.modules.update({"torch": torch, "torch.nn": nn})


_stand_in_for_torch()
sys.path.insert(0, str(Path(__file__).parent / "engine" / "scripts"))
import dashboard_engine as engine  # noqa: E402
import numpy as np  # noqa: E402
from converter_cases import CONVERTER_CASES, scenarios  # noqa: E402
from pinn_sst.models.dab_pinn import DAB3LevelSurrogatePINN  # noqa: E402


def _load_weights(converter: DAB3LevelSurrogatePINN) -> None:
    with np.load(Path(__file__).parent / "battery_converter_weights.npz") as weights:
        vars(converter).update({name: weights[name] for name in weights.files})


DAB3LevelSurrogatePINN._sync_numpy_weights = _load_weights


engine.SCENARIOS.update(scenarios())


def disturbances(x: object, f_nominal: float) -> list[list[str]]:
    """What is being done to the plant now: [machine in the 3D world, text]."""
    found: list[list[str]] = []
    percent = round(100 * x.V_pos_seq_pu)
    if x.V_pos_seq_pu < 0.95 or x.V_neg_seq_pu > 0.01:
        uneven = f", {100 * x.V_neg_seq_pu:.0f} % unbalance" if x.V_neg_seq_pu > 0.01 else ""
        found.append(["grid_line", f"Grid voltage at {percent} %{uneven}"])
    if any(x.V_harm_pu):
        found.append(["grid_line", "Harmonics in the grid voltage"])
    if abs(x.f_grid_Hz - f_nominal) > 0.02:
        found.append(["grid_line", f"Grid frequency {x.f_grid_Hz:.2f} Hz"])
    if x.SCR_step_pu > 2.0:
        found.append(["grid_line", "Weak grid"])
    if x.breaker_open_ext:
        found.append(["hv_sst", "Grid breaker opened"])
    if x.stop_cmd:
        found.append(["hv_relays", "Stop command"])
    if x.fi_pebb_type:
        phase, module = divmod(x.fi_pebb_id - 1, 24)
        found.append(["sst", f"Fault in module {module + 1} of phase {'ABC'[phase]}"])
    if x.dc_fault_active:
        found.append(["dc_main", "Short circuit on the 800 V bus"])
    if x.dc_bus_fault:
        found.append(["dc_main", "Short circuit on the 800 V bus, between the breakers"])
    if x.gnd_fault_pole:
        found.append(["dc_main", f"Earth fault, {'positive' if x.gnd_fault_pole == 1 else 'negative'} pole"])
    if x.dc_feeder_fault:
        found.append([f"dc_feeder_{x.dc_feeder_fault}", f"Short circuit on feeder {x.dc_feeder_fault}"])
    if x.bess_fault:
        found.append(["dc_battery", "Short circuit at the battery"])
    if x.bess_offline:
        found.append(["ess_dcdc", "Battery switched off"])
    return found


def cases() -> dict[str, object]:
    meta = engine.meta()
    return {
        "engine": ENGINE,
        "model": {k: meta[k] for k in ("kv", "mw", "f", "i_a_rms", "modes", "bus_block", "bus_trip", "est_min", "est_max")},
        "cases": [
            {"id": k, "title": title, "note": note, "group": opt["g"], "t_end": opt["t"], "views": opt["v"],
             "area": "dcdc" if k in CONVERTER_CASES else "sst"}
            for k, (title, note, _, opt) in engine.SCENARIOS.items()
        ],
    }


def run(case: str, seconds: float | None = None, gains: dict[str, float] | None = None) -> None:
    opt = engine.SCENARIOS[case][3]
    bench = engine.LiveEngine(case, "AVG")
    if gains:
        from tune import set_gains

        set_gains(bench, gains)
    f_nominal = bench.P.grid.f_nom
    for n in range(round((seconds or opt["t"]) / engine.DT / RECORD_STEPS)):
        bench.advance(RECORD_STEPS)
        x = bench.inputs(bench.n * engine.DT)
        line = {"row": bench.rows[-1], "on": disturbances(x, f_nominal), "grid": [x.V_pos_seq_pu, x.f_grid_Hz]}
        if n % MODULES_EVERY == 0:
            line["modules"] = {k: bench.modules[k] for k in ("link", "bypass")}
        print(json.dumps(line, separators=(",", ":")), flush=n % 20 == 0)
    pebb = bench.P.hw.pebb
    # What the controller's estimators of ageing read at the end, for all 72 modules (mOhm, kHz)
    estimates = {k: bench.modules[k] for k in ("r", "f", "al_r", "al_f", "r_valid")}
    estimates["design"] = {"r": pebb.R_out * 1e3, "f": pebb.f_r / 1e3}
    print(json.dumps({"check": bench.check, "transformers": estimates}), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--list"]:
        print(json.dumps(cases()))
    else:
        args = sys.argv[2:]
        gains = json.loads(args.pop(args.index("--gains") + 1)) if "--gains" in args else None
        run(sys.argv[1], *map(float, [a for a in args if a != "--gains"][:1]), gains=gains)
