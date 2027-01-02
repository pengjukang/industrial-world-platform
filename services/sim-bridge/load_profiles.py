"""Measured or generated load shapes for the racks, read from text files.

Each file in data/load_profiles is one profile, and its name is the profile's name. A line holds the time in seconds and the
power as a share of the racks' set power, from 0 to 1. The shape is repeated without end, and all rows follow it at the same
moment, which is the hardest case for the grid. The folder is not in the repository, as the shapes may belong to others.
It is read when the service starts.
"""

from __future__ import annotations

import logging
import math
import os
import re
from bisect import bisect_right
from pathlib import Path

logger = logging.getLogger("uvicorn.error")

FOLDER = Path(os.environ.get("FORGEWORLD_SIM_DATA_DIR") or Path(__file__).parent / "data") / "load_profiles"
MOST_BYTES = 5_000_000
MOST_NAME = 40


class LoadProfile:
    def __init__(self, text: str) -> None:
        points = [line.replace(",", " ").replace(";", " ").split() for line in text.splitlines() if line.strip() and not line.startswith("#")]
        if len(points) < 2 or any(len(p) != 2 for p in points):
            raise ValueError("each line needs a time and a power")
        self.times, self.powers = ([float(p[n]) for p in points] for n in (0, 1))
        if not all(math.isfinite(v) for v in (*self.times, *self.powers)) or any(b <= a for a, b in zip(self.times, self.times[1:])):
            raise ValueError("the times must rise from line to line")
        if min(self.powers) < 0 or max(self.powers) > 1:
            raise ValueError("the power must be a share from 0 to 1")
        self.times = [t - self.times[0] for t in self.times]
        # The last value holds for one more step, then the shape begins again.
        self.seconds = self.times[-1] + self.times[-1] - self.times[-2]

    def at(self, t: float) -> float:
        """Between two points the power moves in a straight line."""
        t %= self.seconds
        n = bisect_right(self.times, t)
        if n == len(self.times):
            return self.powers[-1]
        a, b = self.times[n - 1], self.times[n]
        return self.powers[n - 1] + (self.powers[n] - self.powers[n - 1]) * (t - a) / (b - a)


def read(folder: Path) -> dict[str, LoadProfile]:
    found = {}
    for file in sorted(folder.glob("*.txt")):
        try:
            if len(file.stem) > MOST_NAME or file.stat().st_size > MOST_BYTES:
                raise ValueError("the file or its name is too long")
            found[file.stem] = LoadProfile(file.read_text("utf-8-sig"))
        except (OSError, ValueError) as exc:
            logger.warning("Load profile %s is left out: %s", file.name, exc)
    return found


PROFILES = read(FOLDER)


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def called(name: str) -> str | None:
    """The profile's real name, also for "dgx-h100" instead of "DGX H100"."""
    return next((p for p in PROFILES if p == name), None) or next((p for p in PROFILES if _plain(p) == _plain(name)), None)
