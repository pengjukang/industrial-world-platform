"""
Live power flow of the AI data center world: a 35 kV grid and three power blocks. A block is one
complete solid-state transformer (SST) with a three-phase 35 kV input, its own 800 V DC bus, battery,
four rack rows and their coolant distribution units (CDUs). The blocks share only the 35 kV side.

It is a simplified model for live display. Its losses, temperatures, bus voltage swings and load
shedding were fitted to the switched C model of the SST (PINN_SST_ISOP_improved, commit 1bc5adc);
test_datacenter.py holds those reference values. All modules of a phase are treated as equal.
The transformers' temperature is left out: in the C model it climbs towards 280 C at full load,
which has to be explained there first.
Numbers marked "assumed" are typical values, not data of a real site.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable
from typing import Any

import components
import jobs
import load_profiles
import sst_tests
from adapter import SimulationAdapter
from blocks import BLOCKS, CONTAINERS, RACKS_PER_ROW, ROWS, global_id
from components import Container, Converter, CoolantLoop
from plant_tests import PlantTests
from sst_tests import SstTests

# Ratings of the C model, and so of one block
SST_RATED_MW = 9.72
MODULES = 72
V_GRID_KV = 35.0
V_BUS = 800.0
BATTERY_MW = 2.5
BATTERY_KWH = 1.5e9 / 3.6e6
BATTERY_RESERVE = 0.20  # not used below this, as in the C model
SHED_STEP = 0.05
SHED_MIN = 0.20
SHED_MARGIN = 0.95
COOLANT_C = 35.0

# Assumed
SHORT_CIRCUIT_RATIO = 10.0  # of the whole plant
GRID_XR = 10.0
RACK_KW = 130.0
IDLE_SHARE = 0.40  # of a rack's power while training waits for the network
AUX_MW = 0.5  # coolant pumps, fans and controls, fed by the four rows
BATTERY_FULL = 0.95
RESTART_SEC = 5.0
SWING_PERIOD_SEC = 2.0
SWING_LOW_SEC = 0.6
SWING_RAMP_SEC = 0.1
LIQUID_SHARE = 0.88  # of a rack's heat; the rest goes to the room air
CDU_SUPPLY_C = 40.0
CDU_FLOW_LPM = 1000.0
CDU_TAU_SEC = 20.0
COOLANT_KJ_PER_LITRE_K = 3.95  # water with 25 % glycol

LOOP_LITRES = 400.0  # coolant between a CDU and its 8 racks
RACK_THROTTLE_C, RACK_OFF_C, RACK_BACK_C = 60.0, 66.0, 50.0  # coolant at which racks slow down, switch off, and may return
THROTTLE_SHARE = 0.40

# Fitted to the C model
SST_LOSS_IDLE_KW, SST_LOSS_KW_PER_MW2 = 15.3, 1.648
STORAGE_F = 0.174  # bus capacitors and module links together, seen from 800 V
FEEDFORWARD_TAU_SEC = 0.0019
FEEDFORWARD_SHARE = 0.965  # the rest is left to the bus voltage control
BUS_KP = 0.045  # MW per V
BUS_KI = 0.25  # MW per V and second
SUPPORT_MW_PER_V = 0.065  # battery's help while the SST holds the bus
SUPPORT_DEADBAND_V = 1.0
ISLAND_V, ISLAND_RESTORE_SEC = 793.5, 0.5  # on battery alone the bus stops here first, then returns to nominal in this time
SHED_DELAY_SEC = 0.003
JUNCTION_TAU_SEC = 0.045
STEP_SEC = 0.0005
BUDGET_V = (795.0, 705.0)  # the bus may fall from about its usual value to this while the racks cut their power

BREAKERS = {
    "hv_incoming": "35 kV incoming breaker",
    **{f"hv_sst_{b}": f"35 kV breaker of SST {b}" for b in range(1, BLOCKS + 1)},
    **{f"dc_feeder_{r}": f"800 V breaker of row {r}" for r in range(1, BLOCKS * ROWS + 1)},
    **{f"dc_battery_{b}": f"800 V breaker of battery {b}" for b in range(1, BLOCKS + 1)},
}
LOAD_PROFILES = ("training", "steady")
# What the energy management does with the battery: nothing by itself, hold the grid power even, keep it below a limit,
# or charge for an outage
EMS_MODES = ("manual", "smooth", "limit_grid", "reserve")
SMOOTH_TAU_SEC = 8.0  # several training swings
EMS_CHARGE_GAIN = 0.05  # MW per % of charge away from its target


def sst_loss_mw(p_mw: float) -> float:
    """Losses at a given 800 V power, from six operating points of the C model. The first part is there without load too:
    magnetizing current, core and turn-off of the DC-DC stages."""
    return (SST_LOSS_IDLE_KW + SST_LOSS_KW_PER_MW2 * p_mw * p_mw) / 1000.0


def junction_c(p_mw: float) -> float:
    p = abs(p_mw)
    return 45.8 - 0.20 * p + 0.704 * p * p


def _rack_spread(row: int, n: int) -> float:
    """Assumed small fixed differences between racks; each row still adds up to 16 racks."""
    return 1.0 + 0.03 * math.cos(2 * math.pi * (3 * n + row) / RACKS_PER_ROW)


class Board:
    """What a frame says about the machines: their values, and the alarms."""

    def __init__(self) -> None:
        self.equipment: dict[str, dict[str, Any]] = {}
        self.alarms: list[dict[str, str]] = []

    def add(self, equipment_id: str, **values: float | bool) -> None:
        self.equipment[equipment_id] = {"status": "nominal", **{
            k: round(v, 1) if isinstance(v, float) else v for k, v in values.items()}}

    def raise_alarm(self, equipment_id: str, severity: str, message: str) -> None:
        self.alarms.append({"equipmentId": equipment_id, "severity": severity, "message": message})
        if self.equipment[equipment_id]["status"] != "alarm":
            self.equipment[equipment_id]["status"] = severity


def combined(blocks: list[dict[str, Any]], demand_mw: list[float]) -> dict[str, Any]:
    """The state of the plant: powers add up, and of the other values the one that needs attention is shown."""
    states = {b["state"] for b in blocks}
    bus = max(blocks, key=lambda b: abs(b["bus_v"] - V_BUS))
    restart = [b["restart_sec"] for b in blocks if b["restart_sec"] is not None]
    minutes = [b["battery_min"] for b in blocks if b["battery_min"] is not None]
    wanted = sum(demand_mw)
    served = sum(b["served_pct"] * d for b, d in zip(blocks, demand_mw, strict=True)) / wanted if wanted else min(b["served_pct"] for b in blocks)
    return {
        "state": states.pop() if len(states) == 1 else "mixed",
        "restart_sec": max(restart, default=None),
        **{k: round(sum(b[k] for b in blocks), 2) for k in ("grid_mw", "sst_mw", "battery_mw", "load_mw", "racks_mw", "battery_limit_mw", "battery_kwh")},
        **{k: sum(b[k] for b in blocks) for k in ("loss_kw", "modules")},
        "bus_v": bus["bus_v"], "link_v": bus["link_v"],
        "bus_min_v": min(b["bus_min_v"] for b in blocks), "bus_max_v": max(b["bus_max_v"] for b in blocks),
        **{k: max(b[k] for b in blocks) for k in ("junction_c", "coolant_c")},
        "soc_pct": round(sum(b["soc_pct"] for b in blocks) / len(blocks), 1),
        "battery_min": min(minutes, default=None),
        "served_pct": round(served),
    }


class PowerBlock:
    """One SST with its 800 V bus, battery and four rows. Settings and faults are the plant's."""

    def __init__(self, number: int, controls: dict[str, Any], faults: set[str]) -> None:
        self.number, self.controls, self.faults = number, controls, faults
        self.v = V_BUS
        self.containers = [Container(0.60) for _ in range(CONTAINERS)]
        self.converter = Converter()
        self.loops = [CoolantLoop() for _ in range(2 * ROWS)]
        self.discharge_mw = self.charge_mw = BATTERY_MW  # what converter and BMS allow
        self.shed = 1.0  # part of the demand that is served
        self.work = jobs.Work()
        self.sst_on = True
        self.restart_in = 0.0
        self.cdu_racks = [1.0] * (2 * ROWS)  # power the 8 racks of each CDU allow themselves for their temperature
        demand = self.rated_demand_mw()
        self.load_filtered = demand
        self.integral = (1 - FEEDFORWARD_SHARE) * demand
        self.restored_v = 0.0
        self.p_sst = self.p_load = demand
        self.p_battery = 0.0
        self.load_average = demand
        self._short_for = self._enough_for = 0.0
        self.t_junction = junction_c(demand)
        self.cdu_return = [CDU_SUPPLY_C + self._cdu_rise(1.0)] * (2 * ROWS)
        self.v_min = self.v_max = self.v

    def id(self, name: str) -> str:
        return global_id(name, self.number)

    @property
    def soc(self) -> float:
        """Charge of the containers that are connected, or of all when none is."""
        online = [c for c in self.containers if c.online] or self.containers
        return sum(c.soc for c in online) / len(online)

    @soc.setter
    def soc(self, value: float) -> None:
        for container in self.containers:
            container.soc = value

    def has_fault(self, name: str, kind: str | None = None) -> bool:
        return components.fault_name(self.id(name), kind) in self.faults

    def _state(self) -> dict[str, Any]:
        return {k: v for k, v in vars(self).items() if k not in ("number", "controls", "faults")}

    def situation(self) -> tuple[Any, ...]:
        """All that decides what happens next. Blocks in the same situation need to be computed only once."""
        def plain(v: Any) -> Any:
            return v.situation() if isinstance(v, jobs.Work) else tuple(map(plain, v)) if isinstance(v, list) else tuple(vars(v).values()) if hasattr(v, "__dict__") else v

        state = tuple(map(plain, self._state().values()))
        breakers = tuple(self._closed(n) for n in ("hv_sst", "dc_battery", *(f"dc_feeder_{r + 1}" for r in range(ROWS))))
        local = {global_id(name, self.number): name for name in
                 ("sst", "ess_dcdc", *(f"ess_{n + 1}" for n in range(CONTAINERS)), *(f"cdu_{r + 1}_{side}" for r in range(ROWS) for side in "ab"))}
        faults = frozenset((local[i], kind) for i, _, kind in (f.partition(":") for f in self.faults) if i in local)
        return state, breakers, faults

    def follow(self, other: PowerBlock) -> None:
        vars(self).update(copy.deepcopy({k: v for k, v in other._state().items() if k != "work"}))
        self.work.follow(other.work)

    def slow_step(self, dt: float) -> None:
        """Charge and temperatures, which change little within a frame."""
        self._battery_step(dt)
        settled = junction_c(self.p_sst) if self.v > 500.0 else COOLANT_C
        if self.has_fault("sst"):
            settled = COOLANT_C + (settled - COOLANT_C) * components.SST_BAD_COOLING
        self.t_junction += (settled - self.t_junction) * (1 - math.exp(-dt / JUNCTION_TAU_SEC))
        self.cooling_step(dt)

    def _battery_step(self, dt: float) -> None:
        self.converter.step(dt, self.p_battery, self.has_fault("ess_dcdc"), self.has_fault("ess_dcdc", "cooling"))
        # The containers share the power by what each of them allows.
        allowed = [c.limit_mw(self.p_battery < 0) for c in self.containers]
        for n, (container, part) in enumerate(zip(self.containers, allowed, strict=True), 1):
            mw = self.p_battery * part / sum(allowed) if sum(allowed) else 0.0
            container.step(dt, mw, self.has_fault(f"ess_{n}"), self.has_fault(f"ess_{n}", "cooling"))
        self.discharge_mw, self.charge_mw = (
            min(self.converter.limit_mw, sum(c.limit_mw(charging) for c in self.containers)) for charging in (False, True))

    # ── Load ────────────────────────────────────────────────────────────────

    def _closed(self, breaker: str) -> bool:
        return self.controls["breakers"][self.id(breaker)]

    def _rows_on(self) -> int:
        return sum(self._closed(f"dc_feeder_{row + 1}") for row in range(ROWS))

    def _row_cool(self, row: int) -> float:
        return (self.cdu_racks[2 * row] + self.cdu_racks[2 * row + 1]) / 2

    def rated_demand_mw(self, utilisation: float = 1.0) -> float:
        if self.scheduled:
            return self.work.peak_mw(self._rows_mw()) + self._aux_mw()
        racks = RACKS_PER_ROW * RACK_KW / 1000.0 * self.controls["rack_load_pct"] / 100.0 * utilisation
        cool = sum(self._row_cool(row) for row in range(ROWS) if self._closed(f"dc_feeder_{row + 1}"))
        return racks * cool + self._rows_on() * AUX_MW / ROWS

    @property
    def scheduled(self) -> bool:
        return self.controls["scheduler"] != "off"

    def _aux_mw(self) -> float:
        return self._rows_on() * AUX_MW / ROWS

    def _rows_mw(self) -> list[float]:
        """What the racks of each row take at full use."""
        full = RACKS_PER_ROW * RACK_KW / 1000.0 * self.controls["rack_load_pct"] / 100.0
        return [full * self._row_cool(r) if self._closed(f"dc_feeder_{r + 1}") else 0.0 for r in range(ROWS)]

    def _budget_mw(self) -> float | None:
        """The load with which the bus stays above its limit when the grid fails. It holds on while it has failed, as the racks
        need their time to cut further. None when there is no battery that could carry on."""
        if self.controls["scheduler"] != "budget" or not self.battery_ready:
            return None
        stored_mj = 0.5 * STORAGE_F * (BUDGET_V[0] ** 2 - BUDGET_V[1] ** 2) / 1e6
        return self.discharge_mw * 0.975 + stored_mj / SHED_DELAY_SEC

    def _utilisation(self, t: float) -> float:
        """Share of the racks' set power: training alternates between computing and waiting."""
        profile = self.controls["load_profile"]
        if profile == "steady":
            return 1.0
        if profile != "training":
            return load_profiles.PROFILES[profile].at(t)
        x = t % SWING_PERIOD_SEC - (SWING_PERIOD_SEC - SWING_LOW_SEC)
        down = min(1.0, max(0.0, x / SWING_RAMP_SEC))
        up = min(1.0, max(0.0, (x - SWING_LOW_SEC + SWING_RAMP_SEC) / SWING_RAMP_SEC))
        return 1.0 - (1.0 - IDLE_SHARE) * (down - up)

    # ── Model ───────────────────────────────────────────────────────────────

    @property
    def grid_present(self) -> bool:
        return "grid_line" not in self.faults

    @property
    def connected(self) -> bool:
        return self.grid_present and self._closed("hv_incoming") and self._closed("hv_sst")

    @property
    def grid_mw(self) -> float:
        return self.p_sst + sst_loss_mw(self.p_sst) if self.sst_on else 0.0

    @property
    def state(self) -> str:
        return "grid" if self.sst_on else "battery" if self.v > 500.0 else "off"

    @property
    def battery_ready(self) -> bool:
        return self._closed("dc_battery") and self.soc > BATTERY_RESERVE and self.discharge_mw > 0.0

    def electrical_step(self, h: float, t: float) -> None:
        if not self.connected:
            self.sst_on, self.restart_in = False, RESTART_SEC
        elif not self.sst_on:
            self.restart_in -= h
            if self.restart_in <= 0:
                self.sst_on, self.integral = True, (1 - FEEDFORWARD_SHARE) * self.p_load
                self.load_filtered = self.p_load
                if self.v < 400.0:  # the SST charges a dead bus before it connects the load
                    self.v, self.shed = V_BUS, SHED_MIN
        battery = self.battery_ready

        # Serve what the sources can carry, judged by the highest demand so a swing sheds nothing.
        highest = self.rated_demand_mw()
        supply = (SST_RATED_MW if self.sst_on else 0.0) + (self.discharge_mw if battery else 0.0)
        if self.scheduled:
            rows_mw, aux = self._rows_mw(), self._aux_mw()
            self.work.share_supply(h, supply * SHED_MARGIN - aux, rows_mw, SHED_DELAY_SEC, self.v > 750.0)
            self.shed = (aux + self.work.granted_mw(rows_mw)) / highest if highest > 0 else 1.0
        allowed = 1.0
        if self.scheduled:
            pass
        elif highest > 0 and supply * SHED_MARGIN < highest:
            allowed = max(SHED_MIN, math.floor(supply * SHED_MARGIN / highest / SHED_STEP + 1e-6) * SHED_STEP)
        if self.scheduled:
            pass
        elif allowed < self.shed - 1e-9:
            self._short_for += h
            self._enough_for = 0.0
            if self._short_for >= SHED_DELAY_SEC:
                self.shed = allowed
        else:
            self._short_for = 0.0
            self._enough_for = self._enough_for + h if self.v > 750.0 and allowed > self.shed + 1e-9 else 0.0
            if self._enough_for >= 0.1:
                self.shed = min(allowed, self.shed + SHED_STEP)
                self._enough_for -= 0.01

        if supply == 0.0 and self.v < 500.0:
            self.v = self.p_load = self.p_sst = self.p_battery = 0.0
            return
        if self.scheduled:
            budget = self._budget_mw()
            self.p_load = aux + self.work.rack_mw(h, rows_mw, lambda slot: self._utilisation(t + slot * SWING_PERIOD_SEC / jobs.SLOTS),
                                                  None if budget is None else budget - aux)
        else:
            self.p_load = self.rated_demand_mw(self._utilisation(t)) * self.shed
        self.load_average += (self.p_load - self.load_average) * h / SMOOTH_TAU_SEC
        self.load_filtered += (self.p_load - self.load_filtered) * h / FEEDFORWARD_TAU_SEC
        error = V_BUS - self.v
        self.p_sst = 0.0
        if self.sst_on or not battery:
            self.restored_v = 0.0
        if self.sst_on:
            self.integral = min(1.0, max(-1.0, self.integral + BUS_KI * error * h))
            scheduled = self._scheduled_battery_mw() if battery else 0.0
            beyond = math.copysign(max(0.0, abs(error) - SUPPORT_DEADBAND_V), error)
            support = SUPPORT_MW_PER_V * beyond if battery else 0.0
            self.p_battery = min(self.discharge_mw, max(-self.charge_mw, scheduled + support))
            wanted = FEEDFORWARD_SHARE * self.load_filtered - scheduled + BUS_KP * error + self.integral
            self.p_sst = min(SST_RATED_MW, max(0.0, wanted))
        elif battery:
            self.restored_v += (V_BUS - ISLAND_V - self.restored_v) * h / ISLAND_RESTORE_SEC
            wanted = self.load_filtered + 0.35 * (ISLAND_V + self.restored_v - self.v)
            self.p_battery = min(self.discharge_mw * 0.975, max(0.0, wanted))
        else:
            self.p_battery = 0.0
        surplus_w = (self.p_sst + self.p_battery - self.p_load) * 1e6
        self.v = math.sqrt(max(0.0, self.v * self.v + 2.0 * surplus_w * h / STORAGE_F))

    def _scheduled_battery_mw(self) -> float:
        """The battery power that is asked for (discharging is positive), within what battery and SST allow."""
        mode, target = self.controls["ems_mode"], self.controls["reserve_pct"]
        refill = EMS_CHARGE_GAIN * (self.soc * 100.0 - target)
        ceiling = SST_RATED_MW * SHED_MARGIN
        if mode == "manual":
            wanted = self.controls["battery_mw"] / BLOCKS
            room = ceiling - self.rated_demand_mw() * self.shed
        else:
            room = ceiling - self.p_load
            if mode == "smooth":
                wanted = self.p_load - self.load_average + refill
            elif mode == "limit_grid":
                spare = self.controls["grid_limit_mw"] / BLOCKS - sst_loss_mw(self.p_load) - self.p_load
                wanted = -spare if spare < 0 else max(-spare, min(0.0, refill * 4))
            else:
                wanted = min(0.0, refill * 4)
        if wanted > 0:
            return min(wanted, self.p_load, self.discharge_mw)  # nothing is fed back into the grid
        if self.soc >= BATTERY_FULL:
            return 0.0
        return max(wanted, -max(0.0, room), -self.charge_mw)

    def _cdu_rise(self, share: float, flow: float = 1.0) -> float:
        """Coolant temperature rise over the 8 racks of a CDU at a share of their rated power."""
        heat_kw = RACKS_PER_ROW / 2 * RACK_KW * LIQUID_SHARE * share
        return heat_kw / (CDU_FLOW_LPM * flow / 60.0 * COOLANT_KJ_PER_LITRE_K)

    def _row_on(self, row: int) -> bool:
        return self._closed(f"dc_feeder_{row + 1}") and self.v > 500.0

    def _rack_share(self, row: int, side: int) -> float:
        """Power of a rack on this CDU compared with its rating. Pumps and controls are kept longest."""
        levels = self.work.levels if self.scheduled else [1.0] * ROWS
        allowed = sum(self._row_cool(r) * levels[r] for r in range(ROWS) if self._closed(f"dc_feeder_{r + 1}"))
        if not self._row_on(row) or allowed <= 0:
            return 0.0
        racks_mw = max(0.0, self.p_load - AUX_MW / ROWS * self._rows_on())
        return racks_mw / (allowed * RACKS_PER_ROW * RACK_KW / 1000.0) * self.cdu_racks[2 * row + side] * levels[row]

    def _row_mw(self, row: int) -> float:
        racks = sum(self._rack_share(row, side) for side in range(2)) / 2 * RACKS_PER_ROW * RACK_KW / 1000.0
        return racks + min(AUX_MW / ROWS, self.p_load / max(1, self._rows_on())) if self._row_on(row) else 0.0

    def cooling_step(self, dt: float) -> None:
        for i, temp in enumerate(self.cdu_return):
            share = self._rack_share(i // 2, i % 2)
            name = f"cdu_{i // 2 + 1}_{'ab'[i % 2]}"
            pump_failed = self.has_fault(name)
            self.loops[i].step(dt, self.has_fault(name, "strainer"))
            flow = self.loops[i].flow
            if pump_failed:  # the coolant stands still, and what is in the loop takes up the heat
                heat_kw = RACKS_PER_ROW / 2 * RACK_KW * LIQUID_SHARE * share
                temp += heat_kw * dt / (LOOP_LITRES * COOLANT_KJ_PER_LITRE_K)
            elif self._row_on(i // 2):
                temp += (CDU_SUPPLY_C + self._cdu_rise(share, flow) - temp) * flow * dt / CDU_TAU_SEC
            self.cdu_return[i] = temp
            if temp >= RACK_OFF_C:
                self.cdu_racks[i] = 0.0
            elif temp >= RACK_THROTTLE_C:
                self.cdu_racks[i] = min(self.cdu_racks[i], THROTTLE_SHARE)
            elif temp <= RACK_BACK_C and not pump_failed:
                self.cdu_racks[i] = 1.0

    # ── Telemetry ───────────────────────────────────────────────────────────

    @property
    def battery_kwh(self) -> float:
        """Size of the containers that are connected."""
        return BATTERY_KWH * sum(c.online for c in self.containers) / CONTAINERS

    def _battery_alarms(self, raise_alarm: Callable[[str, str, str], None]) -> None:
        """Without changing numbers in the texts, as an alarm is known by its text."""
        converter, first = self.converter, (self.number - 1) * CONTAINERS
        if converter.modules < components.DCDC_MODULES:
            raise_alarm("ess_dcdc", "alarm", f"Battery converter {self.number}: a power module is off, its power limit is lower")
        if converter.temp >= components.DCDC_DERATE_C[0]:
            raise_alarm("ess_dcdc", "alarm", f"Battery converter {self.number} limits its power: too hot")
        elif converter.temp >= components.DCDC_HOT_C:
            raise_alarm("ess_dcdc", "warning", f"Battery converter {self.number} runs hot")
        for n, c in enumerate(self.containers, 1):
            name, text = f"ess_{n}", f"BMS of battery container {first + n}"
            if not c.online:
                raise_alarm(name, "alarm", f"{text}: disconnected, a cell was too hot")
            elif c.max_c >= components.CELL_DERATE_C[0]:
                raise_alarm(name, "alarm", f"{text}: limits the power, a cell is too hot")
            elif c.max_c >= components.CELL_WARM_C:
                raise_alarm(name, "warning", f"{text}: a cell is warm")
            if c.spread_hold > 0:
                raise_alarm(name, "warning", f"{text}: cell voltages far apart, {components.WEAK_CELL if c.weak else components.ANY_CELL} stands out")

    def report(self, board: Board, kv: float) -> dict[str, Any]:
        """Put the values and alarms of the block's machines on the board and return the state of the block."""
        bus_live = self.v > 500.0
        grid_kw = self.grid_mw * 1000.0
        amps = grid_kw / (math.sqrt(3) * kv) if kv else 0.0

        def add(name: str, **values: float | bool) -> None:
            board.add(self.id(name), **values)

        def raise_alarm(name: str, severity: str, message: str) -> None:
            board.raise_alarm(self.id(name), severity, message)

        add("hv_sst", closed=self._closed("hv_sst"), voltage_v=kv * 1000.0, current_a=amps, power_kw=grid_kw)
        # The links follow the bus through the fixed ratio of the DC-DC stages.
        link_v = self.v * 1490.0 / V_BUS
        add("sst", voltage_v=link_v, power_kw=self.p_sst * 1000.0, temp_c=self.t_junction, current_a=amps)
        add("dc_main", voltage_v=self.v, current_a=self.p_sst * 1e6 / self.v if bus_live else 0.0,
            power_kw=self.p_sst * 1000.0)
        racks_kw = 0.0
        for row in range(ROWS):
            on = self._row_on(row)
            shares = [self._rack_share(row, side) for side in range(2)]
            row_kw = self._row_mw(row) * 1000.0
            add(f"dc_feeder_{row + 1}", closed=self._closed(f"dc_feeder_{row + 1}"), voltage_v=self.v,
                current_a=row_kw * 1000.0 / self.v if on else 0.0, power_kw=row_kw)
            for n in range(RACKS_PER_ROW):
                side = n // (RACKS_PER_ROW // 2)
                kw = RACK_KW * shares[side] * _rack_spread(row, n)
                racks_kw += kw
                add(f"rack_{row + 1}_{n + 1:02d}", power_kw=kw, voltage_v=self.v if on else 0.0,
                    temp_c=self.cdu_return[2 * row + side])
            for side in range(2):
                name = f"cdu_{row + 1}_{'ab'[side]}"
                loop, turns = self.loops[2 * row + side], on and not self.has_fault(name)
                add(name, flow_lpm=CDU_FLOW_LPM * loop.flow if turns else 0.0, supply_c=CDU_SUPPLY_C,
                    pump_pct=loop.pump_pct if turns else 0.0, strainer_kpa=loop.strainer_kpa if turns else 0.0,
                    temp_c=self.cdu_return[2 * row + side],
                    power_kw=RACK_KW * RACKS_PER_ROW / 2 * shares[side] * LIQUID_SHARE)
        battery_kw = self.p_battery * 1000.0
        add("dc_battery", closed=self._closed("dc_battery"), voltage_v=self.v,
            current_a=battery_kw * 1000.0 / self.v if bus_live else 0.0, power_kw=battery_kw)
        add("ess_dcdc", voltage_v=self.v if self._closed("dc_battery") else 0.0, power_kw=battery_kw,
            battery_v=max(c.cell_volts()[0] for c in self.containers) * components.CELLS, loss_kw=self.converter.loss_kw(self.p_battery),
            temp_c=self.converter.temp, modules_on=self.converter.modules, limit_kw=self.discharge_mw * 1000.0)
        for n, container in enumerate(self.containers, 1):
            add(f"ess_{n}", **container.report())
        self._battery_alarms(raise_alarm)

        for i, temp in enumerate(self.cdu_return):
            name = f"cdu_{i // 2 + 1}_{'ab'[i % 2]}"
            racks = f"racks {i % 2 * 8 + 1} to {i % 2 * 8 + 8} of row {i // 2 + 1 + (self.number - 1) * ROWS}"
            if self.has_fault(name):
                raise_alarm(name, "alarm", f"Coolant pump failed: no flow to {racks}")
            elif self.loops[i].resistance > components.STRAINER_WATCH:
                raise_alarm(name, "warning", f"High pressure drop over the coolant strainer of {racks}")
            if self.cdu_racks[i] < 1.0:
                what = "are off: coolant too hot" if self.cdu_racks[i] == 0.0 else "run slower: coolant too hot"
                raise_alarm(name, "alarm", f"{racks[0].upper()}{racks[1:]} {what}")
        if not bus_live:
            raise_alarm("dc_main", "alarm", f"SST {self.number}: its 800 V bus has no supply, its racks are off")
        elif self.shed < 0.999:
            raise_alarm("dc_main", "warning", f"SST {self.number}: supply is short, {self.shed * 100:.0f} % of its load is served")
        if self.soc <= BATTERY_RESERVE:
            raise_alarm("ess_1", "warning", f"Battery {self.number} is at its reserve of {BATTERY_RESERVE * 100:.0f} %")

        battery_min = None
        if self.p_battery > 0.05:
            battery_min = round(max(0.0, self.soc - BATTERY_RESERVE) * self.battery_kwh / (self.p_battery * 1000.0) * 60.0, 1)
        return {
            "sst": self.number,
            "state": self.state,
            "restart_sec": round(self.restart_in, 1) if self.connected and not self.sst_on else None,
            "grid_mw": round(self.grid_mw, 2), "sst_mw": round(self.p_sst, 2), "battery_mw": round(self.p_battery, 2),
            "load_mw": round(self.p_load, 2), "racks_mw": round(racks_kw / 1000.0, 2),
            "loss_kw": round((self.grid_mw - self.p_sst) * 1000.0),
            "bus_v": round(self.v, 1), "bus_min_v": round(self.v_min, 1), "bus_max_v": round(self.v_max, 1),
            "link_v": round(link_v), "junction_c": round(self.t_junction, 1),
            "soc_pct": round(self.soc * 100.0, 1), "battery_min": battery_min,
            "battery_limit_mw": round(self.discharge_mw, 2), "battery_kwh": round(self.battery_kwh, 1),
            "served_pct": round(self.shed * 100.0) if bus_live else 0,
            "coolant_c": round(max(self.cdu_return), 1),
            "modules": MODULES,
        }


class AiDatacenter(SimulationAdapter):
    name = "ai_datacenter"
    world_ids = ("ai_datacenter",)
    tests: SstTests | None = None  # shared by every instance; the service sets it
    plant_tests: PlantTests | None = None  # likewise

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> dict[str, Any]:
        self.controls: dict[str, Any] = {
            "running": True,
            "load_profile": "training",
            "rack_load_pct": 100.0,
            "battery_mw": 0.0,
            "ems_mode": "manual",
            "grid_limit_mw": 27.0,
            "reserve_pct": 80.0,
            "scheduler": "off",
            "breakers": dict.fromkeys(BREAKERS, True),
        }
        self.faults: set[str] = set()
        self.time_sec = 0.0
        self.blocks = [PowerBlock(n + 1, self.controls, self.faults) for n in range(BLOCKS)]
        self.jobs = jobs.JobQueue([b.work for b in self.blocks])
        return self.step(0.05)

    # ── Commands ────────────────────────────────────────────────────────────

    def update_controls(self, patch: dict[str, Any]) -> dict[str, Any]:
        unsupported = patch.keys() - self.controls.keys()
        if unsupported:
            raise ValueError(f"{', '.join(sorted(unsupported))}: not a control of the data center")
        if patch.keys() - {"running"}:
            self._refuse_during_test()
        if "load_profile" in patch and patch["load_profile"] not in LOAD_PROFILES:
            profile = load_profiles.called(patch["load_profile"])
            if profile is None:
                raise ValueError(f"Unknown load profile '{patch['load_profile']}'. There are: {', '.join([*LOAD_PROFILES, *load_profiles.PROFILES])}")
            patch = {**patch, "load_profile": profile}
        mode = patch.get("ems_mode", self.controls["ems_mode"])
        if "battery_mw" in patch and mode != "manual":
            raise ValueError(f"battery_mw works in ems_mode manual only, not in {mode}")
        breakers = patch.get("breakers", {})
        for breaker, closed in breakers.items():
            if breaker not in BREAKERS:
                raise ValueError(f"Unknown breaker '{breaker}'. Breakers: {', '.join(BREAKERS)}")
            if closed and breaker in self.faults:
                raise ValueError(f"The {BREAKERS[breaker]} tripped on a fault. Clear the faults before closing it")
        self.controls.update({k: v for k, v in patch.items() if k != "breakers"})  # the blocks hold the same dict
        self.controls["breakers"].update(breakers)
        return self._controls_copy()

    def inject_disturbance(self, delta_mm: float = 0.0, equipment_id: str | None = None, kind: str | None = None) -> dict[str, Any]:
        """A fault at a breaker trips it; at `grid_line` the utility supply is lost. CDUs, battery containers and their
        converters have two kinds of fault each, an SST one, see components.FAULT_KINDS."""
        self._refuse_during_test()
        if equipment_id is None:
            raise ValueError("Name the equipment that fails, for example grid_line or dc_feeder_1")
        if equipment_id not in self.last_frame["equipment"]:
            known = ", ".join(["grid_line", *BREAKERS, f"cdu_1_a to cdu_{BLOCKS * ROWS}_b", f"ess_1 to ess_{BLOCKS * CONTAINERS}", f"ess_dcdc_1 to ess_dcdc_{BLOCKS}", f"sst_1 to sst_{BLOCKS}"])
            raise ValueError(f"Unknown equipment '{equipment_id}'. Faults with an effect: {known}")
        self.faults.add(components.fault_name(equipment_id, kind))
        if equipment_id in BREAKERS:
            self.controls["breakers"][equipment_id] = False
        return {"faults": sorted(self.faults)}

    def clear_faults(self) -> None:
        """Tripped breakers stay open until they are closed."""
        self.faults.clear()

    def submit_job(self, name: str, priority: str, kind: str, rows: int, hours: float | None) -> dict[str, Any]:
        self._refuse_during_test()
        return self.jobs.submit(name, priority, kind, rows, hours)

    def cancel_job(self, number: int) -> dict[str, Any]:
        self._refuse_during_test()
        return self.jobs.cancel(number)

    def _controls_copy(self) -> dict[str, Any]:
        return {**self.controls, "breakers": dict(self.controls["breakers"])}

    def settings_text(self) -> str:
        """The settings in force, in words: a limit that is not in use must not be taken for one that holds."""
        c = self.controls
        ems = {
            "manual": f"battery by hand at {c['battery_mw']:g} MW in all, no grid power limit set",
            "smooth": f"the batteries even out the grid power and keep about {c['reserve_pct']:g} % charge",
            "limit_grid": f"the batteries keep the grid power of the plant below {c['grid_limit_mw']:g} MW and recharge to {c['reserve_pct']:g} %",
            "reserve": f"the batteries charge to {c['reserve_pct']:g} % for an outage",
        }[c["ems_mode"]]
        opened = [name for name, closed in c["breakers"].items() if not closed]
        plan = {"off": "off, all rows follow one load profile and a shortage slows all racks alike",
                "priority": "the training swings are staggered and the lowest priority pauses first when the supply is short",
                "budget": "as priority, and the load is held so low that the 800 V buses survive the moment the grid fails; 67 to 80 % of the computing remains"}[c["scheduler"]]
        return (f"Job scheduler {c['scheduler']}: {plan}. "
                f"ems_mode {c['ems_mode']}: {ems}. The three SSTs share battery power and grid limit equally. Racks at {c['rack_load_pct']:g} %, load profile {c['load_profile']}. "
                f"Open breakers: {', '.join(opened) or 'none'}")

    # ── Steps ───────────────────────────────────────────────────────────────

    def step(self, dt: float) -> dict[str, Any]:
        tests = self.tests
        if self.plant_tests and self.plant_tests.bench:
            return self._plant_test_step(self.plant_tests, dt)
        if tests and tests.current:
            return self._test_step(tests, dt)
        for block in self.blocks:
            block.v_min = block.v_max = block.v
        if self.controls["running"]:
            dt = min(dt, 0.2)
            steps, start = round(dt / STEP_SEC), self.time_sec
            if self.controls["scheduler"] != "off":
                self.jobs.step([b.sst_on and b.v > 750.0 for b in self.blocks])
            done: dict[tuple[Any, ...], PowerBlock] = {}
            for block in self.blocks:
                before = block.situation()
                if before in done:
                    block.follow(done[before])
                    continue
                for n in range(1, steps + 1):
                    block.electrical_step(STEP_SEC, start + n * STEP_SEC)
                    block.v_min, block.v_max = min(block.v_min, block.v), max(block.v_max, block.v)
                block.slow_step(dt)
                done[before] = block
            self.time_sec = start + steps * STEP_SEC
        self.last_frame = self._frame()
        self._add_progress()
        return self.last_frame

    def _add_progress(self) -> None:
        if self.tests:
            self.last_frame["sst_tests"] = self.tests.progress()
        if self.plant_tests:
            self.last_frame["system_tests"] = self.plant_tests.progress()

    def _plant_test_step(self, tests: PlantTests, dt: float) -> dict[str, Any]:
        """Show the data center of the system test that is being played. The live plant waits meanwhile."""
        running = self.controls["running"]
        frame = tests.step(min(dt, 0.2) if running else 0.0)
        self.last_frame = {**frame, "controls": {**frame["controls"], "running": running}}
        self._add_progress()
        return self.last_frame

    def _test_step(self, tests: SstTests, dt: float) -> dict[str, Any]:
        """Show the SST test case that is being played. The live plant waits meanwhile."""
        if self.controls["running"]:
            tests.step(min(dt, 0.2))
            self.time_sec += min(dt, 0.2)
        for block in self.blocks:
            block.v_min = block.v_max = block.v
        frame = self._frame()
        if now := tests.moment():
            frame = sst_tests.apply(frame, now)
        self.last_frame = frame
        self._add_progress()
        return self.last_frame

    def _refuse_during_test(self) -> None:
        if (self.tests and self.tests.current) or (self.plant_tests and self.plant_tests.bench):
            raise ValueError("A test is being played. Go back to the live values first")

    # ── Telemetry ───────────────────────────────────────────────────────────

    def _grid(self, p_mw: float) -> tuple[float, float]:
        """35 kV voltage (kV) and current (A) at unity power factor behind the assumed grid."""
        z = V_GRID_KV**2 / (SHORT_CIRCUIT_RATIO * BLOCKS * SST_RATED_MW)
        r = z / math.hypot(1.0, GRID_XR)
        x = r * GRID_XR
        kv = V_GRID_KV
        for _ in range(4):
            amps = p_mw * 1000.0 / (math.sqrt(3) * kv)
            drop = math.sqrt(3) * amps / 1000.0
            kv = math.sqrt(V_GRID_KV**2 - (x * drop) ** 2) - r * drop
        return kv, p_mw * 1000.0 / (math.sqrt(3) * kv)

    def _frame(self) -> dict[str, Any]:
        grid_present = "grid_line" not in self.faults
        grid_mw = sum(b.grid_mw for b in self.blocks)
        kv, amps = self._grid(grid_mw) if grid_present else (0.0, 0.0)
        incoming = self.controls["breakers"]["hv_incoming"]
        behind_incoming = kv if incoming else 0.0
        board = Board()
        grid_kw = grid_mw * 1000.0
        board.add("grid_line", voltage_v=kv * 1000.0, current_a=amps, power_kw=grid_kw)
        board.add("arresters", voltage_v=kv * 1000.0)
        board.add("disconnector", voltage_v=kv * 1000.0, current_a=amps)
        board.add("grid_metering", voltage_v=kv * 1000.0, current_a=amps, power_kw=grid_kw)
        board.add("hv_incoming", closed=incoming, voltage_v=kv * 1000.0, current_a=amps)
        board.add("hv_metering", voltage_v=behind_incoming * 1000.0, current_a=amps, power_kw=grid_kw)
        board.add("hv_relays", voltage_v=behind_incoming * 1000.0)
        blocks = [b.report(board, behind_incoming) for b in self.blocks]
        equipment = board.equipment

        for breaker, name in BREAKERS.items():
            if breaker in self.faults:
                board.raise_alarm(breaker, "alarm", f"{name} tripped on a fault")
            elif not self.controls["breakers"][breaker]:
                board.raise_alarm(breaker, "warning", f"{name} is open")
        if not grid_present:
            board.raise_alarm("grid_line", "alarm", "The 35 kV grid supply is lost")
        other = {f for f in self.faults if f != "grid_line" and f not in BREAKERS and not components.kind_of(f)}
        for equipment_id in sorted(other):
            board.raise_alarm(equipment_id, "alarm", f"Injected fault on {equipment_id} (no effect on the power flow yet)")

        plant = combined(blocks, [b.rated_demand_mw() for b in self.blocks])
        return {
            "time_sec": round(self.time_sec, 2),
            "adapter": self.name,
            "world_ids": list(self.world_ids),
            "faults": sorted(self.faults),
            "controls": self._controls_copy(),
            # The fields every world has; a data center has no strip.
            "summary": {
                "entry_gauge_mm": None, "exit_gauge_mm": None, "exit_gauge_error_um": None,
                "line_speed_ms": None, "total_power_mw": plant["grid_mw"], "furnace_temp_c": None,
            },
            "datacenter": {**plant, "load_profiles": [*LOAD_PROFILES, *load_profiles.PROFILES], "grid_kv": round(kv, 2), "grid_hz": 60.0 if grid_present else None, "ssts": blocks,
                           "jobs": self.jobs.report() if self.controls["scheduler"] != "off" else None},
            "tags": {
                "dc.grid.power": plant["grid_mw"],
                "dc.sst.power": plant["sst_mw"],
                "dc.battery.power": plant["battery_mw"],
                **{f"dc.sst{b['sst']}.power": b["sst_mw"] for b in blocks},
                **{f"dc.sst{b['sst']}.junction": b["junction_c"] for b in blocks},
                **{f"dc.bus{b['sst']}.voltage": b["bus_v"] for b in blocks},
                **{f"dc.battery{b['sst']}.power": b["battery_mw"] for b in blocks},
                **{f"dc.battery{b['sst']}.soc": b["soc_pct"] for b in blocks},
                **{f"dc.row{r}.power": round(equipment[f"dc_feeder_{r}"]["power_kw"] / 1000.0, 2)
                   for r in range(1, BLOCKS * ROWS + 1)},
                **{f"dc.{i}.flow": e["flow_lpm"] for i, e in equipment.items() if i.startswith("cdu_")},
                **{f"dc.{i}.return": e["temp_c"] for i, e in equipment.items() if i.startswith("cdu_")},
            },
            "equipment": equipment,
            "alarms": board.alarms,
        }
