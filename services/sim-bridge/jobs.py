"""Compute jobs on the rack rows, and a scheduler that plans them together with the power.

Without it (scheduler "off") all rows follow one load profile and a shortage slows every rack alike. With it, each SST
- shifts the training swings of its jobs against each other, so that they do not add up;
- starts jobs one after the other;
- pauses the jobs of the lowest priority when the supply is short, so that the important ones keep running;
- in "budget" also keeps its load so low that the 800 V bus stays up when the grid fails: until the racks have cut their
  power, which takes SHED_DELAY_SEC, only the battery and the bus capacitors feed them.

Assumed: every training job has the same rhythm and the scheduler keeps its phase, the racks follow a power cap within
milliseconds, a paused rack still draws 10 % of its power and keeps the state of its job, and a job slows down in proportion to the power it is not given.
A paused job goes on where it stopped; the work since its last checkpoint, lost when its racks go off, is not counted.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from blocks import BLOCKS, ROWS

MODES = ("off", "priority", "budget")
PRIORITIES = ("high", "normal", "low")
KINDS = ("training", "steady")
IDLE = 0.10  # of a rack's power, when it is paused or has no job
LEAST = 0.20  # speed below which a job is paused
CAP_LEAST = 0.50  # the budget slows a job to this first, and further only when all are there
RAMP_SEC, GAP_SEC = 0.4, 0.4  # a job comes to full power in this time, and the next waits this long
SLOTS = 4  # starting points within one training swing
MOST_JOBS = 60


class Job:
    def __init__(self, number: int, name: str, priority: str, kind: str, rows: int, hours: float | None) -> None:
        self.number, self.name = number, name
        self.priority, self.kind, self.rows, self.hours = priority, kind, rows, hours
        self.done_hours = 0.0  # at full speed
        self.place: tuple[int, ...] = ()  # rows within its SST
        self.slot = 0
        self.grant = 0.0  # speed the supply allows, 0 is paused
        self.speed = 0.0  # what it reaches, with the budget and its machines
        self.off = False  # its racks are switched off, as the supply cannot even feed them idle

    def situation(self) -> tuple[Any, ...]:
        """All but who it is."""
        return tuple(v for k, v in vars(self).items() if k not in ("number", "name"))

    @property
    def rank(self) -> tuple[int, int]:
        return PRIORITIES.index(self.priority), self.number


class Work:
    """The jobs on the rows of one SST."""

    def __init__(self) -> None:
        self.jobs: list[Job] = []
        self.levels = [1.0] * ROWS  # power of each row, as a share of what its racks may take
        self.short_for = self.wait = 0.0

    def situation(self) -> tuple[Any, ...]:
        return tuple(j.situation() for j in self.jobs), tuple(self.levels), self.short_for, self.wait

    def dump(self) -> dict[str, Any]:
        return {**vars(self), "jobs": [dict(vars(j)) for j in self.jobs]}

    def load(self, kept: dict[str, Any]) -> None:
        vars(self).update({k: v for k, v in kept.items() if k != "jobs"})
        self.jobs = []
        for values in kept["jobs"]:
            job = Job(0, "", "low", "steady", 1, None)
            vars(job).update({**values, "place": tuple(values["place"])})
            self.jobs.append(job)

    def follow(self, other: Work) -> None:
        """Take over how the jobs of another SST in the same situation went on, but not who they are."""
        for job, like in zip(self.jobs, other.jobs, strict=True):
            vars(job).update({k: v for k, v in vars(like).items() if k not in ("number", "name")})
        self.levels, self.short_for, self.wait = list(other.levels), other.short_for, other.wait

    def free_rows(self) -> list[int]:
        taken = {r for j in self.jobs for r in j.place}
        return [r for r in range(ROWS) if r not in taken]

    def place(self, job: Job, *, running: bool = False) -> None:
        """Put the job on free rows, with its training swing where the fewest others have theirs."""
        job.place = tuple(self.free_rows()[:job.rows])
        job.slot = min(range(SLOTS), key=lambda s: (sum(j.rows for j in self.jobs if j.slot == s and j.kind == "training"), s))
        job.grant = job.speed = 1.0 if running else 0.0
        self.jobs = sorted([*self.jobs, job], key=lambda j: j.rank)

    def peak_mw(self, row_mw: list[float]) -> float:
        """Power of the racks with all jobs at full speed."""
        busy = {r for j in self.jobs for r in j.place}
        return sum(mw if r in busy else IDLE * mw for r, mw in enumerate(row_mw))

    def share_supply(self, h: float, rack_mw: float, row_mw: list[float], delay: float, bus_ok: bool) -> None:
        """Give each job what the supply can carry, the most important first. Less takes effect after the racks' delay,
        more comes one job at a time."""
        left = rack_mw - IDLE * sum(row_mw)
        off = []
        for job in reversed(self.jobs):
            if left < 0:
                off.append(job)
                left += IDLE * sum(row_mw[r] for r in job.place)
        goals = []
        for job in self.jobs:
            need = (1 - IDLE) * sum(row_mw[r] for r in job.place)
            if job in off or min(row_mw[r] for r in job.place) <= 0:  # it cannot go on without all its rows
                goals.append(0.0)
                continue
            goal = min(1.0, max(0.0, left / need))
            goals.append(goal if goal >= LEAST else 0.0)
            left -= goals[-1] * need
        if any(goal < job.grant - 1e-9 or (job in off and not job.off) for job, goal in zip(self.jobs, goals, strict=True)):
            self.short_for += h
            if self.short_for >= delay:
                for job, goal in zip(self.jobs, goals, strict=True):
                    job.grant, job.off = min(job.grant, goal), job.off or job in off
            return
        self.short_for = 0.0
        self.wait = max(0.0, self.wait - h)
        if self.wait > 0 or not bus_ok:
            return
        for job in self.jobs:
            job.off = job in off
        for job, goal in zip(self.jobs, goals, strict=True):
            if job.grant < goal - 1e-9:
                job.grant = min(goal, job.grant + h / RAMP_SEC)
                if job.grant >= goal - 1e-9:
                    self.wait = GAP_SEC
                return

    def rack_mw(self, h: float, row_mw: list[float], swing: Callable[[int], float], budget_mw: float | None) -> float:
        """Power of the racks now, at most the budget. Counts what the jobs get done."""
        self.levels = [IDLE] * ROWS
        powers = []  # of each job: now, and when idle
        for job in self.jobs:
            size = 0.0 if job.off else sum(row_mw[r] for r in job.place)
            full = swing(job.slot) if job.kind == "training" else 1.0
            powers.append([size * (IDLE + (full - IDLE) * job.grant), IDLE * size])
        empty = IDLE * sum(row_mw[r] for r in self.free_rows())
        over = 0.0 if budget_mw is None else empty + sum(p for p, _ in powers) - budget_mw
        cut = [0.0] * len(powers)
        for least in (CAP_LEAST, 0.0):
            for n in range(len(powers) - 1, -1, -1):
                if over <= 0:
                    break
                more = min(over, max(0.0, (powers[n][0] - powers[n][1]) * (1 - least) - cut[n]))
                cut[n] += more
                over -= more
        for job, (power, idle), less in zip(self.jobs, powers, cut, strict=True):
            size = sum(row_mw[r] for r in job.place)
            job.speed = job.grant * (1 - less / (power - idle)) if power > idle else 0.0
            job.done_hours += job.speed * h / 3600.0
            for r in job.place:
                self.levels[r] = (power - less) / size if size else 0.0
        return sum(level * mw for level, mw in zip(self.levels, row_mw, strict=True))

    def granted_mw(self, row_mw: list[float]) -> float:
        """Power of the racks at full use, as far as the supply allows it."""
        total = IDLE * sum(row_mw[r] for r in self.free_rows())
        for job in self.jobs:
            total += 0.0 if job.off else sum(row_mw[r] for r in job.place) * (IDLE + (1 - IDLE) * job.grant)
        return total


class JobQueue:
    """All jobs of the data center: those on the rows of each SST, those that wait, and the last finished ones."""

    def __init__(self, works: list[Work]) -> None:
        self.works = works
        self.waiting: list[Job] = []
        self.ended: list[dict[str, Any]] = []
        self.last = 0
        # Assumed: every SST starts with four training jobs of one row each.
        for block, work in enumerate(works):
            for name, priority in (("Large model training", "high"), ("Vision model training", "normal"), ("Fine-tuning", "normal"), ("Parameter study", "low")):
                work.place(self._new(f"{name} {block + 1}", priority, "training", 1, None), running=True)

    def _new(self, name: str, priority: str, kind: str, rows: int, hours: float | None) -> Job:
        self.last += 1
        return Job(self.last, name, priority, kind, rows, hours)

    def submit(self, name: str, priority: str, kind: str, rows: int, hours: float | None) -> dict[str, Any]:
        if priority not in PRIORITIES or kind not in KINDS:
            raise ValueError(f"priority must be one of {', '.join(PRIORITIES)}, and kind one of {', '.join(KINDS)}")
        if not 1 <= rows <= ROWS:
            raise ValueError(f"A job takes 1 to {ROWS} rows, as it runs on one SST")
        if hours is not None and not 0 < hours <= 10_000:
            raise ValueError("hours must be more than 0")
        if len(self.waiting) + sum(len(w.jobs) for w in self.works) >= MOST_JOBS:
            raise ValueError(f"The queue holds at most {MOST_JOBS} jobs")
        job = self._new(name.strip(), priority, kind, rows, hours)
        self.waiting = sorted([*self.waiting, job], key=lambda j: j.rank)
        return self._report(job, None)

    def find(self, number: int) -> Job:
        for job in [*self.waiting, *(j for w in self.works for j in w.jobs)]:
            if job.number == number:
                return job
        raise ValueError(f"There is no job {number}")

    def cancel(self, number: int) -> dict[str, Any]:
        job = self.find(number)
        self._remove(job, "cancelled")
        return self.ended[0]

    def _remove(self, job: Job, how: str) -> None:
        self.ended = [{**self._report(job, None), "state": how}, *self.ended][:10]
        self.waiting = [j for j in self.waiting if j is not job]
        for work in self.works:
            work.jobs = [j for j in work.jobs if j is not job]

    def step(self, ready: list[bool]) -> None:
        """Take finished jobs off and start the next, one on each SST at a time. Ready: that SST has power for more."""
        for work in self.works:
            for job in list(work.jobs):
                if job.hours is not None and job.done_hours >= job.hours:
                    self._remove(job, "finished")
        for job in list(self.waiting):
            fits = [w for w, ok in zip(self.works, ready, strict=True) if ok and len(w.free_rows()) >= job.rows and all(j.grant >= 1.0 for j in w.jobs)]
            if not fits:
                continue  # a smaller one behind it may fit
            max(fits, key=lambda w: len(w.free_rows())).place(job)
            self.waiting.remove(job)

    def _report(self, job: Job, block: int | None) -> dict[str, Any]:
        state = "waiting" if block is None else "off" if job.off else "paused" if job.speed <= 0.01 else "slowed" if job.speed < 0.995 else "running"
        return {"id": job.number, "name": job.name, "priority": job.priority, "kind": job.kind, "rows": job.rows, "state": state,
                "on_rows": [(block or 0) * ROWS + r + 1 for r in job.place] if block is not None else [], "sst": block + 1 if block is not None else None,
                "speed_pct": round(job.speed * 100), "done_hours": round(job.done_hours, 2), "hours": job.hours}

    def report(self) -> dict[str, Any]:
        running = [self._report(j, b) for b, w in enumerate(self.works) for j in w.jobs]
        return {"running": running, "waiting": [self._report(j, None) for j in self.waiting], "ended": self.ended,
                # of all rows at full speed
                "compute_pct": round(sum(j["speed_pct"] * j["rows"] for j in running) / (BLOCKS * ROWS), 1)}
