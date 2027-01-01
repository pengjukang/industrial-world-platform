"""Plots of the data that is asked for, drawn from the recorded values themselves: live signals of the data center,
signals of SST test cases, values of single machines, and finished coils of the mill."""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

import analysis
import signals as processing
from stability_plots import COLORS, GRID, INK, LEFT, RIGHT, SOFT, WIDTH, legend, page, text, ticks

logger = logging.getLogger("uvicorn.error")
KEPT = 200
MAX_LINES, MAX_PANELS, BUCKETS = 4, 4, 560
VIEWS = Path(__file__).resolve().parents[2] / "apps/studio/src/live/sstViews.json"
try:
    SIGNAL_NAMES: dict[str, list[Any]] = json.loads(VIEWS.read_text("utf-8"))["signals"]
except (OSError, ValueError, KeyError):
    SIGNAL_NAMES = {}
UNITS = {"c": "°C", "mv": "mV", "v": "V", "kv": "kV", "a": "A", "pct": "%", "kw": "kW", "mw": "MW", "kpa": "kPa", "kwh": "kWh", "lpm": "L/min"}
COIL_SIGNALS = {"thickness_mm": ("Thickness", "mm"), "fdt_c": ("F7 exit temperature", "°C"), "ct_c": ("Coiling temperature", "°C")}


class Line(NamedTuple):
    name: str
    unit: str
    x: np.ndarray
    y: np.ndarray
    limits: Sequence[float] = ()


def unit_of(field: str) -> str:
    return UNITS.get(field.rsplit("_", 1)[-1], "")


def named(key: str) -> tuple[str, str]:
    """Name and unit of a signal of a test case."""
    if key in analysis.TEST_SIGNALS:
        return analysis.TEST_SIGNALS[key]
    if key in SIGNAL_NAMES:
        name, unit = SIGNAL_NAMES[key][:2]
        return (f"{'Grid voltage' if key[0] == 'v' else 'Grid current'}, {name.lower()}" if key in analysis.AC_SIGNALS else name), unit
    return key, ""


def thin(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """At most two points per picture column, the lowest and the highest, so that no spike gets lost."""
    if len(x) <= 2 * BUCKETS:
        return x, y
    kept: list[int] = []
    for part in np.array_split(np.arange(len(x)), BUCKETS):
        good = part[np.isfinite(y[part])]
        kept.extend(sorted({int(good[y[good].argmin()]), int(good[y[good].argmax()])}) if len(good) else [int(part[0])])
    return x[kept], y[kept]


def amplitudes(line: Line, sample_sec: float) -> Line:
    """Its spectrum: amplitude by frequency. Mean and trend are taken off first."""
    y = processing.clean(line.y)
    n = np.arange(len(y))
    window = np.hanning(len(y))
    flat = (y - np.polyval(np.polyfit(n, y, 1), n)) * window
    return Line(line.name, line.unit, np.fft.rfftfreq(len(y), sample_sec), np.abs(np.fft.rfft(flat)) * 2 / window.sum())


def draw(title: str, lines: Sequence[Line], x_name: str) -> str:
    """One panel for each unit, above each other on a common axis."""
    units = list(dict.fromkeys(line.unit for line in lines))
    if len(units) > MAX_PANELS or any(sum(line.unit == u for line in lines) > MAX_LINES for u in units):
        raise ValueError(f"Too much for one plot: at most {MAX_LINES} lines of the same unit and {MAX_PANELS} different units")
    if not any(np.isfinite(line.y).any() for line in lines):
        raise ValueError("There are no values to plot in this part")
    left, right = min(float(line.x[0]) for line in lines), max(float(line.x[-1]) for line in lines)
    height, top, out = (300 if len(units) == 1 else 170), 40.0, []

    def sx(v: float) -> float:
        return LEFT + (v - left) / ((right - left) or 1) * (WIDTH - LEFT - RIGHT)

    for unit in units:
        group = [line for line in lines if line.unit == unit]
        values = np.concatenate([line.y[np.isfinite(line.y)] for line in group] + [np.array(line.limits, dtype=float) for line in group])
        low, high = float(values.min()), float(values.max())
        room = 0.06 * (high - low) or max(abs(high) * 0.01, 0.5)
        low, high = low - room, high + room
        out.append(legend([(line.name, color, "") for line, color in zip(group, COLORS, strict=False)], top + 10))
        top += 22 * legend_rows([line.name for line in group])

        def sy(v: float, low: float = low, high: float = high, top: float = top) -> float:
            return top + (high - v) / (high - low) * height

        for v in ticks(low, high, 5 if len(units) == 1 else 4):
            out.append(f'<line x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{sy(v):.1f}" y2="{sy(v):.1f}" stroke="{GRID}"/>{text(LEFT - 8, sy(v) + 4, f"{v:.6g}", anchor="end")}')
        for v in ticks(left, right, 6):
            out.append(f'<line x1="{sx(v):.1f}" x2="{sx(v):.1f}" y1="{top:.1f}" y2="{top + height:.1f}" stroke="{GRID}"/>')
            if unit == units[-1]:
                out.append(text(sx(v), top + height + 18, f"{v:.6g}"))
        if unit:
            out.append(text(14, top + height / 2, unit, more=f'transform="rotate(-90 14 {top + height / 2:.1f})"'))
        for v in sorted({v for line in group for v in line.limits}):
            out.append(f'<line x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{sy(v):.1f}" y2="{sy(v):.1f}" stroke="{INK}" stroke-dasharray="6 4"/>')
        for line, color in zip(group, COLORS, strict=False):
            path, pen = [], "M"
            for x, y in zip(*thin(line.x, line.y), strict=True):
                if not np.isfinite(y):
                    pen = "M"  # a gap in the data stays a gap
                    continue
                path.append(f"{pen}{sx(float(x)):.1f} {sy(float(y)):.1f}")
                pen = "L"
            out.append(f'<path d="{"".join(path)}" fill="none" stroke="{color}" stroke-width="1.8" stroke-linejoin="round"/>')
        top += height + 16
    out.append(text((LEFT + WIDTH - RIGHT) / 2, top + 22, x_name, color=SOFT))
    return page(title, top + 34, out)


def legend_rows(names: Sequence[str]) -> int:
    return legend([(n, "", "") for n in names], 0).count("<!--row-->") + 1


def describe(lines: Sequence[Line]) -> list[dict[str, Any]]:
    found = []
    for line in lines:
        y = line.y[np.isfinite(line.y)]
        if len(y):
            found.append({"line": line.name, "unit": line.unit, **{k: float(f"{v:.5g}") for k, v in
                          (("min", y.min()), ("max", y.max()), ("mean", y.mean()), ("last", y[-1]))}})
    return found


class PlotStore:
    """The latest plots, kept so that the chat can still show them after a restart."""

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder
        self.lock = threading.Lock()
        self.plots: dict[str, str] = {}
        self._count = 0

    def add(self, svg: str) -> str:
        with self.lock:
            self._count += 1
            name = f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{self._count}"
            self.plots[name] = svg
            while len(self.plots) > KEPT:
                del self.plots[next(iter(self.plots))]
        if self.folder:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                (self.folder / f"{name}.svg").write_text(svg, "utf-8")
                for old in sorted(self.folder.glob("*.svg"), key=lambda p: p.stat().st_mtime)[:-KEPT]:
                    old.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("A plot could not be saved: %s", exc)
        return name

    def get(self, name: str) -> str:
        if not re.fullmatch(r"[\d-]+", name):
            raise KeyError(name)
        if name in self.plots:
            return self.plots[name]
        try:
            return (self.folder / f"{name}.svg").read_text("utf-8") if self.folder else self.plots[name]
        except OSError as exc:
            raise KeyError(name) from exc
