"""Fixed limits for what an AI agent may do to the live data center.

They hold whatever a model says and whatever a person has approved in the chat, because they are checked here, where the
command arrives. People at the Studio's own controls are not bound by them. They can only be changed in this file.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from blocks import BLOCKS, ROWS

if TYPE_CHECKING:
    from jobs import Job
    from datacenter import AiDatacenter, PowerBlock

MOST_ROWS_OPEN = 1
MOST_BATTERIES_OPEN = 1
LEAST_RESERVE_PCT = 40.0
LEAST_CHARGE_PCT = 30.0
BATTERY_COUNTS_ABOVE = 0.25  # charge; with less it does not count as a supply
MOST_CHANGES, CHANGES_SEC = 10, 300.0

TEXT = [
    "No breaker may be opened, and no load added, when the supply that is left cannot carry the load of an SST.",
    f"At most {MOST_ROWS_OPEN} row of racks with load may be switched off at a time.",
    f"At most {MOST_BATTERIES_OPEN} battery may be disconnected at a time.",
    f"The battery reserve stays at {LEAST_RESERVE_PCT:g} % or more.",
    f"No discharge by hand when a battery has less than {LEAST_CHARGE_PCT:g} % charge.",
    "The grid limit may not be lower than the plant's present average need, as the batteries would run down to their reserve.",
    "A job of high priority may not be cancelled.",
    f"At most {MOST_CHANGES} changes in {CHANGES_SEC / 60:g} minutes.",
]


class Refused(ValueError):
    """A limit forbids this to an agent."""


def _short_of_supply(block: PowerBlock, controls: Mapping[str, Any]) -> float:
    """Share of the block's load that would be served with these controls."""
    from datacenter import SHED_MARGIN, SST_RATED_MW

    closed = controls["breakers"]
    grid = block.grid_present and closed["hv_incoming"] and closed[block.id("hv_sst")]
    battery = closed[block.id("dc_battery")] and block.soc > BATTERY_COUNTS_ABOVE
    supply = (SST_RATED_MW if grid else 0.0) + (block.discharge_mw if battery else 0.0)
    before = block.controls
    block.controls = controls  # type: ignore[assignment]  # only for this calculation, in the same thread
    try:
        need = block.rated_demand_mw()
    finally:
        block.controls = before
    return 1.0 if need <= 0.01 else min(1.0, supply * SHED_MARGIN / need)


def check(sim: AiDatacenter, patch: Mapping[str, Any]) -> None:
    """Raises Refused with every reason when an agent may not make this change."""
    now = sim.controls
    after = {**now, **{k: v for k, v in patch.items() if k != "breakers"}, "breakers": {**now["breakers"], **patch.get("breakers", {})}}
    opened = [b for b, closed in patch.get("breakers", {}).items() if not closed and now["breakers"].get(b)]
    why = []

    if opened or {"rack_load_pct", "load_profile", "breakers"} & patch.keys():
        for block in sim.blocks:
            share, present = _short_of_supply(block, after), _short_of_supply(block, now)
            if share < 1.0 and share < present - 1e-6:
                why.append(f"SST {block.number}: the supply that is left carries only {share * 100:.0f} % of its load")
    if any(b.startswith("dc_feeder_") for b in opened):
        dark = [r for r in range(1, BLOCKS * ROWS + 1) if not after["breakers"][f"dc_feeder_{r}"]]
        if len(dark) > MOST_ROWS_OPEN and after["rack_load_pct"] > 0:
            why.append(f"{len(dark)} rows would be off at the same time, at most {MOST_ROWS_OPEN} may be")
    if any(b.startswith("dc_battery_") for b in opened):
        off = [b for b in range(1, BLOCKS + 1) if not after["breakers"][f"dc_battery_{b}"]]
        if len(off) > MOST_BATTERIES_OPEN:
            why.append(f"{len(off)} batteries would be disconnected, at most {MOST_BATTERIES_OPEN} may be")
    if patch.get("reserve_pct", 100.0) < LEAST_RESERVE_PCT:
        why.append(f"a reserve of {patch['reserve_pct']:g} % is below {LEAST_RESERVE_PCT:g} %")
    lowest = min(b.soc for b in sim.blocks) * 100
    if after["ems_mode"] == "manual" and patch.get("battery_mw", 0.0) > 0 and lowest < LEAST_CHARGE_PCT:
        why.append(f"a battery has only {lowest:.0f} % charge, and below {LEAST_CHARGE_PCT:g} % it is kept for an outage")
    if after["ems_mode"] == "limit_grid" and {"ems_mode", "grid_limit_mw"} & patch.keys():
        from datacenter import sst_loss_mw

        need = sum(b.load_average + sst_loss_mw(b.load_average) for b in sim.blocks)
        if after["grid_limit_mw"] < need:
            why.append(f"a grid limit of {after['grid_limit_mw']:g} MW is below the present average need of {need:.1f} MW")
    if why:
        raise Refused(f"Not allowed for an agent: {'; '.join(why)}. Nothing was changed. A person can still do it with the controls in the Studio")


def check_cancel(job: Job) -> None:
    if job.priority == "high":
        raise Refused(f"Not allowed for an agent: job {job.number} ({job.name}) has high priority. A person can cancel it in the Studio")


class Pace:
    """Stops an agent that changes the plant again and again."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock, self.times = clock, deque[float]()

    def check(self) -> None:
        while self.times and self.clock() - self.times[0] > CHANGES_SEC:
            self.times.popleft()
        if len(self.times) >= MOST_CHANGES:
            wait = CHANGES_SEC - (self.clock() - self.times[0])
            raise Refused(f"Not allowed for an agent: {MOST_CHANGES} changes in {CHANGES_SEC / 60:g} minutes are the most. The next one is possible in {wait:.0f} s")

    def count(self) -> None:
        self.times.append(self.clock())
