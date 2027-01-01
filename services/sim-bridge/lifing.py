"""Wear of the SST's SiC modules and link capacitors, from the temperatures and power of the live twin.

For comparing ways of operating. It is not a prediction of a failure date: the real modules, capacitors and their test
curves are not known.

Power cycling: Semikron Danfoss AN 21-001 (rev. 12, 2024), equation in 2.1 with tables 2 and 3. It covers swings of 30 to
120 K and heating times of 0.04 to 60 s, and gives a factor of 0.33 for SiC chips up to 1200 V. The 1.7 kV chips of the
front end lie outside that.
Capacitors: L = L0 (V/V0)^-n 2^((T0-T)/10), with n from 7 to 9.4 for polypropylene film (Wang and Blaabjerg, IEEE Trans.
Ind. Appl. 2014, eq. 2). L0, V0 and T0 are assumed.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

K_B = 1.38e-23
SIC_FACTOR = 0.33
# A0, T0, Ea, C, gamma; A1, lambda and alpha are the same in both tables
ASSEMBLIES = {"soldered chips": (2.9e9, 40.0, 4.5e-20, 0.38, -0.70), "sintered chips": (2.05e11, 38.0, 2.54e-20, 1.44, -1.21)}
A1, LAMBDA, ALPHA = 60.0, 17.0, -4.3
SMALLEST_SWING_K = 10.0
# Junction to case, out of junction to coolant (0.025 of 0.0475 K/W, assumed in the SST design): the part that follows
# the power within a second while the heatsink stays even
FAST_SHARE = 0.025 / 0.0475

# Link capacitors. ESR and thermal resistance as in the SST model; the rest is assumed.
LINK_V, LINK_HALF_V, MODULE_KW, MODULES = 1490.0, 745.0, 135.0, 72
CAP_ESR_OHM, CAP_K_PER_W = 0.001, 2.0
CAP_SURROUNDING_C = 45.0
CAP_RATED_V, CAP_RATED_HOT_C, CAP_RATED_HOURS = 900.0, 70.0, 100_000.0
CAP_VOLTAGE_EXPONENTS = (7.0, 9.4)
YEAR_H = 8760.0
LONG_YEARS = 50.0


def cycles_to_failure(swing_k: float, mean_c: float, heating_sec: float, assembly: str, factor: float = SIC_FACTOR) -> float:
    a0, t0, ea, c, gamma = ASSEMBLIES[assembly]
    beta = math.exp(-(swing_k - t0) / LAMBDA)
    time = ((c + min(60.0, max(0.04, heating_sec))) / (c + 2.0)) ** gamma
    return a0 * (A1 / swing_k) ** beta * swing_k**ALPHA * math.exp(ea / (K_B * (mean_c + 273.15))) * time * factor


def rainflow(values: np.ndarray, sample_sec: float) -> list[tuple[float, float, float, float]]:
    """Temperature swings as (size, mean, heating seconds, count), by the three-point method of ASTM E1049."""
    x = np.asarray(values, dtype=float)
    step = np.diff(x)
    keep = np.flatnonzero(step)
    if not len(keep):
        return []
    turn = [0, *(int(b) for a, b in zip(keep[:-1], keep[1:], strict=True) if step[a] * step[b] < 0), len(x) - 1]
    found: list[tuple[float, float, float, float]] = []

    def count(a: int, b: int, n: float) -> None:
        found.append((abs(x[a] - x[b]), (x[a] + x[b]) / 2, abs(b - a) * sample_sec, n))

    stack: list[int] = []
    for point in turn:
        stack.append(point)
        while len(stack) >= 3:
            last, before = abs(x[stack[-1]] - x[stack[-2]]), abs(x[stack[-2]] - x[stack[-3]])
            if last < before:
                break
            if len(stack) == 3:
                count(stack[0], stack[1], 0.5)
                stack.pop(0)
            else:
                count(stack[-3], stack[-2], 1.0)
                del stack[-3:-1]
    for a, b in zip(stack[:-1], stack[1:], strict=True):
        count(a, b, 0.5)
    return found


def _years(x: float) -> float | str:
    return f"more than {LONG_YEARS:.0f}" if x > LONG_YEARS else float(f"{x:.2g}")


def _sic_years(swings: list[tuple[float, float, float, float]], seconds: float) -> dict[str, float | str]:
    result = {}
    for assembly in ASSEMBLIES:
        damage = sum(n / cycles_to_failure(k, mean, heat, assembly) for k, mean, heat, n in swings if k >= SMALLEST_SWING_K)
        result[assembly] = _years(seconds / damage / 3600 / YEAR_H if damage > 0 else math.inf)
    return result


def capacitor_hot_spot_c(sst_mw: float) -> float:
    """The link carries the single-phase power pulsation; as much current again is assumed from switching."""
    module_a = sst_mw * 1000 / MODULES * 1000 / LINK_V
    rms_squared = 2 * (module_a / math.sqrt(2)) ** 2
    return CAP_SURROUNDING_C + CAP_K_PER_W * CAP_ESR_OHM * rms_squared


def estimate(junction_c: np.ndarray, sst_mw: np.ndarray, sample_sec: float, junction_of: Any, battery_mw: float) -> dict[str, Any]:
    """Wear if the plant went on like this, and how smoothing by the battery would change it."""
    seconds = len(junction_c) * sample_sec
    swings = rainflow(junction_c, sample_sec)
    large = [s for s in swings if s[0] >= SMALLEST_SWING_K]
    count = sum(s[3] for s in large)

    def years(found: list[tuple[float, float, float, float]]) -> dict[str, Any]:
        return {
            "worst_case_whole_swing": _sic_years(found, seconds),
            "heatsink_stays_even": _sic_years([(k * FAST_SHARE, mean, heat, n) for k, mean, heat, n in found], seconds),
        }

    sic: dict[str, Any] = {
        "swings_counted": count,
        "swings_per_hour": round(count / seconds * 3600),
        "typical_swing_k": round(float(np.average([s[0] for s in large], weights=[s[3] for s in large])), 1) if large else 0,
        "highest_junction_c": round(float(junction_c.max()), 1),
        "years_if_this_goes_on": years(swings),
    }
    if count >= 3:
        high, low, mean = float(np.percentile(sst_mw, 95)), float(np.percentile(sst_mw, 5)), float(sst_mw.mean())
        top, bottom = junction_of(max(mean, high - battery_mw)), junction_of(min(mean, low + battery_mw))
        heat = float(np.average([s[2] for s in large], weights=[s[3] for s in large]))
        sic["typical_swing_with_battery_smoothing_k"] = round(top - bottom, 1)
        sic["years_with_battery_smoothing"] = years([(top - bottom, (top + bottom) / 2, heat, count)])
    hot = float(np.mean([capacitor_hot_spot_c(p) for p in (np.percentile(sst_mw, q) for q in range(5, 100, 10))]))
    hours = [CAP_RATED_HOURS * (LINK_HALF_V / CAP_RATED_V) ** -n * 2 ** ((CAP_RATED_HOT_C - hot) / 10) for n in CAP_VOLTAGE_EXPONENTS]
    return {
        "minutes_of_data": round(seconds / 60, 1),
        "sic_modules": sic,
        "link_capacitors": {"hot_spot_c": round(hot, 1), "years_if_this_goes_on": [_years(h / YEAR_H) for h in hours]},
        "basis": "Typical published curves, for comparing ways of operating, not for a failure date. SiC: Semikron Danfoss AN 21-001. "
        "Capacitors: film capacitor law with assumed 100000 h at 70 C and 900 V. The twin lets the whole junction temperature "
        "follow the power within 0.05 s, which is the worst case; with a large heatsink only the part from junction to case does. "
        "The battery would wear from smoothing, which is not counted. Swings at twice the grid frequency, humidity and vibration are not counted.",
    }
