"""Signal processing for recorded and live values: spectrum (FFT) and wavelets, as findings rather than curves."""

from __future__ import annotations

import math
from typing import Any

import numpy as np

CYCLES = 6.0  # of a Morlet wavelet: a compromise between knowing when and knowing at which frequency
MIN_SAMPLES = 32


def _r(x: float) -> float:
    return float(f"{x:.4g}")


def _clean(values: np.ndarray) -> np.ndarray:
    x = np.asarray(values, dtype=float)
    good = np.isfinite(x)
    if len(x) < MIN_SAMPLES or good.sum() < MIN_SAMPLES:
        raise ValueError(f"At least {MIN_SAMPLES} values are needed; choose a longer part")
    if not good.all():
        x = np.interp(np.arange(len(x)), np.flatnonzero(good), x[good])
    return x


def _sine_amplitude(x: np.ndarray, sample_sec: float, hz: float) -> float:
    """Amplitude of one frequency by least squares, so that the length need not fit whole periods."""
    t = np.arange(len(x)) * sample_sec
    basis = np.column_stack([np.cos(2 * np.pi * hz * t), np.sin(2 * np.pi * hz * t), np.ones_like(t), t])
    a, b, *_ = np.linalg.lstsq(basis, x, rcond=None)[0]
    return math.hypot(a, b)


def spectrum(values: np.ndarray, sample_sec: float, fundamental_hz: float | None = None, count: int = 8) -> dict[str, Any]:
    """The strongest frequencies. With a fundamental also its harmonics and their total distortion (THD)."""
    x = _clean(values)
    n = len(x)
    slope = np.polyfit(np.arange(n), x, 1)
    flat = x - np.polyval(slope, np.arange(n))
    window = np.hanning(n)
    amplitude = np.abs(np.fft.rfft(flat * window, 4 * n)) * 2 / window.sum()
    hz = np.fft.rfftfreq(4 * n, sample_sec)
    resolution = 1 / (n * sample_sec)
    peak = np.flatnonzero((amplitude[1:-1] > amplitude[:-2]) & (amplitude[1:-1] >= amplitude[2:])) + 1
    peak = [i for i in peak if hz[i] >= 1.5 * resolution]  # slower than that is a trend, not a rhythm
    peak.sort(key=lambda i: -amplitude[i])
    floor = amplitude[peak[0]] * 0.03 if peak else 0.0
    kept: list[int] = []
    for i in peak:  # leave out the side lobes of a stronger one
        if amplitude[i] >= floor and all(abs(hz[i] - hz[k]) > 2 * resolution for k in kept):
            kept.append(i)
    result: dict[str, Any] = {
        "mean": _r(x.mean()),
        "rms_around_mean": _r(x.std()),
        "peaks": [{"hz": _r(hz[i]), "amplitude": _r(amplitude[i])} for i in kept[:count]],
        "resolution_hz": _r(resolution),
        "highest_hz": _r(0.5 / sample_sec),
    }
    if fundamental_hz and n * sample_sec * fundamental_hz >= 3:
        whole = round(math.floor(n * sample_sec * fundamental_hz + 1e-6) / fundamental_hz / sample_sec)
        part = x[-whole:]  # whole periods, from the end
        orders = range(1, int(0.5 / sample_sec / fundamental_hz - 1e-9) + 1)
        found = {k: _sine_amplitude(part, sample_sec, k * fundamental_hz) for k in orders}
        if found and found[1] > 0:
            high = {k: a for k, a in found.items() if k > 1}
            result["harmonics"] = {
                "fundamental_hz": fundamental_hz,
                "fundamental_amplitude": _r(found[1]),
                "thd_pct": _r(100 * math.sqrt(sum(a * a for a in high.values())) / found[1]),
                "largest_pct_of_fundamental": {
                    str(k): _r(100 * high[k] / found[1]) for k in sorted(high, key=lambda k: -high[k])[:6]},
                "up_to_order": max(found),
                "design_limit": "grid current at rated load: THD 3 %",
            }
    return result


def wavelet(values: np.ndarray, sample_sec: float, t0: float = 0.0, bands: int = 10) -> dict[str, Any]:
    """Morlet wavelets: when each frequency band is strongest, and the moments of sudden change."""
    x = _clean(values)
    n = len(x)
    flat = x - np.polyval(np.polyfit(np.arange(n), x, 1), np.arange(n))
    lowest, highest = max(4 / (n * sample_sec), 1e-3), 0.35 / sample_sec
    if lowest >= highest:
        raise ValueError("This part is too short for wavelets; choose a longer one")
    size = 2 ** math.ceil(math.log2(3 * n))
    padded = np.pad(flat, n, mode="reflect")
    transformed = np.fft.fft(padded, size)
    omega = 2 * np.pi * np.fft.fftfreq(size, sample_sec)
    found = []
    for f in np.geomspace(lowest, highest, bands):
        scale = CYCLES / (2 * np.pi * f)
        # Scaled so that a sine of amplitude 1 gives 1
        kernel = 2 * np.exp(-0.5 * (scale * omega - CYCLES) ** 2) * (omega > 0)
        size_now = np.abs(np.fft.ifft(transformed * kernel))[n : 2 * n]
        top = int(size_now.argmax())
        strong = size_now > size_now[top] / 2
        start = top - int(np.argmin(strong[: top + 1][::-1])) + 1 if not strong[: top + 1].all() else 0
        end = top + int(np.argmin(strong[top:])) - 1 if not strong[top:].all() else n - 1
        found.append({
            "hz": _r(f), "largest_amplitude": _r(size_now[top]), "at_ms": round(1000 * (t0 + top * sample_sec), 1),
            "strong_from_ms": round(1000 * (t0 + start * sample_sec), 1),
            "strong_to_ms": round(1000 * (t0 + end * sample_sec), 1),
            "usual_amplitude": _r(float(np.median(size_now))),
        })
    # Haar detail: the jump between two neighbouring samples compared with the usual one
    jump = np.diff(x)
    usual = float(np.median(np.abs(jump - np.median(jump)))) * 1.4826
    limit = max(8 * usual, 0.02 * float(np.ptp(x)), 1e-12)
    sudden: list[tuple[int, float]] = []
    for i in np.flatnonzero(np.abs(jump) > limit):
        if sudden and (i - sudden[-1][0]) * sample_sec < 10 * sample_sec:
            if abs(jump[i]) > abs(sudden[-1][1]):
                sudden[-1] = (sudden[-1][0], float(jump[i]))
        else:
            sudden.append((int(i), float(jump[i])))
    strongest = sorted(sorted(sudden, key=lambda s: -abs(s[1]))[:8])
    return {
        "bands": found,
        "sudden_changes": [{"ms": round(1000 * (t0 + (i + 1) * sample_sec), 1), "largest_step": _r(step)} for i, step in strongest],
        "highest_hz": _r(0.5 / sample_sec),
    }
