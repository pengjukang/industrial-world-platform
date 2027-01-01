"""Compute jobs on the rows, and the scheduler that plans them with the power."""

import asyncio
import json
import unittest
from unittest import mock

import ems_optimizer
import limits
import main
from action_log import ActionLog
from datacenter import AiDatacenter
from jobs import JobQueue, Work


def plant(**controls) -> AiDatacenter:
    sim = AiDatacenter()
    sim.update_controls(controls)
    run(sim, 2)
    return sim


def run(sim: AiDatacenter, seconds: float) -> list[dict]:
    return [sim.step(0.1)["datacenter"] for _ in range(round(seconds * 10))]


def speeds(frame: dict, sst: int = 1) -> list[int]:
    return [j["speed_pct"] for j in frame["jobs"]["running"] if j["sst"] == sst]


class SchedulerTest(unittest.TestCase):
    def test_off_changes_nothing_and_shows_no_jobs(self) -> None:
        frame = run(plant(), 1)[-1]
        self.assertIsNone(frame["jobs"])

    def test_shifted_swings_need_less_power_for_the_same_computing(self) -> None:
        together, shifted = (run(plant(scheduler=mode), 4) for mode in ("off", "priority"))
        peak, swing = (lambda f: max(x["grid_mw"] for x in f)), (lambda f: max(x["grid_mw"] for x in f) - min(x["grid_mw"] for x in f))
        self.assertLess(peak(shifted), 0.9 * peak(together))
        self.assertLess(swing(shifted), 0.1 * swing(together))
        self.assertEqual(shifted[-1]["jobs"]["compute_pct"], 100)
        mean = [sum(x["racks_mw"] for x in f) / len(f) for f in (together, shifted)]
        self.assertAlmostEqual(mean[0], mean[1], delta=0.3)  # shifted, not taken away

    def test_only_the_budget_keeps_the_bus_up_when_the_grid_fails(self) -> None:
        for mode, holds in (("priority", False), ("budget", True)):
            sim = plant(scheduler=mode, load_profile="steady")
            sim.inject_disturbance(equipment_id="grid_line")
            frames = run(sim, 5)
            self.assertEqual(min(f["bus_min_v"] for f in frames) >= 700, holds, mode)
            self.assertGreater(min(f["bus_v"] for f in frames[10:]), 780, mode)
            high, *others = speeds(frames[-1])
            self.assertGreater(high, 40)
            self.assertEqual(others, [0, 0, 0])

    def test_jobs_come_back_one_after_the_other(self) -> None:
        sim = plant(scheduler="priority", load_profile="steady")
        sim.inject_disturbance(equipment_id="grid_line")
        run(sim, 3)
        sim.clear_faults()
        frames = run(sim, 15)
        steps = [b["load_mw"] - a["load_mw"] for a, b in zip(frames, frames[1:], strict=False)]
        self.assertLess(max(steps), 2.5)  # of 26 MW, within 0.1 s
        self.assertEqual(speeds(frames[-1]), [100] * 4)
        first = [next(n for n, f in enumerate(frames) if speeds(f)[i] == 100) for i in range(4)]
        self.assertEqual(first, sorted(first))

    def test_a_row_without_supply_stops_only_its_own_job(self) -> None:
        sim = plant(scheduler="priority")
        sim.update_controls({"breakers": {"dc_feeder_2": False}})
        frame = run(sim, 1)[-1]
        self.assertEqual(speeds(frame), [100, 0, 100, 100])
        self.assertEqual(sim.last_frame["equipment"]["dc_feeder_2"]["power_kw"], 0)

    def test_racks_add_up_to_the_load(self) -> None:
        sim = plant(scheduler="budget")
        frame = sim.last_frame
        racks = sum(e["power_kw"] for i, e in frame["equipment"].items() if i.startswith("rack_")) / 1000
        self.assertAlmostEqual(racks + 3 * 0.5, frame["datacenter"]["load_mw"], delta=0.1)
        self.assertLess(frame["datacenter"]["load_mw"], 19.3)
        rows = [frame["equipment"][f"dc_feeder_{r}"]["power_kw"] for r in (1, 4)]
        self.assertNotAlmostEqual(*rows, delta=100)  # the low priority gives way

    def test_the_same_blocks_are_computed_once_but_keep_their_jobs(self) -> None:
        names = [j["name"] for j in plant(scheduler="priority").last_frame["datacenter"]["jobs"]["running"]]
        self.assertEqual(len(set(names)), 12)

    def test_a_forecast_starts_with_the_jobs_as_they_are(self) -> None:
        sim = plant(scheduler="budget")
        sim.cancel_job(2)
        run(sim, 1)
        state = json.loads(json.dumps(ems_optimizer.snapshot(sim)))
        found = ems_optimizer.trial((state, {"ems_mode": "manual", "battery_mw": 0.0}))
        self.assertLess(found["grid_peak_mw"], 20)
        work = Work()
        work.load(state["blocks"][0]["work"])
        self.assertEqual(work.situation(), sim.blocks[0].work.situation())


class QueueTest(unittest.TestCase):
    def setUp(self) -> None:
        self.works = [Work() for _ in range(3)]
        self.queue = JobQueue(self.works)

    def test_the_most_important_job_that_fits_starts_first(self) -> None:
        low = self.queue.submit("a", "low", "training", 1, None)["id"]
        high = self.queue.submit("b", "high", "training", 1, None)["id"]
        self.queue.step([True] * 3)
        self.assertEqual(len(self.queue.waiting), 2)  # all rows are taken
        self.queue.cancel(5)
        self.queue.step([True, False, True])
        self.assertEqual(len(self.queue.waiting), 2)  # its SST has no power
        self.queue.step([True] * 3)
        self.assertEqual([j.number for j in self.queue.waiting], [low])
        job = self.queue.find(high)
        self.assertEqual((job.place, job.slot, job.grant), ((0,), 0, 0.0))

    def test_a_finished_job_makes_room(self) -> None:
        job = self.queue.find(1)
        job.hours, job.done_hours = 2.0, 2.0
        self.queue.submit("next", "normal", "steady", 1, 1.0)
        self.queue.step([True] * 3)
        self.assertEqual((self.queue.ended[0]["name"], self.queue.ended[0]["state"]), (job.name, "finished"))
        self.assertEqual(self.queue.waiting, [])

    def test_wrong_jobs_are_refused(self) -> None:
        for bad in (("x", "urgent", "training", 1, None), ("x", "low", "game", 1, None), ("x", "low", "steady", 5, None), ("x", "low", "steady", 1, 0.0)):
            self.assertRaises(ValueError, self.queue.submit, *bad)
        self.assertRaises(ValueError, self.queue.cancel, 99)


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        for name, value in (("action_log", ActionLog()), ("sim", AiDatacenter()), ("agent_pace", limits.Pace())):
            patcher = mock.patch.object(main, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_people_and_agents_handle_jobs(self) -> None:
        agent = mock.Mock(headers={main.AGENT_HEADER: "agent"})
        added = asyncio.run(main.submit_job(main.JobRequest(name="Evaluation", rows=2), agent))["job"]
        self.assertEqual(added["state"], "waiting")
        with self.assertRaises(main.HTTPException) as caught:
            asyncio.run(main.cancel_job(1, agent))
        self.assertEqual(caught.exception.status_code, 403)
        asyncio.run(main.cancel_job(2, agent))
        self.assertIsNone(asyncio.run(main.handle_client_message('{"type": "cancel_job", "id": 1}')))
        self.assertIn("no job 1", asyncio.run(main.handle_client_message('{"type": "cancel_job", "id": 1}'))["message"])
        self.assertIsNone(asyncio.run(main.handle_client_message('{"type": "submit_job", "name": "x", "priority": "high"}')))
        self.assertEqual([j["name"] for j in main.get_jobs()["waiting"]], ["x", "Evaluation"])


if __name__ == "__main__":
    unittest.main()
