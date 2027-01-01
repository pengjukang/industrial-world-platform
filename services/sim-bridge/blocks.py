"""The AI data center's three power blocks: each is one SST with its own 800 V bus, battery and hall of four rack rows."""

from __future__ import annotations

import re

BLOCKS = 3
ROWS, RACKS_PER_ROW = 4, 16  # of one block
CONTAINERS = 2
_ONE_EACH = {"hv_sst", "sst", "dc_main", "dc_battery", "ess_dcdc"}
_NUMBERED = {"dc_feeder": ROWS, "rack": ROWS, "cdu": ROWS, "ess": CONTAINERS}


def global_id(name: str, block: int) -> str:
    """A machine's id in the plant, from its name within a block (1, 2 or 3). Shared 35 kV equipment keeps its name."""
    if name in _ONE_EACH:
        return f"{name}_{block}"
    if (m := re.fullmatch(r"(dc_feeder|rack|cdu|ess)_(\d+)(_\w+)?", name)) and m[1] in _NUMBERED:
        return f"{m[1]}_{int(m[2]) + (block - 1) * _NUMBERED[m[1]]}{m[3] or ''}"
    return name


def block_of(equipment_id: str) -> int | None:
    """The block a machine of the plant belongs to, or None for the shared 35 kV equipment."""
    if (m := re.fullmatch(r"(hv_sst|sst|dc_main|dc_battery|ess_dcdc)_(\d+)", equipment_id)):
        return int(m[2])
    if (m := re.fullmatch(r"(dc_feeder|rack|cdu|ess)_(\d+)(_\w+)?", equipment_id)):
        return (int(m[2]) - 1) // _NUMBERED[m[1]] + 1
    return None
