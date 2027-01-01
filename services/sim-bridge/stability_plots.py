"""The plots of a stability study as SVG, drawn for the narrow chat."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from html import escape
from typing import Any

import numpy as np

COLORS = ("#2a78d6", "#eb6834", "#1baf7a", "#4a3aa7")
INK, SOFT, GRID = "#22272e", "#5b6470", "#e3e6ea"
WIDTH, LEFT, RIGHT = 640, 62, 16
Line = tuple[str, Sequence[float], str]


def text(x: float, y: float, words: str, size: int = 13, anchor: str = "middle", color: str = SOFT, more: str = "") -> str:
    return f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" fill="{color}" {more}>{escape(words)}</text>'


def ticks(low: float, high: float, count: int = 5) -> list[float]:
    raw = (high - low) / count
    size = 10 ** math.floor(math.log10(raw))
    step = next(s * size for s in (1, 2, 5, 10) if s * size >= raw)
    return [k * step for k in range(math.ceil(low / step - 1e-9), math.floor(high / step + 1e-9) + 1)]


def legend(lines: Sequence[tuple[str, str, str]], y: float) -> str:
    parts, x = [], float(LEFT)
    for name, color, dash in lines:
        if x > LEFT and x + 28 + 7.2 * len(name) > WIDTH:
            x, y = float(LEFT), y + 20
            parts.append("<!--row-->")
        parts.append(f'<line x1="{x}" x2="{x + 22}" y1="{y - 4}" y2="{y - 4}" stroke="{color}" stroke-width="2.5" stroke-dasharray="{dash}"/>')
        parts.append(text(x + 28, y, name, anchor="start", color=INK))
        x += 44 + 7.2 * len(name)
    return "".join(parts)


def page(title: str, height: float, parts: list[str]) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height:.0f}" width="{WIDTH}" height="{height:.0f}" '
            f'font-family="system-ui, sans-serif"><rect width="100%" height="100%" fill="#fff"/>'
            f'{text(LEFT, 24, title, 16, "start", INK, more="font-weight=" + chr(34) + "600" + chr(34))}{"".join(parts)}</svg>')


def _panel(top: float, height: float, f: Sequence[float], lines: Sequence[Line], unit: str, limits: Sequence[tuple[float, str]] = (),
           span: tuple[float, float] | None = None, bottom: bool = True) -> str:
    """Curves over a logarithmic frequency axis."""
    values = [v for _, y, _ in lines for v in y] + [v for v, _ in limits]
    low, high = span or (min(values), max(values))
    if not span:
        room = 0.06 * max(high - low, 1)
        low, high = low - room, high + room
    a, b = math.log10(f[0]), math.log10(f[-1])

    def sx(v: float) -> float:
        return LEFT + (math.log10(v) - a) / (b - a) * (WIDTH - LEFT - RIGHT)

    def sy(v: float) -> float:
        return top + (high - v) / (high - low) * height

    out = []
    for v in (span and range(int(low), int(high) + 1, 90)) or ticks(low, high):
        out.append(f'<line x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{sy(v):.1f}" y2="{sy(v):.1f}" stroke="{GRID}"/>{text(LEFT - 8, sy(v) + 4, f"{v:g}", anchor="end")}')
    for decade in range(math.floor(a), math.ceil(b)):
        for k in (1, 2, 5):
            v = k * 10.0**decade
            if f[0] * 0.999 <= v <= f[-1] * 1.001:
                out.append(f'<line x1="{sx(v):.1f}" x2="{sx(v):.1f}" y1="{top}" y2="{top + height}" stroke="{GRID}"/>')
                if bottom:
                    out.append(text(sx(v), top + height + 18, f"{v / 1000:g}k" if v >= 1000 else f"{v:g}"))
    if bottom:
        out.append(text((LEFT + WIDTH - RIGHT) / 2, top + height + 37, "Frequency in the dq frame (Hz)"))
    out.append(text(16, top + height / 2, unit, more=f'transform="rotate(-90 16 {top + height / 2:.1f})"'))
    for v, name in limits:
        out.append(f'<line x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{sy(v):.1f}" y2="{sy(v):.1f}" stroke="{INK}" stroke-dasharray="6 4"/>'
                   f'{text(LEFT + 6, sy(v) - 5, name, 12, "start", INK)}')
    for (_, y, dash), color in zip(lines, COLORS, strict=False):
        path = "L".join(f"{sx(x):.1f} {sy(v):.1f}" for x, v in zip(f, y, strict=True))
        out.append(f'<path d="M{path}" fill="none" stroke="{color}" stroke-width="2" stroke-dasharray="{dash}"/>')
    return "".join(out)


def _at(setting: dict[str, Any]) -> str:
    return f"SCR {setting['scr']:g}, load {100 * setting['load']:.0f} %"


def _named(names: Sequence[str]) -> list[tuple[str, str, str]]:
    return [(n, c, "") for n, c in zip(names, COLORS, strict=False)]


def unwound(degrees: Sequence[float]) -> list[float]:
    """The angle without the jumps from 180 to -180, which are the same direction. The high-frequency end, where all
    impedances are inductive, keeps its usual value near 90 degrees."""
    smooth = np.unwrap(np.asarray(degrees, float), period=360)
    return (smooth - 360 * np.round(smooth[-1] / 360)).tolist()


def impedance(c: dict[str, Any], setting: dict[str, Any]) -> str:
    names = ("Grid", "SST, d axis", "SST, q axis")
    size = [(names[0], c["z_grid_db"], ""), (names[1], c["sst_db"][0], ""), (names[2], c["sst_db"][1], "")]
    angle = [(names[0], unwound(c["z_grid_deg"]), ""), (names[1], unwound(c["sst_deg"][0]), ""), (names[2], unwound(c["sst_deg"][1]), "")]
    every = [x for _, line, _ in angle for x in line]
    span = (min(-180, 90 * math.floor(min(every) / 90)), max(180, 90 * math.ceil(max(every) / 90)))
    return page(f"Impedances at the 35 kV connection, {_at(setting)}", 520, [
        legend(_named(names), 48), _panel(62, 210, c["f"], size, "Size (dB ohm)", bottom=False),
        _panel(292, 170, c["f"], angle, "Angle (deg)", span=span)])


def middlebrook(c: dict[str, Any], setting: dict[str, Any]) -> str:
    return page(f"Impedance ratios, {_at(setting)}", 370, [
        legend(_named(("35 kV connection", "800 V bus")), 48),
        _panel(62, 250, c["f"], [("", c["ratio_db"], ""), ("", c["bus_ratio_db"], "")], "Source / load (dB)",
               limits=[(-6.02, "Middlebrook: below 1/2 at every frequency")])])


def _nyquist(title: str, curves: Any, names: Sequence[str]) -> str:
    top, size = 62, 400
    reach = min(3.0, max(1.3, 1.1 * max(abs(v) for axis in curves for line in axis for v in line)))

    def at(re: float, im: float) -> tuple[float, float]:
        return WIDTH / 2 + re / reach * size / 2, top + size / 2 - im / reach * size / 2

    (x0, y0), (x1, y1) = at(-reach, reach), at(reach, -reach)
    out = [legend(_named(names), 48), f'<clipPath id="area"><rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}"/></clipPath>']
    for v in ticks(-reach, reach, 6):
        (x, _), (_, y) = at(v, 0), at(0, v)
        strong = SOFT if abs(v) < 1e-9 else GRID
        out.append(f'<path d="M{x:.1f} {y0}V{y1}M{x0} {y:.1f}H{x1}" stroke="{strong}" stroke-width="1"/>'
                   f'{text(x, y1 + 18, f"{v:g}")}{text(x0 - 8, y + 4, f"{v:g}", anchor="end")}')
    (cx, cy), (mx, my) = at(0, 0), at(-1, 0)
    out.append(f'<circle cx="{cx}" cy="{cy}" r="{size / 2 / reach:.1f}" fill="none" stroke="{SOFT}" stroke-dasharray="4 4" clip-path="url(#area)"/>')
    for re, im, color in zip(*curves, COLORS, strict=False):
        for sign, dash in ((1, ""), (-1, "3 4")):  # the dotted half is for negative frequencies
            points = "L".join("{:.1f} {:.1f}".format(*at(max(-99.0, min(99.0, a)), sign * max(-99.0, min(99.0, b)))) for a, b in zip(re, im, strict=True))
            out.append(f'<path d="M{points}" fill="none" stroke="{color}" stroke-width="2" stroke-dasharray="{dash}" clip-path="url(#area)"/>')
    out.append(f'<path d="M{mx - 6:.1f} {my - 6:.1f}l12 12m0 -12l-12 12" stroke="#c92a2a" stroke-width="3"/>{text(mx, my - 12, "-1", 14, color="#c92a2a")}')
    out.append(text(WIDTH / 2, y1 + 37, "Real part"))
    out.append(text(x0 - 42, top + size / 2, "Imaginary part", more=f'transform="rotate(-90 {x0 - 42:.1f} {top + size / 2})"'))
    return page(title, y1 + 50, out)


def nyquist(c: dict[str, Any], setting: dict[str, Any]) -> str:
    return _nyquist(f"Nyquist curves at the 35 kV connection, {_at(setting)}", c["nyquist"][0], ("Eigenvalue 1 of L = Z Y", "Eigenvalue 2"))


def bus_impedance(c: dict[str, Any], setting: dict[str, Any]) -> str:
    return page(f"Impedances at the 800 V bus, {_at(setting)}", 370, [
        legend(_named(("SST and battery, output", "Racks, input")), 48),
        _panel(62, 250, c["f"], [("", c["z_bus_db"], ""), ("", c["z_rack_db"], "")], "Size (dB milliohm)")])


def bus_nyquist(c: dict[str, Any], setting: dict[str, Any]) -> str:
    return _nyquist(f"Nyquist curve at the 800 V bus, {_at(setting)}", c["nyquist"][1], ("Output / input impedance",))


PLOTS: dict[str, Callable[[dict[str, Any], dict[str, Any]], str]] = {
    "impedance": impedance, "middlebrook": middlebrook, "nyquist": nyquist, "bus_impedance": bus_impedance, "bus_nyquist": bus_nyquist,
}
