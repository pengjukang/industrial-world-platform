"""
Pluggable simulation adapters. This file has the interface and the TCM-5 cold mill plant;
the hot strip mill is in twin.py and runs the models of its HMI.

The TCM-5 plant is a visual demo: smooth formulas tuned to plausible values, not a
physics model. Do not use its numbers as engineering results.

To connect your own Python physics / control / PINN model, subclass SimulationAdapter
(or PlantAdapter, which handles controls, disturbances and faults) and list the
worlds it drives in `world_ids`.
"""

from __future__ import annotations

import asyncio
import math
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, replace
from typing import Any


class SimulationAdapter(ABC):
    name = ""
    world_ids: tuple[str, ...] = ()
    last_frame: dict[str, Any]

    async def wait(self) -> None:
        """Pause until the next frame is due."""
        await asyncio.sleep(0.1)

    @abstractmethod
    def step(self, dt: float) -> dict[str, Any]:
        """Advance simulation by dt seconds and return a telemetry snapshot."""

    @abstractmethod
    def update_controls(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Apply control/setpoint changes."""

    @abstractmethod
    def inject_disturbance(self, delta_mm: float = 0.28, equipment_id: str | None = None) -> dict[str, Any]:
        """Inject a process disturbance or equipment fault."""

    @abstractmethod
    def clear_faults(self) -> None:
        """Clear every injected equipment fault."""

    @abstractmethod
    def reset(self) -> dict[str, Any]:
        """Reset simulation state."""


@dataclass
class PlantControls:
    running: bool = True
    speed_scale: float = 1.0
    target_exit_gauge_mm: float = 0.42
    agc_enabled: bool = True
    furnace_setpoint_c: float = 780.0


class PlantAdapter(SimulationAdapter):
    """Controls, disturbance decay and equipment faults shared by the built-in plants.

    Subclasses implement `_simulate`, which returns a frame for the current time.
    """

    default_controls = PlantControls()

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> dict[str, Any]:
        self.controls = replace(self.default_controls)
        self.time_sec = 0.0
        self.disturbance_pulse = 0.0
        self.faults: set[str] = set()
        return self.step(0.05)

    def update_controls(self, patch: dict[str, Any]) -> dict[str, Any]:
        for key in asdict(self.controls):
            if patch.get(key) is not None:
                setattr(self.controls, key, patch[key])
        return asdict(self.controls)

    def inject_disturbance(self, delta_mm: float = 0.28, equipment_id: str | None = None) -> dict[str, Any]:
        if equipment_id and equipment_id not in self.last_frame["equipment"]:
            known = ", ".join(self.last_frame["equipment"])
            raise ValueError(f"Unknown equipment '{equipment_id}'. Simulated equipment: {known}")
        self.disturbance_pulse = float(delta_mm)
        if equipment_id:
            self.faults.add(equipment_id)
        return {"disturbance_pulse": self.disturbance_pulse, "faults": sorted(self.faults)}

    def clear_faults(self) -> None:
        self.faults.clear()

    def step(self, dt: float) -> dict[str, Any]:
        if self.controls.running:
            self.time_sec += min(dt, 0.2)
            decayed = self.disturbance_pulse * 0.94
            self.disturbance_pulse = decayed if abs(decayed) > 0.002 else 0.0

        frame = self._simulate()
        for equipment_id in sorted(self.faults):
            frame["equipment"][equipment_id]["status"] = "alarm"
            frame["alarms"].append({
                "equipmentId": equipment_id,
                "severity": "alarm",
                "message": f"Injected fault on {equipment_id}",
            })
        self.last_frame = {
            "time_sec": round(self.time_sec, 2),
            "adapter": self.name,
            "world_ids": list(self.world_ids),
            "controls": asdict(self.controls),
            "faults": sorted(self.faults),
            **frame,
        }
        return self.last_frame

    @abstractmethod
    def _simulate(self) -> dict[str, Any]:
        """Return summary, tags, equipment and alarms for `self.time_sec`."""


STAND_FRACTIONS = [0.66, 0.42, 0.26, 0.165, 0.13125]
BASE_TENSIONS = [118.0, 134.0, 148.0, 156.0, 62.0]
# Nominal force and limits per stand, from telemetryBindings in tcm5_plant.world.json.
NOMINAL_FORCES_KN = [12400.0, 13100.0, 13800.0, 14300.0, 11900.0]
TCM_FORCE_WARN_KN = 16200.0
TCM_FORCE_ALARM_KN = 18500.0
BASE_FORCE_KN = 7800.0


def _nominal_reductions(fractions: list[float]) -> list[float]:
    entries = [1.0, *fractions[:-1]]
    return [(h0 - h1) / h0 * 100.0 for h0, h1 in zip(entries, fractions)]


# Extra force per percent of reduction that puts each stand at its nominal force.
FORCE_PER_REDUCTION_PCT = [
    (nominal - BASE_FORCE_KN) / reduction
    for nominal, reduction in zip(NOMINAL_FORCES_KN, _nominal_reductions(STAND_FRACTIONS))
]


class Tcm5PlantAdapter(PlantAdapter):
    """Demo telemetry for worlds/tcm5_plant.world.json."""

    name = "tcm5"
    world_ids = ("tcm5_plant",)

    def _simulate(self) -> dict[str, Any]:
        t = self.time_sec
        base_entry = 3.2
        skid = math.sin(t * 0.9) * 0.035 + math.sin(t * 2.3) * 0.015
        entry_gauge = max(2.4, base_entry + skid + self.disturbance_pulse)
        target_exit = float(self.controls.target_exit_gauge_mm)
        base_exit_speed = 16.0 * float(self.controls.speed_scale)
        mass_flow = target_exit * base_exit_speed
        agc_resid = 0.11 if self.controls.agc_enabled else 0.78
        err_ratio = (entry_gauge - base_entry) / base_entry

        tags: dict[str, float] = {}
        equipment_state: dict[str, dict[str, Any]] = {}
        alarms: list[dict[str, str]] = []

        prev_gauge = entry_gauge
        total_power_kw = 0.0

        for i in range(5):
            stand_id = f"stand_{i + 1}"
            scale_target = target_exit / (base_entry * STAND_FRACTIONS[4])
            nom_exit = (
                target_exit
                if i == 4
                else max(target_exit * 1.06, base_entry * STAND_FRACTIONS[i] * (0.45 + 0.55 * scale_target))
            )
            atten = math.pow(agc_resid, (i + 1) / 5.0)
            exit_gauge = max(0.2, nom_exit * (1.0 + err_ratio * atten) + math.sin(t * (3.1 + i * 1.3) + i) * 0.0025)
            reduction = max(2.0, ((prev_gauge - exit_gauge) / prev_gauge) * 100.0)
            speed_ms = mass_flow / exit_gauge
            rpm = (speed_ms / (2.0 * math.pi * 0.225)) * 60.0
            force_kn = (
                (BASE_FORCE_KN + reduction * FORCE_PER_REDUCTION_PCT[i]) * (0.85 + 0.15 * self.controls.speed_scale)
                + math.sin(t * 4.2 + i * 1.7) * 180.0
                + abs(self.disturbance_pulse) * 4200.0
            )
            tension_mpa = max(
                25.0,
                BASE_TENSIONS[i]
                + math.sin(t * (1.8 + i * 0.6)) * 4.5
                + self.disturbance_pulse * (18.0 if self.controls.agc_enabled else 65.0),
            )
            power_kw = (force_kn * 0.0115 * (reduction / 28.0) * speed_ms) / 1.15
            temp_c = 48.0 + i * 24.0 + (reduction - 20.0) * 0.6 + self.controls.speed_scale * 8.0
            total_power_kw += power_kw

            status = "nominal"
            if force_kn > TCM_FORCE_ALARM_KN or tension_mpa > 185:
                status = "alarm"
                alarms.append({
                    "equipmentId": stand_id,
                    "severity": "alarm",
                    "message": f"Stand S{i+1} overload ({force_kn:.0f} kN, {tension_mpa:.0f} MPa)",
                })
            elif force_kn > TCM_FORCE_WARN_KN or tension_mpa > 168:
                status = "warning"

            tags[f"tcm5.s{i+1}.force"] = round(force_kn, 1)
            tags[f"tcm5.s{i+1}.speed"] = round(speed_ms, 2)
            tags[f"tcm5.s{i+1}.tension"] = round(tension_mpa, 1)
            tags[f"tcm5.s{i+1}.temp"] = round(temp_c, 1)

            equipment_state[stand_id] = {
                "status": status,
                "force_kn": round(force_kn, 1),
                "exit_gauge_mm": round(exit_gauge, 3),
                "speed_ms": round(speed_ms, 2),
                "rpm": round(rpm, 1),
                "tension_mpa": round(tension_mpa, 1),
                "temp_c": round(temp_c, 1),
                "power_kw": round(power_kw, 1),
            }
            prev_gauge = exit_gauge

        # Bay 2: Annealing Furnace, Conveyor, Coolant Tank, SST Cabinets
        furnace_temp = self.controls.furnace_setpoint_c + math.sin(t * 0.6) * 8.5 + (65.0 if "furnace_1" in self.faults else 0.0)
        furnace_status = "alarm" if furnace_temp > 870 else ("warning" if furnace_temp > 835 else "nominal")
        if furnace_status == "alarm":
            alarms.append({
                "equipmentId": "furnace_1",
                "severity": "alarm",
                "message": f"Annealing furnace over-temperature ({furnace_temp:.1f} °C)",
            })
        tags["anneal.f1.temp"] = round(furnace_temp, 1)
        equipment_state["furnace_1"] = {"status": furnace_status, "temp_c": round(furnace_temp, 1)}
        equipment_state["conv_1"] = {"status": "nominal", "speed_ms": round(2.4 * self.controls.speed_scale, 2)}
        equipment_state["tank_coolant"] = {"status": "nominal", "temp_c": round(41.5 + math.sin(t * 0.3) * 1.2, 1)}
        equipment_state["sst_cabinet_1"] = {"status": "nominal", "power_kw": round(total_power_kw * 0.52, 1), "temp_c": 46.0}
        equipment_state["sst_cabinet_2"] = {"status": "nominal", "power_kw": round(total_power_kw * 0.48, 1), "temp_c": 45.2}

        exit_err_um = (prev_gauge - target_exit) * 1000.0
        return {
            "summary": {
                "entry_gauge_mm": round(entry_gauge, 3),
                "exit_gauge_mm": round(prev_gauge, 3),
                "exit_gauge_error_um": round(exit_err_um, 1),
                "line_speed_ms": round(equipment_state["stand_5"]["speed_ms"], 2),
                "total_power_mw": round(total_power_kw / 1000.0, 2),
                "furnace_temp_c": round(furnace_temp, 1),
            },
            "tags": tags,
            "equipment": equipment_state,
            "alarms": alarms,
        }
