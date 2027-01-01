"""
Live power flow of the AI data center world: 35 kV grid, solid-state transformer (SST), 800 V DC
bus, battery, four rack rows and their coolant distribution units (CDUs).

It is a simplified model for live display. Its losses, temperatures, bus voltage swings and load
shedding were fitted to the switched C model of the SST (PINN_SST_ISOP_improved, commit 8992de7);
test_datacenter.py holds those reference values. All modules of a phase are treated as equal.
The transformers' temperature is left out: in the C model it climbs towards 280 C at full load,
which has to be explained there first.
Numbers marked "assumed" are typical values, not data of a real site.
"""

from __future__ import annotations

import math
from typing import Any

import sst_tests
from adapter import SimulationAdapter
from sst_tests import SstTests

# Ratings of the C model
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
SHORT_CIRCUIT_RATIO = 10.0
GRID_XR = 10.0
ROWS = 4
RACKS_PER_ROW = 16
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
STORAGE_F = 0.174  # bus capacitors and module links together, seen from 800 V
FEEDFORWARD_TAU_SEC = 0.0019
FEEDFORWARD_SHARE = 0.965  # the rest is left to the bus voltage control
BUS_KP = 0.045  # MW per V
BUS_KI = 0.25  # MW per V and second
SUPPORT_MW_PER_V = 0.065  # battery's help while the SST holds the bus
SUPPORT_DEADBAND_V = 1.0
ISLAND_V = 793.5
SHED_DELAY_SEC = 0.003
JUNCTION_TAU_SEC = 0.045
STEP_SEC = 0.0005

BREAKERS = {
    "hv_incoming": "35 kV incoming breaker",
    "hv_sst": "35 kV SST breaker",
    "dc_feeder_1": "800 V breaker of row 1",
    "dc_feeder_2": "800 V breaker of row 2",
    "dc_feeder_3": "800 V breaker of row 3",
    "dc_feeder_4": "800 V breaker of row 4",
    "dc_battery": "800 V battery breaker",
}
LOAD_PROFILES = ("training", "steady")
# What the energy management does with the battery: nothing by itself, hold the grid power even, keep it below a limit,
# or charge for an outage
EMS_MODES = ("manual", "smooth", "limit_grid", "reserve")
SMOOTH_TAU_SEC = 8.0  # several training swings
EMS_CHARGE_GAIN = 0.05  # MW per % of charge away from its target


def sst_loss_mw(p_mw: float) -> float:
    """Losses at a given 800 V power, from four operating points of the C model."""
    p = abs(p_mw)
    return (1.77 * p * p + 9.25 * p) / 1000.0


def junction_c(p_mw: float) -> float:
    p = abs(p_mw)
    return 61.9 - 1.7 * p + 0.884 * p * p


def _rack_spread(row: int, n: int) -> float:
    """Assumed small fixed differences between racks; each row still adds up to 16 racks."""
    return 1.0 + 0.03 * math.cos(2 * math.pi * (3 * n + row) / RACKS_PER_ROW)


class AiDatacenter(SimulationAdapter):
    name = "ai_datacenter"
    world_ids = ("ai_datacenter",)
    tests: SstTests | None = None  # shared by every instance; the service sets it

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> dict[str, Any]:
        self.controls: dict[str, Any] = {
            "running": True,
            "load_profile": "training",
            "rack_load_pct": 100.0,
            "battery_mw": 0.0,
            "ems_mode": "manual",
            "grid_limit_mw": 9.0,
            "reserve_pct": 80.0,
            "breakers": dict.fromkeys(BREAKERS, True),
        }
        self.faults: set[str] = set()
        self.time_sec = 0.0
        self.v = V_BUS
        self.soc = 0.60
        self.shed = 1.0  # part of the demand that is served
        self.sst_on = True
        self.restart_in = 0.0
        self.cdu_racks = [1.0] * (2 * ROWS)  # power the 8 racks of each CDU allow themselves for their temperature
        demand = self._rated_demand_mw()
        self.load_filtered = demand
        self.integral = (1 - FEEDFORWARD_SHARE) * demand
        self.p_sst = self.p_load = demand
        self.p_battery = 0.0
        self.load_average = demand
        self._short_for = self._enough_for = 0.0
        self.t_junction = junction_c(demand)
        self.cdu_return = [CDU_SUPPLY_C + self._cdu_rise(1.0)] * (2 * ROWS)
        return self.step(0.05)

    # ── Commands ────────────────────────────────────────────────────────────

    def update_controls(self, patch: dict[str, Any]) -> dict[str, Any]:
        unsupported = patch.keys() - self.controls.keys()
        if unsupported:
            raise ValueError(f"{', '.join(sorted(unsupported))}: not a control of the data center")
        if patch.keys() - {"running"}:
            self._refuse_during_test()
        mode = patch.get("ems_mode", self.controls["ems_mode"])
        if "battery_mw" in patch and mode != "manual":
            raise ValueError(f"battery_mw works in ems_mode manual only, not in {mode}")
        breakers = patch.get("breakers", {})
        for breaker, closed in breakers.items():
            if breaker not in BREAKERS:
                raise ValueError(f"Unknown breaker '{breaker}'. Breakers: {', '.join(BREAKERS)}")
            if closed and breaker in self.faults:
                raise ValueError(f"The {BREAKERS[breaker]} tripped on a fault. Clear the faults before closing it")
        self.controls |= {k: v for k, v in patch.items() if k != "breakers"}
        self.controls["breakers"] |= breakers
        return self._controls_copy()

    def inject_disturbance(self, delta_mm: float = 0.0, equipment_id: str | None = None) -> dict[str, Any]:
        """A fault at a breaker trips it; at `grid_line` the utility supply is lost; at a CDU its pump stops."""
        self._refuse_during_test()
        if equipment_id is None:
            raise ValueError("Name the equipment that fails, for example grid_line or dc_feeder_1")
        if equipment_id not in self.last_frame["equipment"]:
            known = ", ".join(["grid_line", *BREAKERS, "cdu_1_a to cdu_4_b"])
            raise ValueError(f"Unknown equipment '{equipment_id}'. Faults with an effect: {known}")
        self.faults.add(equipment_id)
        if equipment_id in BREAKERS:
            self.controls["breakers"][equipment_id] = False
        return {"faults": sorted(self.faults)}

    def clear_faults(self) -> None:
        """Tripped breakers stay open until they are closed."""
        self.faults.clear()

    def _controls_copy(self) -> dict[str, Any]:
        return {**self.controls, "breakers": dict(self.controls["breakers"])}

    def settings_text(self) -> str:
        """The settings in force, in words: a limit that is not in use must not be taken for one that holds."""
        c = self.controls
        ems = {
            "manual": f"battery by hand at {c['battery_mw']:g} MW, no grid power limit set",
            "smooth": f"the battery evens out the grid power and keeps about {c['reserve_pct']:g} % charge",
            "limit_grid": f"the battery keeps the grid power below {c['grid_limit_mw']:g} MW and recharges to {c['reserve_pct']:g} %",
            "reserve": f"the battery charges to {c['reserve_pct']:g} % for an outage",
        }[c["ems_mode"]]
        opened = [name for name, closed in c["breakers"].items() if not closed]
        return (f"ems_mode {c['ems_mode']}: {ems}. Racks at {c['rack_load_pct']:g} %, load profile {c['load_profile']}. "
                f"Open breakers: {', '.join(opened) or 'none'}")

    # ── Load ────────────────────────────────────────────────────────────────

    def _closed(self, breaker: str) -> bool:
        return self.controls["breakers"][breaker]

    def _rows_on(self) -> int:
        return sum(self._closed(f"dc_feeder_{row + 1}") for row in range(ROWS))

    def _row_cool(self, row: int) -> float:
        return (self.cdu_racks[2 * row] + self.cdu_racks[2 * row + 1]) / 2

    def _rated_demand_mw(self, utilisation: float = 1.0) -> float:
        racks = RACKS_PER_ROW * RACK_KW / 1000.0 * self.controls["rack_load_pct"] / 100.0 * utilisation
        cool = sum(self._row_cool(row) for row in range(ROWS) if self._closed(f"dc_feeder_{row + 1}"))
        return racks * cool + self._rows_on() * AUX_MW / ROWS

    def _utilisation(self, t: float) -> float:
        """Share of the racks' set power: training alternates between computing and waiting."""
        if self.controls["load_profile"] == "steady":
            return 1.0
        x = t % SWING_PERIOD_SEC - (SWING_PERIOD_SEC - SWING_LOW_SEC)
        down = min(1.0, max(0.0, x / SWING_RAMP_SEC))
        up = min(1.0, max(0.0, (x - SWING_LOW_SEC + SWING_RAMP_SEC) / SWING_RAMP_SEC))
        return 1.0 - (1.0 - IDLE_SHARE) * (down - up)

    # ── Model ───────────────────────────────────────────────────────────────

    @property
    def grid_present(self) -> bool:
        return "grid_line" not in self.faults

    @property
    def battery_ready(self) -> bool:
        return self._closed("dc_battery") and self.soc > BATTERY_RESERVE

    def _electrical_step(self, h: float) -> None:
        connected = self.grid_present and self._closed("hv_incoming") and self._closed("hv_sst")
        if not connected:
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
        highest = self._rated_demand_mw()
        supply = (SST_RATED_MW if self.sst_on else 0.0) + (BATTERY_MW if battery else 0.0)
        allowed = 1.0
        if highest > 0 and supply * SHED_MARGIN < highest:
            allowed = max(SHED_MIN, math.floor(supply * SHED_MARGIN / highest / SHED_STEP + 1e-6) * SHED_STEP)
        if allowed < self.shed - 1e-9:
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
        self.p_load = self._rated_demand_mw(self._utilisation(self.time_sec)) * self.shed
        self.load_average += (self.p_load - self.load_average) * h / SMOOTH_TAU_SEC
        self.load_filtered += (self.p_load - self.load_filtered) * h / FEEDFORWARD_TAU_SEC
        error = V_BUS - self.v
        self.p_sst = 0.0
        if self.sst_on:
            self.integral = min(1.0, max(-1.0, self.integral + BUS_KI * error * h))
            scheduled = self._scheduled_battery_mw() if battery else 0.0
            beyond = math.copysign(max(0.0, abs(error) - SUPPORT_DEADBAND_V), error)
            support = SUPPORT_MW_PER_V * beyond if battery else 0.0
            self.p_battery = min(BATTERY_MW, max(-BATTERY_MW, scheduled + support))
            wanted = FEEDFORWARD_SHARE * self.load_filtered - scheduled + BUS_KP * error + self.integral
            self.p_sst = min(SST_RATED_MW, max(0.0, wanted))
        elif battery:
            wanted = self.load_filtered + 0.35 * (ISLAND_V - self.v)
            self.p_battery = min(BATTERY_MW * 0.975, max(0.0, wanted))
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
            wanted = self.controls["battery_mw"]
            room = ceiling - self._rated_demand_mw() * self.shed
        else:
            room = ceiling - self.p_load
            if mode == "smooth":
                wanted = self.p_load - self.load_average + refill
            elif mode == "limit_grid":
                spare = self.controls["grid_limit_mw"] - sst_loss_mw(self.p_load) - self.p_load
                wanted = -spare if spare < 0 else max(-spare, min(0.0, refill * 4))
            else:
                wanted = min(0.0, refill * 4)
        if wanted > 0:
            return min(wanted, self.p_load, BATTERY_MW)  # nothing is fed back into the grid
        if self.soc >= BATTERY_FULL:
            return 0.0
        return max(wanted, -max(0.0, room), -BATTERY_MW)

    def _cdu_rise(self, share: float) -> float:
        """Coolant temperature rise over the 8 racks of a CDU at a share of their rated power."""
        heat_kw = RACKS_PER_ROW / 2 * RACK_KW * LIQUID_SHARE * share
        return heat_kw / (CDU_FLOW_LPM / 60.0 * COOLANT_KJ_PER_LITRE_K)

    def _row_on(self, row: int) -> bool:
        return self._closed(f"dc_feeder_{row + 1}") and self.v > 500.0

    def _rack_share(self, row: int, side: int) -> float:
        """Power of a rack on this CDU compared with its rating. Pumps and controls are kept longest."""
        allowed = sum(self._row_cool(r) for r in range(ROWS) if self._closed(f"dc_feeder_{r + 1}"))
        if not self._row_on(row) or allowed <= 0:
            return 0.0
        racks_mw = max(0.0, self.p_load - AUX_MW / ROWS * self._rows_on())
        return racks_mw / (allowed * RACKS_PER_ROW * RACK_KW / 1000.0) * self.cdu_racks[2 * row + side]

    def _row_mw(self, row: int) -> float:
        racks = sum(self._rack_share(row, side) for side in range(2)) / 2 * RACKS_PER_ROW * RACK_KW / 1000.0
        return racks + min(AUX_MW / ROWS, self.p_load / max(1, self._rows_on())) if self._row_on(row) else 0.0

    def _cooling_step(self, dt: float) -> None:
        for i, temp in enumerate(self.cdu_return):
            share = self._rack_share(i // 2, i % 2)
            pump_failed = f"cdu_{i // 2 + 1}_{'ab'[i % 2]}" in self.faults
            if pump_failed:  # the coolant stands still, and what is in the loop takes up the heat
                heat_kw = RACKS_PER_ROW / 2 * RACK_KW * LIQUID_SHARE * share
                temp += heat_kw * dt / (LOOP_LITRES * COOLANT_KJ_PER_LITRE_K)
            elif self._row_on(i // 2):
                temp += (CDU_SUPPLY_C + self._cdu_rise(share) - temp) * dt / CDU_TAU_SEC
            self.cdu_return[i] = temp
            if temp >= RACK_OFF_C:
                self.cdu_racks[i] = 0.0
            elif temp >= RACK_THROTTLE_C:
                self.cdu_racks[i] = min(self.cdu_racks[i], THROTTLE_SHARE)
            elif temp <= RACK_BACK_C and not pump_failed:
                self.cdu_racks[i] = 1.0

    def step(self, dt: float) -> dict[str, Any]:
        tests = self.tests
        if tests and tests.current:
            return self._test_step(tests, dt)
        v_min = v_max = self.v
        if self.controls["running"]:
            dt = min(dt, 0.2)
            for _ in range(round(dt / STEP_SEC)):
                self.time_sec += STEP_SEC
                self._electrical_step(STEP_SEC)
                v_min, v_max = min(v_min, self.v), max(v_max, self.v)
            self.soc = min(1.0, max(0.0, self.soc - self.p_battery * 1000.0 * dt / 3600.0 / BATTERY_KWH))
            settled = junction_c(self.p_sst) if self.v > 500.0 else COOLANT_C
            self.t_junction += (settled - self.t_junction) * (1 - math.exp(-dt / JUNCTION_TAU_SEC))
            self._cooling_step(dt)
        self.last_frame = self._frame(v_min, v_max)
        if tests:
            self.last_frame["sst_tests"] = tests.progress()
        return self.last_frame

    def _test_step(self, tests: SstTests, dt: float) -> dict[str, Any]:
        """Show the SST test case that is being played. The live plant waits meanwhile."""
        if self.controls["running"]:
            tests.step(min(dt, 0.2))
            self.time_sec += min(dt, 0.2)
        frame = self._frame(self.v, self.v)
        if now := tests.moment():
            frame = sst_tests.apply(frame, now)
        self.last_frame = {**frame, "sst_tests": tests.progress()}
        return self.last_frame

    def _refuse_during_test(self) -> None:
        if self.tests and self.tests.current:
            raise ValueError("An SST test is being played. Go back to the live values first")

    # ── Telemetry ───────────────────────────────────────────────────────────

    def _grid(self, p_mw: float) -> tuple[float, float]:
        """35 kV voltage (kV) and current (A) at unity power factor behind the assumed grid."""
        z = V_GRID_KV**2 / (SHORT_CIRCUIT_RATIO * SST_RATED_MW)
        r = z / math.hypot(1.0, GRID_XR)
        x = r * GRID_XR
        kv = V_GRID_KV
        for _ in range(4):
            amps = p_mw * 1000.0 / (math.sqrt(3) * kv)
            drop = math.sqrt(3) * amps / 1000.0
            kv = math.sqrt(V_GRID_KV**2 - (x * drop) ** 2) - r * drop
        return kv, p_mw * 1000.0 / (math.sqrt(3) * kv)

    def _frame(self, v_min: float, v_max: float) -> dict[str, Any]:
        grid_mw = self.p_sst + sst_loss_mw(self.p_sst) if self.sst_on else 0.0
        kv, amps = self._grid(grid_mw) if self.grid_present else (0.0, 0.0)
        behind_incoming = kv if self._closed("hv_incoming") else 0.0
        bus_live = self.v > 500.0
        alarms: list[dict[str, str]] = []
        equipment: dict[str, dict[str, Any]] = {}

        def raise_alarm(equipment_id: str, severity: str, message: str) -> None:
            alarms.append({"equipmentId": equipment_id, "severity": severity, "message": message})
            if equipment[equipment_id]["status"] != "alarm":
                equipment[equipment_id]["status"] = severity

        def add(equipment_id: str, **values: float | bool | str) -> None:
            equipment[equipment_id] = {"status": "nominal", **{
                k: round(v, 1) if isinstance(v, float) else v for k, v in values.items()}}

        grid_kw = grid_mw * 1000.0
        add("grid_line", voltage_v=kv * 1000.0, current_a=amps, power_kw=grid_kw)
        add("arresters", voltage_v=kv * 1000.0)
        add("disconnector", voltage_v=kv * 1000.0, current_a=amps)
        add("grid_metering", voltage_v=kv * 1000.0, current_a=amps, power_kw=grid_kw)
        add("hv_incoming", closed=self._closed("hv_incoming"), voltage_v=kv * 1000.0, current_a=amps)
        add("hv_metering", voltage_v=behind_incoming * 1000.0, current_a=amps, power_kw=grid_kw)
        add("hv_sst", closed=self._closed("hv_sst"), voltage_v=behind_incoming * 1000.0, current_a=amps)
        add("hv_relays", voltage_v=behind_incoming * 1000.0)

        # The links follow the bus through the fixed ratio of the DC-DC stages.
        link_v = self.v * 1490.0 / V_BUS
        for phase in "abc":
            add(f"sst_{phase}", voltage_v=link_v, power_kw=self.p_sst * 1000.0 / 3, temp_c=self.t_junction,
                current_a=amps)
        add("dc_main", voltage_v=self.v, current_a=self.p_sst * 1e6 / self.v if bus_live else 0.0,
            power_kw=self.p_sst * 1000.0)

        for row in range(ROWS):
            on = self._row_on(row)
            shares = [self._rack_share(row, side) for side in range(2)]
            row_kw = self._row_mw(row) * 1000.0
            add(f"dc_feeder_{row + 1}", closed=self._closed(f"dc_feeder_{row + 1}"), voltage_v=self.v,
                current_a=row_kw * 1000.0 / self.v if on else 0.0, power_kw=row_kw)
            for n in range(RACKS_PER_ROW):
                side = n // (RACKS_PER_ROW // 2)
                add(f"rack_{row + 1}_{n + 1:02d}", power_kw=RACK_KW * shares[side] * _rack_spread(row, n),
                    voltage_v=self.v if on else 0.0, temp_c=self.cdu_return[2 * row + side])
            for side in range(2):
                name = f"cdu_{row + 1}_{'ab'[side]}"
                add(name, flow_lpm=CDU_FLOW_LPM if on and name not in self.faults else 0.0, supply_c=CDU_SUPPLY_C,
                    temp_c=self.cdu_return[2 * row + side],
                    power_kw=RACK_KW * RACKS_PER_ROW / 2 * shares[side] * LIQUID_SHARE)

        battery_kw = self.p_battery * 1000.0
        add("dc_battery", closed=self._closed("dc_battery"), voltage_v=self.v,
            current_a=battery_kw * 1000.0 / self.v if bus_live else 0.0, power_kw=battery_kw)
        add("ess_dcdc", voltage_v=self.v if self._closed("dc_battery") else 0.0, power_kw=battery_kw)
        for n in (1, 2):
            add(f"ess_{n}", soc_pct=self.soc * 100.0, power_kw=battery_kw / 2)

        for breaker, name in BREAKERS.items():
            if breaker in self.faults:
                raise_alarm(breaker, "alarm", f"{name} tripped on a fault")
            elif not self._closed(breaker):
                raise_alarm(breaker, "warning", f"{name} is open")
        if not self.grid_present:
            raise_alarm("grid_line", "alarm", "The 35 kV grid supply is lost")
        for i, temp in enumerate(self.cdu_return):
            name, racks = f"cdu_{i // 2 + 1}_{'ab'[i % 2]}", f"racks {i % 2 * 8 + 1} to {i % 2 * 8 + 8} of row {i // 2 + 1}"
            if name in self.faults:
                raise_alarm(name, "alarm", f"Coolant pump failed: no flow to {racks}")
            if self.cdu_racks[i] < 1.0:
                what = "are off: coolant too hot" if self.cdu_racks[i] == 0.0 else "run slower: coolant too hot"
                raise_alarm(name, "alarm", f"{racks[0].upper()}{racks[1:]} {what}")
        other = {f for f in self.faults if f != "grid_line" and f not in BREAKERS and not f.startswith("cdu_")}
        for equipment_id in sorted(other):
            raise_alarm(equipment_id, "alarm", f"Injected fault on {equipment_id} (no effect on the power flow yet)")
        if not bus_live:
            raise_alarm("dc_main", "alarm", "The 800 V bus has no supply: all racks are off")
        elif self.shed < 0.999:
            raise_alarm("dc_main", "warning", f"Supply is short: {self.shed * 100:.0f} % of the load is served")
        if self.soc <= BATTERY_RESERVE:
            raise_alarm("ess_1", "warning", f"Battery is at its reserve of {BATTERY_RESERVE * 100:.0f} %")

        if self.sst_on:
            state = "grid"
        elif bus_live:
            state = "battery"
        else:
            state = "off"
        rack_mw = sum(e["power_kw"] for i, e in equipment.items() if i.startswith("rack_")) / 1000.0
        battery_min = None
        if self.p_battery > 0.05:
            battery_min = round(max(0.0, self.soc - BATTERY_RESERVE) * BATTERY_KWH / (self.p_battery * 1000.0) * 60.0, 1)
        connected = self.grid_present and self._closed("hv_incoming") and self._closed("hv_sst")
        power = {
            "grid_mw": round(grid_mw, 2),
            "sst_mw": round(self.p_sst, 2),
            "battery_mw": round(self.p_battery, 2),
            "load_mw": round(self.p_load, 2),
            "racks_mw": round(rack_mw, 2),
            "loss_kw": round((grid_mw - self.p_sst) * 1000.0),
        }
        return {
            "time_sec": round(self.time_sec, 2),
            "adapter": self.name,
            "world_ids": list(self.world_ids),
            "faults": sorted(self.faults),
            "controls": self._controls_copy(),
            # The fields every world has; a data center has no strip.
            "summary": {
                "entry_gauge_mm": None, "exit_gauge_mm": None, "exit_gauge_error_um": None,
                "line_speed_ms": None, "total_power_mw": power["grid_mw"], "furnace_temp_c": None,
            },
            "datacenter": {
                **power,
                "state": state,
                "restart_sec": round(self.restart_in, 1) if connected and not self.sst_on else None,
                "grid_kv": round(kv, 2),
                "grid_hz": 60.0 if self.grid_present else None,
                "bus_v": round(self.v, 1),
                "bus_min_v": round(v_min, 1),
                "bus_max_v": round(v_max, 1),
                "link_v": round(link_v),
                "junction_c": round(self.t_junction, 1),
                "soc_pct": round(self.soc * 100.0, 1),
                "battery_min": battery_min,
                "served_pct": round(self.shed * 100.0) if bus_live else 0,
                "modules": MODULES,
            },
            "tags": {
                "dc.grid.power": power["grid_mw"],
                "dc.sst.power": power["sst_mw"],
                "dc.battery.power": power["battery_mw"],
                "dc.battery.soc": round(self.soc * 100.0, 1),
                "dc.bus.voltage": round(self.v, 1),
                "dc.sst.junction": round(self.t_junction, 1),
                **{f"dc.row{r + 1}.power": round(equipment[f"dc_feeder_{r + 1}"]["power_kw"] / 1000.0, 2)
                   for r in range(ROWS)},
                **{f"dc.{i}.flow": e["flow_lpm"] for i, e in equipment.items() if i.startswith("cdu_")},
                **{f"dc.{i}.return": e["temp_c"] for i, e in equipment.items() if i.startswith("cdu_")},
            },
            "equipment": equipment,
            "alarms": alarms,
        }
