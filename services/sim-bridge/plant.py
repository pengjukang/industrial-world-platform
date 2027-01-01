"""
The plant view of the hot strip mill: telemetry from real signals instead of the simulation.

What the plant does not measure stays empty; it is never filled in from the simulation. Two
things are worked out and marked as such: where the strip is, from the "metal in" signals and
the speeds, and the thickness between F1 and F6, from the thickness after F7 and the speeds.
"""

from __future__ import annotations

import asyncio
import math
import time
from pathlib import Path
from typing import Any

from adapter import SimulationAdapter
from coils import CoilHistory, summarize_plant
from plant_client import ZONES, PlantConfig, PlantReader, load_config
from plant_coils import CoilRecorder
from twin import LAYOUTS, STALE_AFTER_SEC, build_frame

READ_ONLY = "This is the real plant, which can only be viewed. Switch to Simulation first"
# The 3D line is drawn for these lengths; positions are scaled to them.
MODEL_SPACING_M = 5.5
MODEL_RUNOUT_M = 120.0


def _rounded(value: float | None, digits: int = 1) -> float | None:
    return None if value is None else round(value, digits)


class StripTracker:
    """Estimates where the steel is. Every "metal in" signal corrects the estimate."""

    def __init__(self, geometry: dict[str, float]) -> None:
        self.geometry = geometry
        self.reset()

    def reset(self) -> None:
        self.head: float | None = None  # metres after F1
        self.tail = 0.0
        self.rot_head: float | None = None  # metres on the cooling line, one stand spacing after F7
        self.rot_tail = 0.0
        self.f7_was_in = False
        self.coiling_was_on = False
        self.pass_no: float | None = None
        self.pass_travel = 0.0
        self.pass_done = False
        self.rolled_m2 = 0.0  # length times thickness, which rolling does not change
        self.in_mill: list[bool] = [False] * 7
        self.rolling_speed = [0.0] * 7  # of each stand while it last held metal

    def update(self, v: dict[str, Any], dt: float) -> None:
        self._rougher(v, dt)
        self._finishing(v, dt)
        self._runout(v, dt)

    def slab_m2(self, v: dict[str, Any]) -> float | None:
        thickness = v.get("order.slab_thickness")
        return self.geometry["slab_length_m"] * thickness / 1000 if thickness else None

    def bar_length(self, v: dict[str, Any]) -> float | None:
        slab, thickness = self.slab_m2(v), v.get("rougher.thickness")
        return slab / (thickness / 1000) if slab and thickness and thickness > 0 else None

    def _rougher(self, v: dict[str, Any], dt: float) -> None:
        if v.get("rougher.pass") != self.pass_no:
            self.pass_no, self.pass_travel, self.pass_done = v.get("rougher.pass"), 0.0, False
        if v.get("rougher.metal_in"):
            self.pass_travel += abs(v.get("rougher.speed") or 0) * dt
        elif self.pass_travel:
            self.pass_done = True

    def rougher_position(self, v: dict[str, Any], length: float | None) -> float:
        """0 is the furnace side and 1 the coilbox side of the roughing mill."""
        done = 1.0 if self.pass_done else min(1.0, self.pass_travel / length) if length else 0.5
        # Half the travel in the 3D view, where long bars are drawn shortened.
        reach = 0.125 + 0.2125 * min(1.0, max(0.0, ((length or 10) - 10) / 61))
        forward = (v.get("rougher.speed") or 0) >= 0
        return 0.5 + (2 * done - 1) * reach * (1 if forward else -1)

    def _finishing(self, v: dict[str, Any], dt: float) -> None:
        signals = [v.get(f"f{i}.metal_in") for i in range(1, 8)]
        on = [i for i, s in enumerate(signals) if s]
        if not on:
            self.head, self.tail, self.rolled_m2, self.in_mill = None, 0.0, 0.0, [False] * 7
            return
        first, last = on[0], on[-1]
        # A stand without a signal has metal when the stands on both sides of it do.
        self.in_mill = [first <= i <= last if s is None else bool(s) for i, s in enumerate(signals)]
        spacing = self.geometry["stand_spacing_m"]
        speed = lambda i: abs(v.get(f"f{i + 1}.speed") or 0)  # noqa: E731
        for i in range(7):
            if self.in_mill[i]:
                self.rolling_speed[i] = speed(i)
        # The head is between the last stand that has metal and the next one.
        moved = (self.head or 0.0) + speed(last) * dt
        self.head = min(max(moved, last * spacing), (last + 1) * spacing)
        if first == 0:
            self.tail = 0.0
        else:
            # The tail still moves as fast as the stand it left was rolling; that stand may stop now.
            self.tail = min(max(self.tail + self.rolling_speed[first - 1] * dt, (first - 1) * spacing), first * spacing)
        thickness = v.get("finishing.thickness")
        if self.in_mill[6] and thickness:
            self.rolled_m2 += speed(6) * dt * thickness / 1000

    def _runout(self, v: dict[str, Any], dt: float) -> None:
        length, after_f7 = self.geometry["runout_length_m"], -self.geometry["stand_spacing_m"]
        in_f7, coiling = self.in_mill[6], bool(v.get("coiler.coiling"))
        if in_f7 and not self.f7_was_in:
            self.rot_head = self.rot_tail = after_f7
        elif self.rot_head is not None:
            speed = abs((v.get("f7.speed") if in_f7 else v.get("coiler.speed") or v.get("f7.speed")) or 0)
            self.rot_head = min(length, self.rot_head + speed * dt)
            if not in_f7:
                self.rot_tail = min(length, self.rot_tail + speed * dt)
        if coiling:
            if self.rot_head is None:  # joined after the tail had left F7
                self.rot_tail = 0.0
            self.rot_head = length
        elif self.coiling_was_on and not in_f7:
            self.rot_head = None
        elif self.rot_head is not None and self.rot_tail >= length:
            self.rot_head = None
        self.f7_was_in, self.coiling_was_on = in_f7, coiling


def snapshot(v: dict[str, Any], tracker: StripTracker, geometry: dict[str, float]) -> dict[str, Any]:
    """The signals in the form the simulation publishes, with None where nothing is known."""

    def measured(tag: str, digits: int = 1, unless_off: bool | None = True) -> float | None:
        """A sensor's value, or None while there is no steel for it to measure."""
        return None if unless_off is False else _rounded(v.get(tag), digits)

    metal = [v.get(f"f{i}.metal_in") for i in range(1, 8)]
    in_f7, coiling = metal[6], v.get("coiler.coiling")
    exit_mm = measured("finishing.thickness", 4, in_f7)
    speeds = [v.get(f"f{i}.speed") for i in range(1, 8)]

    def exit_thickness(i: int) -> float | None:
        # The same amount of steel passes every stand: thickness times speed is constant.
        if i == 6:
            return exit_mm
        if not (tracker.in_mill[i] and tracker.in_mill[6] and exit_mm and speeds[6] and speeds[i]):
            return None
        return round(exit_mm * abs(speeds[6] / speeds[i]), 3)

    exits = [exit_thickness(i) for i in range(7)]
    fdt = measured("finishing.temp", 1, in_f7)
    ct = measured("runout.temp", 1, coiling)
    coil = v.get("order.coil")

    rougher = None
    if v.get("rougher.metal_in") or (v.get("rougher.pass") or 0) > 0:
        length = tracker.bar_length(v)
        rougher = {
            "slab": None,
            "pass": _rounded(v.get("rougher.pass"), 0),
            "passes": None,
            "forward": (v.get("rougher.speed") or 0) >= 0,
            "position": round(tracker.rougher_position(v, length), 4),
            "thickness_mm": measured("rougher.thickness"),
            "length_m": _rounded(length, 2),
            "temp_c": measured("rougher.temp"),
            "force_mn": measured("rougher.force", 2),
            "speed_ms": None if v.get("rougher.speed") is None else round(abs(v["rougher.speed"]), 2),
        }

    coilbox = None
    if v.get("coilbox.occupied"):
        slab = tracker.slab_m2(v)
        uncoiled = min(1.0, tracker.rolled_m2 / slab) if slab else 0.0
        eye = 0.5  # metres; bars are wound without a mandrel
        coilbox = {
            "slab": None,
            "state": "uncoiling" if metal[0] else "holding",
            "diameter_mm": round(1000 * math.sqrt(eye**2 + 4 * slab * (1 - uncoiled) / math.pi)) if slab else None,
            # The bar reaches F1 as soon as F1 rolls it.
            "uncoiled": 1.0 if metal[0] else 0.0,
            "temp_c": measured("coilbox.temp"),
        }

    rolling = tracker.head is not None
    phase = "idle" if not rolling else "threading" if not tracker.in_mill[6] else \
        "tail out" if not tracker.in_mill[0] else "rolling"
    to_model = MODEL_SPACING_M / geometry["stand_spacing_m"]
    to_runout = MODEL_RUNOUT_M / geometry["runout_length_m"]
    head = None if tracker.rot_head is None or tracker.rot_head < 0 else tracker.rot_head * to_runout
    tail = None if head is None else tracker.rot_tail * to_runout

    def bank(i: int) -> dict[str, Any]:
        start = i * MODEL_RUNOUT_M / 12
        return {
            "strip": head is not None and head > start and tail < start + MODEL_RUNOUT_M / 12,
            "flow_pct": measured(f"runout.bank{i + 1}.flow"),
            "temp_c": None,
        }

    running = v.get("line.running")
    return {
        "time": 0,
        "state": "idle" if running is False else "running",
        "paused": False,
        "speed": None,
        "agc": None,
        "product": {
            "grade": v.get("order.grade"),
            "slab_mm": measured("order.slab_thickness"),
            "thickness_mm": measured("order.thickness", 3),
            "width_mm": measured("order.width"),
            "fdt_target_c": measured("order.fdt_target"),
            "ct_target_c": measured("order.ct_target"),
        },
        "production": None,
        "furnace": {
            "capacity": None,
            "zones": {z: {"actual_c": measured(f"furnace.{z}.temp"), "setpoint_c": measured(f"furnace.{z}.setpoint")}
                      for z in ZONES},
            "slabs": [],
        },
        # Only the water is known here, not where the bar is or how hot it is.
        **{stage: {"slab": None, "position": None, "temp_c": None} if v.get(tag) else None
           for stage, tag in (("descaler", "descaler.spray"), ("bar_descaler", "scale_breaker.spray"))},
        "rougher": rougher,
        "rougher_idle": {
            "speed_ms": measured("rougher.speed", 2),
            "force_kn": None if v.get("rougher.force") is None else round(v["rougher.force"] * 1000),
        },
        "coilbox": coilbox,
        "finishing": {
            "slab": coil if rolling else None,
            "phase": phase,
            "head_m": None if not rolling else round(tracker.head * to_model, 2),
            # Before F1 the strip is only known to reach back to the coilbox while F1 has metal.
            "tail_m": None if not rolling else -1.0 if tracker.in_mill[0] else round(tracker.tail * to_model, 2),
            "entry_length_m": 1.0 if rolling else None,
            "strip_length_m": None,
            "stand_spacing_m": MODEL_SPACING_M,
            "entry_c": measured("finishing.entry_temp", 1, metal[0]),
            "fdt_c": fdt,
            "stands": [{
                "active": tracker.in_mill[i],
                "force_mn": measured(f"f{i + 1}.force", 2),
                "max_force_mn": None,
                "entry_mm": exits[i - 1] if i else None,
                "exit_mm": exits[i],
                "exit_c": fdt if i == 6 else None,
                "speed_ms": measured(f"f{i + 1}.speed", 2),
                "roll_mm": None,
                "power_mw": measured(f"f{i + 1}.power", 3),
            } for i in range(7)],
            "loopers": [{
                "angle_deg": measured(f"looper{i}.angle"),
                "tension_mpa": measured(f"looper{i}.tension", 1, metal[i]),
            } for i in range(1, 7)],
            "spray_pct": [],
        },
        "runout": {
            "slab": coil if head is not None else None,
            "head_m": _rounded(head, 2),
            "tail_m": _rounded(tail, 2),
            "length_m": MODEL_RUNOUT_M,
            "entry_c": fdt,
            "ct_c": ct,
            "speed_ms": None if in_f7 is None and coiling is None and head is None
            else 0 if head is None else measured("f7.speed" if tracker.in_mill[6] else "coiler.speed", 2),
            "banks": [bank(i) for i in range(12)],
        },
        "coiler": {
            "slab": coil if coiling else None,
            "progress": None,
            "diameter_mm": measured("coiler.diameter", 1, coiling) if coiling else None,
            "mandrel_mm": geometry["mandrel_mm"],
            "temp_c": ct,
            "tension_mpa": measured("coiler.tension", 1, coiling),
            "speed_ms": measured("coiler.speed", 2),
            "weight_t": None,
        },
        "alarms": [],
    }


def plant_coils(folder: Path | None = None) -> dict[str, CoilHistory]:
    """Coils made of signals. Those of a simulated PLC must never mix with the real plant's."""
    return {
        source: CoilHistory(folder / f"{source}_coils.jsonl" if folder else None, summarize_plant)
        for source in ("plant", "simulated_plc")
    }


class PlantAdapter(SimulationAdapter):
    """Shows the real mill in the hot strip mill worlds. It has no way to control anything."""

    name = "plant"
    world_ids = tuple(LAYOUTS)

    def __init__(self, config: PlantConfig, coils: dict[str, CoilHistory] | None = None) -> None:
        self.config = config
        self.world_id = self.world_ids[0]
        self.reader = PlantReader(config, self._received)
        self.tracker = StripTracker(config.geometry)
        self.recorder = CoilRecorder(config.geometry)
        self.coils = coils or plant_coils()
        self.values: dict[str, Any] = {}
        self.missing: dict[str, str] = {}
        self.started = time.monotonic()
        self.read_at: float | None = None
        self._changed = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.last_frame = self.step(0)

    @classmethod
    def from_file(cls, path: Path, coils: dict[str, CoilHistory] | None = None) -> PlantAdapter:
        return cls(load_config(path), coils)

    @property
    def coil_source(self) -> str:
        return "simulated_plc" if self.reader.simulated else "plant"

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self.reader.run())

    async def stop(self) -> None:
        if self._task:
            # The OPC UA library can swallow a cancellation while it connects, and the reader would go on.
            while not self._task.done():
                self._task.cancel()
                await asyncio.wait({self._task}, timeout=0.5)
            self._task = None

    def _received(self, values: dict[str, Any], missing: dict[str, str]) -> None:
        now = time.monotonic()
        if self.read_at is None or now - self.read_at > STALE_AFTER_SEC:
            self.tracker.reset()  # the steel has moved on unseen
            self.recorder.reset()
            dt = 0.0
        else:
            dt = now - self.read_at
        self.values, self.missing, self.read_at = values, missing, now
        self.tracker.update(values, dt)
        if coil := self.recorder.update(values, dt):
            self.coils[self.coil_source].add(
                {**coil, "source": self.coil_source, "limits": self.config.coil_limits}
            )
        self._changed.set()

    async def wait(self) -> None:
        try:
            await asyncio.wait_for(self._changed.wait(), 0.5)
        except TimeoutError:
            pass
        self._changed.clear()

    def step(self, dt: float) -> dict[str, Any]:
        base = {
            "adapter": self.name,
            "world_ids": list(self.world_ids),
            "live_source": "plant",
            "simulated_plc": self.reader.simulated,
            "latest_coil": self.coils[self.coil_source].latest,
        }
        if self.read_at is None or time.monotonic() - self.read_at > STALE_AFTER_SEC:
            waiting = self.reader.problem or (
                "Connecting to the plant…" if self.read_at is None else "No plant data: the server stopped answering"
            )
            self.last_frame = {**base, "waiting": waiting}
            return self.last_frame

        snap = snapshot(self.values, self.tracker, self.config.geometry)
        frame = build_frame(snap, self.world_id)
        del frame["controls"]["agc_enabled"], frame["controls"]["sim_speed"]
        for live in frame["equipment"].values():
            live["status"] = "nominal"
        self.last_frame = {
            **base,
            "faults": [],
            **frame,
            "time_sec": round(self.read_at - self.started, 2),
            "signals": {
                "good": len(self.config.signals) - len(self.missing),
                "total": len(self.config.signals),
                "missing": self.missing,
            },
        }
        return self.last_frame

    def update_controls(self, patch: dict[str, Any]) -> dict[str, Any]:
        raise ValueError(READ_ONLY)

    def inject_disturbance(self, delta_mm: float = 0.28, equipment_id: str | None = None) -> dict[str, Any]:
        raise ValueError(READ_ONLY)

    def clear_faults(self) -> None:
        raise ValueError(READ_ONLY)

    def reset(self) -> dict[str, Any]:
        raise ValueError(READ_ONLY)
