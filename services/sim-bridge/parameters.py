"""Plant parameters estimated from measured values, beside the values of the design."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

import datacenter


def _fit(columns: list[np.ndarray], y: np.ndarray) -> np.ndarray | None:
    """Least squares, or None when the plant moved too little to tell the parameters apart."""
    a = np.column_stack(columns)
    size = np.linalg.norm(a, axis=0)
    if not size.all() or np.linalg.cond(a / size) > 300:
        return None
    return np.linalg.lstsq(a, y, rcond=None)[0]


def _entry(name: str, value: float | None, design: float, unit: str, method_pct: float = 3.0) -> dict[str, Any]:
    """method_pct: how far the estimate can be off although nothing in the plant has changed."""
    if value is None or not np.isfinite(value):
        return {"parameter": name, "estimate": None, "design": design, "unit": unit, "note": "the load changed too little to tell"}
    return {"parameter": name, "estimate": float(f"{value:.4g}"), "design": float(f"{design:.4g}"), "unit": unit,
            "difference_pct": round(100 * (value / design - 1), 1), "method_error_pct": method_pct,
            "verdict": "drifted" if abs(value / design - 1) > method_pct / 100 else "as designed, within the error of the method"}


def live(col: Mapping[str, np.ndarray], plant_mw: np.ndarray) -> dict[str, Any]:
    """Of one SST of the live data center, from ten values a second. plant_mw: power all SSTs take from the grid."""
    on = (col["grid_mw"] > 0.3) & (col["sst_mw"] > 0.3) & (col["bus_v"] > 700)
    if on.sum() < 100:
        raise ValueError("The SST was not running long enough in this time")
    p, loss = col["sst_mw"][on], col["loss_kw"][on]
    found = []
    curve = _fit([np.ones_like(p), p * p], loss)
    found.append(_entry("SST loss without load", None if curve is None else curve[0], datacenter.SST_LOSS_IDLE_KW, "kW"))
    found.append(_entry("SST loss that grows with the square of the power", None if curve is None else curve[1], datacenter.SST_LOSS_KW_PER_MW2, "kW/MW2"))
    heat = _fit([np.ones_like(p), p, p * p], col["junction_c"][on])
    middle = float(np.median(p))
    found.append(_entry(f"junction temperature at {middle:.1f} MW", None if heat is None else float(heat @ [1, middle, middle**2]),
                        datacenter.junction_c(middle), "C"))
    grid = np.maximum(plant_mw[on], 0.01)
    # At unity power factor V^2 is close to V0^2 - 2 R P - (something) P^2; the last part is mostly the reactance
    weak = _fit([np.ones_like(grid), grid, grid * grid], col["grid_kv"][on] ** 2)
    drop = None if weak is None else -weak[1] / 2
    z = datacenter.V_GRID_KV**2 / (datacenter.SHORT_CIRCUIT_RATIO * datacenter.BLOCKS * datacenter.SST_RATED_MW)
    found.append(_entry("grid resistance, seen from the plant (design: the grid assumed for the live model)", drop, z / np.hypot(1, datacenter.GRID_XR), "ohm", 15.0))
    battery, soc = col["battery_mw"], col["soc_pct"]
    moved = float(soc[0] - soc[-1])
    energy = float(battery.sum()) * 0.1 / 3.6
    found.append(_entry("battery capacity", energy / (moved / 100) if abs(moved) > 1 else None, datacenter.BATTERY_KWH, "kWh"))
    if abs(moved) <= 1:
        found[-1]["note"] = "the charge moved by less than 1 %"
    found.append({"parameter": "grid strength (short-circuit ratio)", "estimate": None, "assumed": datacenter.SHORT_CIRCUIT_RATIO,
                  "note": "The live model has no estimator of it, so there is never a value here, whatever the load does. Its grid is simply assumed."})
    return {"covers_sec": round(len(p) * 0.1, 1), "parameters": found, "how": "least squares on the live values. Only a "
            "verdict of drifted points to wear, a wrong sensor or a changed grid. This is a calculation of the twin. The SST's own "
            "controller measures the grid strength and the ageing of its parts online; that is in the test cases, not in the live model."}


def grid_strength(run: Any) -> dict[str, Any]:
    """The short-circuit ratio that the controller measured in an SST test case. Before its first accepted measurement it
    works with a declared value, which must not pass for a result."""
    c, t = run.cols, np.asarray(run.cols["t"])
    found = {"parameter": "grid strength (short-circuit ratio)", "estimate": None, "simulated": round(_end(c["scr_true"], t), 3),
             "by": "controller, from current probes", "measurements_completed": int(c["probes"][-1])}
    if found["measurements_completed"]:
        return found | {"estimate": round(_end(c["scr"], t), 3)}
    return found | {"note": f"Not measured in this case: no measurement was completed in its {t[-1]:.2g} s. The controller worked with the declared "
                            f"start value {_end(c['scr'], t):.3g}, which is not a result."}


def measured_in_tests(runs: Mapping[str, Any]) -> dict[str, Any]:
    """Every recorded case in which the controller completed a measurement of the grid."""
    found = {case: grid_strength(run) for case, run in runs.items()}
    return {"what": "SCR measured by the SST's controller at the end of these recorded 50 Hz test cases, beside the simulated grid",
            "cases": {case: {"measured": g["estimate"], "simulated": g["simulated"], "measurements": g["measurements_completed"]}
                      for case, g in found.items() if g["estimate"] is not None},
            "other_cases": "no completed measurement; most are too short or disturbed"}


def _end(values: Sequence[float], t: np.ndarray) -> float:
    return float(np.nanmean(np.asarray(values)[t > t[-1] - 0.03]))


def _transformers(read: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """What the controller's estimators of ageing read for the transformers of the 72 modules at the end of a case."""
    if not read:
        return []
    found = []
    for key, alarm, name, limit in (
        ("r", "al_r", "resistance of transformer and switches", "alarm when it means a winding 60 K hotter than the heat balance says"),
        ("f", "al_f", "resonance of the transformer's tank", "alarm at 2.5 % drift"),
    ):
        part = np.asarray(read[key]) / read["design"][key]
        where = [f"module {i + 1} (phase {'ABC'[i // 24]}, position {i % 24 + 1})" for i in range(len(part))]
        found.append({
            "parameter": f"{name}, part of design", "median": round(float(np.median(part)), 3),
            "furthest_from_design": {where[i]: round(float(part[i]), 3) for i in np.argsort(-np.abs(part - 1))[:3]},
            "alarm_in": [where[i] for i, on in enumerate(read[alarm]) if on], "limit": limit,
            "by": "controller, mean of the module's two tanks",
        })
    if not read["r_valid"]:
        found[0]["note"] = "Some transformers have no reading yet, as the load changed too little; they show the design value."
    return found


def of_test(run: Any) -> dict[str, Any]:
    """Of an SST test case: what the controller's own estimators found, and losses fitted to the record."""
    c, t = run.cols, np.asarray(run.cols["t"])
    found = [
        grid_strength(run),
        {"parameter": "reactor inductance with the grid's share, part of design", "estimate": round(_end(c["L"], t), 3), "by": "controller"},
        {"parameter": "link capacitance, part of design", "estimate": round(_end(c["C"], t), 3), "by": "controller, disturbed by load steps"},
        *_transformers(run.transformers),
        {"parameter": "insulation to earth", "estimate": round(_end(c["riso"], t), 2), "unit": "kOhm", "by": "controller"},
    ]
    quiet = np.asarray([not on for on in run.on]) & (t > 0.06) & (np.asarray(c["mode"]) == 1)
    steady = np.zeros(len(t), dtype=bool)
    p, loss, vbus = (np.asarray(c[k]) for k in ("Pdc", "loss", "vbus"))
    for i in range(20, len(t)):
        steady[i] = quiet[i] and np.ptp(p[i - 20 : i + 1]) < 0.15 * max(1.0, p[i])
    if steady.sum() > 60 and np.ptp(p[steady]) > 1.0:
        curve = _fit([p[steady], p[steady] ** 2], loss[steady])
        if curve is not None:
            found.append({"parameter": "SST losses", "estimate": f"{curve[0]:.3g} kW/MW x P + {curve[1]:.3g} kW/MW2 x P^2", "by": "fit to the record"})
    gains = {name: round(_end(c[k], t), 3) for k, name in (("k_pll", "PLL bandwidth"), ("k_l", "current loop"), ("k_c", "energy loop"))
             if k in c}
    return {"parameters": found, "gain_factors_in_use": gains, "note": "1.0 means as designed."}
