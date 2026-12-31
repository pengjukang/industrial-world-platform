"""
Pluggable simulation adapters: a TCM-5 cold mill plant and an electrical steel hot strip mill.

Both built-in adapters are visual demos: smooth formulas tuned to plausible values,
not a physics model. Do not use their numbers as engineering results.

To connect your own Python physics / control / PINN model, subclass SimulationAdapter
(or PlantAdapter, which handles controls, disturbances and faults) and list the
worlds it drives in `world_ids`.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, replace
from typing import Any


class SimulationAdapter(ABC):
    name = ""
    world_ids: tuple[str, ...] = ()
    last_frame: dict[str, Any]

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


# Electrical Steel Hot Strip Mill v3.1 Adapter (matches hot_strip_mill_sim_v3_MVP11.html)
# 3-zone Reheating Furnace -> 5-pass Reversing Rougher -> Crop Shear ->
# 7 Finishing Stands (F1-F7) + 6 ISC Cooling Zones (FDT target 880°C) ->
# 120m ROT Laminar Cooling (15 banks, CT target 580°C) -> Downcoiler
ES_STAND_GAUGES_MM = [24.0, 15.2, 9.8, 6.4, 4.3, 3.0, 2.3]
# Maximum roll force per stand F1-F7, from FM_Config.stands in hot_strip_mill_sim_v3_MVP11.html.
ES_MAX_FORCES_KN = [35000.0, 35000.0, 32000.0, 32000.0, 30000.0, 30000.0, 28000.0]
ES_FORCE_WARN_RATIO = 0.9
ES_BASE_TEMPS_C = [1020.0, 990.0, 965.0, 940.0, 916.0, 896.0, 880.0]


class ElectricalSteelHsmAdapter(PlantAdapter):
    """Demo telemetry for the electrical steel hot strip mill worlds."""

    name = "es_hsm_v31"
    world_ids = ("es_hsm_v31", "hsm_hot_strip_mill")
    default_controls = PlantControls(target_exit_gauge_mm=2.30, furnace_setpoint_c=1215.0)
    grade = "50W800"
    fdt_target_c = 880.0
    ct_target_c = 580.0

    def _simulate(self) -> dict[str, Any]:
        t = self.time_sec
        furnace_temp = self.controls.furnace_setpoint_c + math.sin(t * 0.4) * 6.0
        rougher_exit_temp = furnace_temp - 158.0 + math.sin(t * 0.7) * 4.5
        entry_bar_mm = 38.0 + math.sin(t * 0.8) * 0.35 + self.disturbance_pulse * 4.5
        target_exit = float(self.controls.target_exit_gauge_mm)
        exit_speed_ms = 11.8 * float(self.controls.speed_scale)
        mass_flow = target_exit * exit_speed_ms

        agc_resid = 0.09 if self.controls.agc_enabled else 0.72
        err_ratio = (entry_bar_mm - 38.0) / 38.0

        tags: dict[str, float] = {
            "hsm.furnace.temp": round(furnace_temp, 1),
            "hsm.rougher.temp": round(rougher_exit_temp, 1),
        }
        equipment_state: dict[str, dict[str, Any]] = {
            "hsm_furnace_1": {"status": "nominal", "temp_c": round(furnace_temp, 1)},
            "hsm_rougher_rm": {"status": "nominal", "temp_c": round(rougher_exit_temp, 1), "force_kn": 18200.0},
            "hsm_crop_shear": {"status": "nominal", "temp_c": round(rougher_exit_temp - 18.0, 1)},
        }
        alarms: list[dict[str, str]] = []

        prev_gauge = entry_bar_mm
        total_power_kw = 0.0
        scale_to_target = target_exit / ES_STAND_GAUGES_MM[-1]

        for i in range(7):
            fid = f"hsm_f{i + 1}"
            nom_g = target_exit if i == 6 else ES_STAND_GAUGES_MM[i] * (0.4 + 0.6 * scale_to_target)
            atten = math.pow(agc_resid, (i + 1) / 7.0)
            exit_g = max(1.2, nom_g * (1.0 + err_ratio * atten) + math.sin(t * (2.6 + i) + i) * 0.004)
            reduction = max(8.0, ((prev_gauge - exit_g) / prev_gauge) * 100.0)
            speed_ms = mass_flow / exit_g
            rpm = (speed_ms / (2.0 * math.pi * 0.34)) * 60.0

            # Cascaded ISC zone FDT control (when AGC/ISC active, holds FDT within ±5°C of 880°C)
            isc_correction = -self.disturbance_pulse * (4.0 if self.controls.agc_enabled else 42.0)
            temp_c = ES_BASE_TEMPS_C[i] + math.sin(t * (1.2 + i * 0.4)) * 2.4 + isc_correction
            force_kn = (
                (9200.0 + reduction * 285.0 * (1.0 + i * 0.09)) * (0.88 + 0.12 * self.controls.speed_scale)
                + math.sin(t * 3.5 + i) * 190.0
                + abs(self.disturbance_pulse) * 4800.0
            )
            tension_mpa = 22.0 + i * 3.5 + math.sin(t * 1.6 + i) * 1.8
            power_kw = (force_kn * 0.012 * (reduction / 30.0) * speed_ms) / 1.1
            total_power_kw += power_kw

            status = "nominal"
            if force_kn > ES_MAX_FORCES_KN[i]:
                status = "alarm"
                alarms.append({
                    "equipmentId": fid,
                    "severity": "alarm",
                    "message": f"Finishing Stand F{i+1} overload ({force_kn:.0f} kN)",
                })
            elif force_kn > ES_MAX_FORCES_KN[i] * ES_FORCE_WARN_RATIO:
                status = "warning"

            tags[f"hsm.f{i+1}.force"] = round(force_kn, 1)
            tags[f"hsm.f{i+1}.temp"] = round(temp_c, 1)
            equipment_state[fid] = {
                "status": status,
                "force_kn": round(force_kn, 1),
                "exit_gauge_mm": round(exit_g, 3),
                "speed_ms": round(speed_ms, 2),
                "rpm": round(rpm, 1),
                "tension_mpa": round(tension_mpa, 1),
                "temp_c": round(temp_c, 1),
                "power_kw": round(power_kw, 1),
            }
            prev_gauge = exit_g

        fdt_c = equipment_state["hsm_f7"]["temp_c"]
        # 120m ROT 15-bank laminar cooling (3 visual banks: 780°C -> 680°C -> 580°C CT)
        ct_c = self.ct_target_c + (fdt_c - self.fdt_target_c) * 0.35 + math.sin(t * 0.9) * 3.5
        equipment_state["hsm_rot_bank_1"] = {"status": "nominal", "temp_c": round((fdt_c + ct_c) * 0.56, 1)}
        equipment_state["hsm_rot_bank_2"] = {"status": "nominal", "temp_c": round((fdt_c + ct_c) * 0.49, 1)}
        equipment_state["hsm_rot_bank_3"] = {"status": "nominal", "temp_c": round(ct_c + 22.0, 1)}
        equipment_state["hsm_coiler_1"] = {"status": "nominal", "temp_c": round(ct_c, 1), "speed_ms": round(exit_speed_ms, 2)}
        equipment_state["hsm_coiler_2"] = {"status": "nominal", "temp_c": round(ct_c, 1), "speed_ms": round(exit_speed_ms, 2)}
        tags["hsm.fdt"] = round(fdt_c, 1)
        tags["hsm.ct"] = round(ct_c, 1)

        exit_err_um = (prev_gauge - target_exit) * 1000.0
        return {
            "grade": self.grade,
            "summary": {
                "entry_gauge_mm": round(entry_bar_mm, 2),
                "exit_gauge_mm": round(prev_gauge, 3),
                "exit_gauge_error_um": round(exit_err_um, 1),
                "line_speed_ms": round(exit_speed_ms, 2),
                "total_power_mw": round(total_power_kw / 1000.0, 2),
                "furnace_temp_c": round(furnace_temp, 1),
            },
            "tags": tags,
            "equipment": equipment_state,
            "alarms": alarms,
        }
