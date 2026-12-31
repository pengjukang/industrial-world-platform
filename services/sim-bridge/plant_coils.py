"""
Coils of the real mill, put together from its signals while Plant is shown.

The plant only reports what its sensors read now. Where on the strip a reading belongs is worked
out from the speed: after F7 for the thickness and exit temperature, at the coiler for the coiling
temperature. A coil is only recorded when it was followed from its head entering F7 to the end of
coiling. What the plant does not measure stays empty.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

# A "metal in" or "coiling" signal that drops out for less than this has only flickered.
FLICKER_SEC = 2.0
MIN_SPACING_M = 2

Readings = list[tuple[float, float]]  # metres from the head, and the value there


class Strip:
    def __init__(self) -> None:
        self.order: dict[str, Any] = {}
        self.length = 0.0  # what has left F7
        self.beyond = 0.0  # how far the tail has moved since
        self.gone_sec = 0.0  # since the tail left F7
        self.in_f7 = True
        self.speed = 0.0
        self.coiled: float | None = None  # metres on the coiler, None before it starts
        self.idle_sec = 0.0  # since the coiler stopped coiling
        self.steps: list[float] = []  # metres between two reads
        self.readings: dict[str, Readings] = {"thickness_mm": [], "fdt_c": [], "ct_c": []}

    def read(self, name: str, at: float, value: float | None) -> None:
        if value is not None and value > 0:  # idle sensors read 0
            self.readings[name].append((at, value))


class CoilRecorder:
    def __init__(self, geometry: dict[str, float]) -> None:
        self.geometry = geometry
        self.reset()

    def reset(self) -> None:
        """Forget the strips in the line, because part of them passed unseen."""
        self.strips: list[Strip] = []  # oldest first
        # None until it is known whether a strip was already there.
        self.f7_was_in: bool | None = None
        self.coiling_was_on: bool | None = None

    def update(self, v: dict[str, Any], dt: float) -> dict[str, Any] | None:
        """Take in the latest signals. Returns a coil when one is finished."""
        # A signal that is missing for a moment keeps its last value.
        in_f7, coiling = (
            before if now is None else now
            for now, before in ((v.get("f7.metal_in"), self.f7_was_in), (v.get("coiler.coiling"), self.coiling_was_on))
        )
        for strip in self.strips:
            self._move(strip, v, dt, bool(in_f7) and strip is self.strips[-1])
        if in_f7 and self.f7_was_in is False:
            self._enter()
        self.f7_was_in = in_f7
        newest = self.strips[-1] if self.strips else None
        if newest and newest.in_f7:
            for name in ("coil", "grade", "width", "thickness", "fdt_target", "ct_target"):
                if newest.order.get(name) is None:
                    newest.order[name] = v.get(f"order.{name}")
            newest.read("thickness_mm", newest.length, v.get("finishing.thickness"))
            newest.read("fdt_c", newest.length, v.get("finishing.temp"))
        return self._coil(v, dt, coiling)

    def _enter(self) -> None:
        last = self.strips[-1] if self.strips else None
        if last and last.gone_sec < FLICKER_SEC:
            last.length += last.beyond
            last.beyond, last.gone_sec, last.in_f7 = 0.0, 0.0, True
        else:
            # At most three can be between F7 and the coiler; without a coiling signal none would leave.
            self.strips = [*self.strips[-2:], Strip()]

    def _move(self, strip: Strip, v: dict[str, Any], dt: float, in_f7: bool) -> None:
        by_f7 = strip.in_f7
        speed = v.get("f7.speed") if by_f7 else v.get("coiler.speed") or v.get("f7.speed")
        strip.speed = strip.speed if speed is None else abs(speed)
        moved = strip.speed * dt
        if by_f7:
            strip.length += moved
            strip.steps.append(moved)
            strip.in_f7 = in_f7
        else:
            strip.beyond += moved
            strip.gone_sec += dt
        if strip.coiled is not None:
            strip.coiled += moved

    def _coil(self, v: dict[str, Any], dt: float, coiling: bool | None) -> dict[str, Any] | None:
        strip = next((s for s in self.strips if s.coiled is not None), None)
        if coiling and self.coiling_was_on is False and strip is None:
            # The coiler takes the newest strip that can have reached it. Older ones never will.
            reached = [s for s in self.strips if s.length + s.beyond > self.geometry["runout_length_m"] / 2]
            if reached:
                strip = reached[-1]
                strip.coiled = 0.0
                del self.strips[:self.strips.index(strip)]
        self.coiling_was_on = coiling
        if strip is None:
            return None
        if coiling:
            strip.idle_sec = 0.0
            strip.read("ct_c", strip.coiled, v.get("runout.temp"))
            return None
        strip.idle_sec += dt
        if strip.in_f7 or strip.gone_sec < FLICKER_SEC or strip.idle_sec < FLICKER_SEC:
            return None
        self.strips.remove(strip)
        return finished(strip) if strip.length > 0 else None


def finished(strip: Strip) -> dict[str, Any]:
    # Wide enough for a reading in each interval at full speed, so that the lines have no holes.
    steps = sorted(strip.steps)
    spacing = max(MIN_SPACING_M, math.ceil(1.2 * steps[int(0.95 * (len(steps) - 1))]))
    count = int(strip.length / spacing) + 1

    def along(readings: Readings, digits: int) -> list[float | None]:
        intervals: list[list[float]] = [[] for _ in range(count)]
        for at, value in readings:
            if at <= strip.length:
                intervals[min(count - 1, round(at / spacing))].append(value)
        return [round(sum(i) / len(i), digits) if i else None for i in intervals]

    order = strip.order
    return {
        "coil": order.get("coil"),
        "finished_at": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "grade": order.get("grade"),
        "width_mm": order.get("width") or None,
        "length_m": round(strip.length, 1),
        "weight_t": None,
        "targets": {
            "thickness_mm": order.get("thickness") or None,
            "fdt_c": order.get("fdt_target") or None,
            "ct_c": order.get("ct_target") or None,
        },
        "spacing_m": spacing,
        "profile": {name: along(r, 4 if name == "thickness_mm" else 1) for name, r in strip.readings.items()},
    }
