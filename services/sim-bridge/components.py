"""The battery's DC/DC converter, its battery management system (BMS) and the coolant distribution units (CDUs).

Small physical models, so that a fault shows in what would be measured before it costs load. All numbers are typical
assumptions, not a maker's data.
"""

from __future__ import annotations

import math
from typing import Any

# Faults that can be caused; the first of each is the one meant when no kind is named.
FAULT_KINDS = {
    "sst": {"cooling": "its semiconductors are cooled badly; nothing trips, they only run hotter"},
    "ess_dcdc": {"module": "one of its four power modules stops", "cooling": "its heat sinks no longer cool well"},
    "ess": {"cell": "one cell gets six times the resistance", "cooling": "the cooling of the container nearly stops"},
    "cdu": {"pump": "the coolant pump stops", "strainer": "the strainer clogs within three minutes"},
}

# SST: how much further its junctions rise above the coolant
SST_BAD_COOLING = 1.3

# DC/DC converter: four bidirectional modules side by side
DCDC_MODULES = 4
DCDC_MODULE_MW = 0.625
DCDC_COOLANT_C = 35.0
DCDC_K_PER_KW = 6.0
DCDC_BAD_COOLING = 2.2
DCDC_TAU_SEC = 15.0
DCDC_HOT_C = 110.0
DCDC_DERATE_C = (120.0, 145.0)

# A battery container: six racks side by side, each 208 LFP cells of 52 Ah in series
CONTAINER_MW = 1.25
CONTAINER_KWH = 1.5e9 / 3.6e6 / 2
RACKS, CELLS = 6, 208
CELL_OHM = 0.0005
WEAK_CELL_FACTOR = 6.0
CELL_J_PER_K = 1210.0
CELL_W_PER_K = 2.0
BAD_COOLING_SHARE = 0.12
BATTERY_COOLANT_C = 25.0
CELL_V = (2.50, 3.65)
CELL_SPREAD_V = 0.15
SPREAD_HOLD_SEC = 30.0
CELL_WARM_C = 50.0
CELL_DERATE_C = (55.0, 65.0)
CELL_BACK_C = 45.0
WEAK_CELL, ANY_CELL = "rack 3, cell 117", "rack 5, cell 42"

# CDU: the pump speeds up to hold the flow, until it is at full speed
STRAINER_KPA = 30.0
LOOP_KPA = 150.0
PUMP_PCT = 70.0
CLOGGED = 23.0  # times more resistance at the end
CLOG_SEC = 180.0
STRAINER_WATCH = 3.0

# Fields that only these models fill in
DETAILS = frozenset((
    "battery_v", "loss_kw", "modules_on", "limit_kw", "pack_v", "string_a", "cell_avg_mv", "cell_min_mv", "cell_max_mv",
    "cell_max_c", "cell_avg_c", "cooling_kw", "worst_cell", "online", "throughput_kwh", "pump_pct", "strainer_kpa",
))


def kind_of(equipment_id: str) -> str | None:
    """Which family of machines with faults of their own a machine belongs to."""
    return next((k for k in FAULT_KINDS if equipment_id.startswith(f"{k}_")), None)


def fault_name(equipment_id: str, kind: str | None) -> str:
    """How a fault is kept: the machine, and its kind unless that is the usual one."""
    kinds = list(FAULT_KINDS.get(kind_of(equipment_id) or "", {}))
    if kind is None or (kinds and kind == kinds[0]):
        return equipment_id
    if kind not in kinds:
        raise ValueError(f"{equipment_id} has no fault of the kind '{kind}'. Kinds: {', '.join(kinds) or 'none, leave it out'}")
    return f"{equipment_id}:{kind}"


def _derate(temp: float, band: tuple[float, float]) -> float:
    return min(1.0, max(0.0, (band[1] - temp) / (band[1] - band[0])))


class Converter:
    def __init__(self) -> None:
        self.temp = DCDC_COOLANT_C + DCDC_K_PER_KW * self.module_loss_kw(0.0)
        self.modules = DCDC_MODULES

    @staticmethod
    def module_loss_kw(mw: float) -> float:
        return 1.5 + 9.0 * mw + 6.6 * mw * mw

    def loss_kw(self, mw: float) -> float:
        return self.modules * self.module_loss_kw(abs(mw) / self.modules)

    @property
    def limit_mw(self) -> float:
        return self.modules * DCDC_MODULE_MW * _derate(self.temp, DCDC_DERATE_C)

    def step(self, dt: float, mw: float, module_off: bool, bad_cooling: bool) -> None:
        self.modules = DCDC_MODULES - module_off
        k_per_kw = DCDC_K_PER_KW * (DCDC_BAD_COOLING if bad_cooling else 1.0)
        settled = DCDC_COOLANT_C + k_per_kw * self.loss_kw(mw) / self.modules
        self.temp += (settled - self.temp) * (1 - math.exp(-dt / DCDC_TAU_SEC))


class Container:
    """A battery container as its BMS sees it."""

    def __init__(self, soc: float) -> None:
        self.soc = soc
        self.avg_c = self.max_c = BATTERY_COOLANT_C + 2.0
        self.online = True
        self.weak = False
        self.cooling = 1.0
        self.spread_hold = 0.0
        self.throughput_kwh = 0.0
        self.mw = 0.0

    @property
    def open_circuit_v(self) -> float:
        return 3.17 + 0.17 * self.soc

    @property
    def cell_a(self) -> float:
        """Current of a rack and so of each of its cells; discharging is positive."""
        return self.mw * 1e6 / (RACKS * CELLS * self.open_circuit_v) if self.online else 0.0

    @property
    def worst_ohm(self) -> float:
        return CELL_OHM * (WEAK_CELL_FACTOR if self.weak else 1.05)

    def cell_volts(self) -> tuple[float, float, float]:
        """Mean, lowest and highest. Cells differ by a few millivolts even at rest."""
        mean, worst = (self.open_circuit_v - self.cell_a * r for r in (CELL_OHM, self.worst_ohm))
        return mean, min(mean - 0.004, worst), max(mean + 0.004, worst)

    def limit_mw(self, charging: bool) -> float:
        if not self.online:
            return 0.0
        room = CELL_V[1] - self.open_circuit_v if charging else self.open_circuit_v - CELL_V[0]
        by_voltage = room / self.worst_ohm * RACKS * CELLS * self.open_circuit_v / 1e6
        return min(CONTAINER_MW, by_voltage) * _derate(self.max_c, CELL_DERATE_C)

    def step(self, dt: float, mw: float, weak: bool, bad_cooling: bool) -> None:
        self.mw, self.weak, self.cooling = mw, weak, BAD_COOLING_SHARE if bad_cooling else 1.0
        if self.online:
            self.soc = min(1.0, max(0.0, self.soc - mw * 1000.0 * dt / 3600.0 / CONTAINER_KWH))
            self.throughput_kwh += abs(mw) * 1000.0 * dt / 3600.0
        heat = self.cell_a**2
        carried = CELL_W_PER_K * self.cooling
        self.avg_c += (heat * CELL_OHM - carried * (self.avg_c - BATTERY_COOLANT_C)) * dt / CELL_J_PER_K
        self.max_c += (heat * self.worst_ohm - carried * (self.max_c - BATTERY_COOLANT_C)) * dt / CELL_J_PER_K
        mean, low, high = self.cell_volts()
        apart = max(mean - low, high - mean) > CELL_SPREAD_V
        self.spread_hold = SPREAD_HOLD_SEC if apart else max(0.0, self.spread_hold - dt)
        if self.max_c >= CELL_DERATE_C[1]:
            self.online = False
        elif self.max_c <= CELL_BACK_C and not weak and not bad_cooling:
            self.online = True

    @property
    def cooling_kw(self) -> float:
        return CELL_W_PER_K * self.cooling * (self.avg_c - BATTERY_COOLANT_C) * RACKS * CELLS / 1000.0

    def report(self) -> dict[str, Any]:
        mean, low, high = self.cell_volts()
        return {
            "soc_pct": self.soc * 100.0, "power_kw": self.mw * 1000.0, "online": self.online, "pack_v": mean * CELLS,
            "string_a": self.cell_a, "cell_avg_mv": round(mean * 1000), "cell_min_mv": round(low * 1000), "cell_max_mv": round(high * 1000),
            "cell_avg_c": self.avg_c, "cell_max_c": self.max_c, "cooling_kw": self.cooling_kw,
            "worst_cell": WEAK_CELL if self.weak else ANY_CELL,
            "limit_kw": self.limit_mw(False) * 1000.0, "throughput_kwh": self.throughput_kwh,
        }


class CoolantLoop:
    """Pump and strainer of a CDU."""

    def __init__(self) -> None:
        self.clogged = 0.0  # 0 clean to 1

    def step(self, dt: float, clogging: bool) -> None:
        self.clogged = min(1.0, self.clogged + dt / CLOG_SEC) if clogging else 0.0  # cleaned with the repair

    @property
    def _strainer(self) -> float:
        return STRAINER_KPA * (1 + CLOGGED * self.clogged)

    @property
    def flow(self) -> float:
        """Share of the rated flow that the pump still reaches."""
        return min(1.0, math.sqrt((LOOP_KPA + STRAINER_KPA) / (PUMP_PCT / 100) ** 2 / (LOOP_KPA + self._strainer)))

    @property
    def pump_pct(self) -> float:
        return PUMP_PCT * self.flow * math.sqrt((LOOP_KPA + self._strainer) / (LOOP_KPA + STRAINER_KPA))

    @property
    def strainer_kpa(self) -> float:
        return self._strainer * self.flow**2

    @property
    def resistance(self) -> float:
        """Of the strainer, compared with a clean one."""
        return self._strainer / STRAINER_KPA
