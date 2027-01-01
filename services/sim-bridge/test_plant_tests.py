"""The tests of the whole data center: the cases themselves, the runner and the player."""

import tempfile
import time
import unittest
from pathlib import Path

import datacenter
import plant_tests
from plant_tests import CASES, Bench, PlantTests, Result, compute, thinned


class CasesTest(unittest.TestCase):
    def test_every_case_can_be_drawn_and_names_real_machines(self) -> None:
        plant = datacenter.AiDatacenter()
        for case in CASES.values():
            self.assertTrue({k for _, keys in case.panels for k in keys} <= plant_tests.SIGNALS.keys())
            self.assertTrue({m for e in case.events for m in e[3]} <= plant.last_frame["equipment"].keys())
            self.assertTrue(all(e[0] < case.t_end for e in case.events))

    def test_loss_of_one_sst(self) -> None:
        found = compute("PLANT_SST_LOST")
        at = next(n for n, t in enumerate(found["cols"]["t"]) if t >= 20)
        self.assertLess(found["cols"]["sst2"][at], 60)
        self.assertEqual({found["cols"][k][at] for k in ("sst1", "sst3")}, {100})
        self.assertEqual(found["cols"]["served_pct"][-1], 100)
        self.assertIn("No alarm elsewhere", [text for ok, text in found["check"] if ok])

    def test_checks_fail_when_something_is_wrong(self) -> None:
        r = Result({"t": [1.0, 2.0], "bus_min_v": [800, 690], "bus_max_v": [800, 800], "served_pct": [100, 50]}, [(1.0, "cdu_1_a", "alarm", "hot")])
        r.bus()
        r.served_after(0, 1)
        r.quiet()
        r.alarm("grid_line", "lost", 0, 1)
        self.assertEqual([ok for ok, _ in r.checks], [False] * 4)

    def test_thinning_keeps_the_extremes(self) -> None:
        values = [0.0] * 5000
        values[1234], values[1235] = -7.0, 9.0
        out = thinned({"t": [n / 10 for n in range(5000)], "x": values})
        self.assertEqual((min(out["x"]), max(out["x"]), len(out["x"])), (-7.0, 9.0, len(out["t"])))
        self.assertLessEqual(len(out["t"]), plant_tests.RECORD_MAX + 2)


class RunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.tests = PlantTests(self.folder)
        self.addCleanup(self.tests.stop)
        self.plant = datacenter.AiDatacenter()
        self.plant.plant_tests = self.tests

    def test_a_case_is_computed_and_kept(self) -> None:
        self.tests.start(["PLANT_LOAD_STEPS"])
        self.assertEqual(self.tests.status("PLANT_LOAD_STEPS"), "computing")
        deadline = time.monotonic() + 60
        while self.tests.progress()["done"] < 1 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.tests.progress()["passed"], 1)
        self.assertTrue(PlantTests(self.folder).result("PLANT_LOAD_STEPS")["passed"])

    def test_unknown_cases_are_refused(self) -> None:
        for act in (lambda: self.tests.start(["NOPE"]), lambda: self.tests.play("NOPE"), lambda: self.tests.set_speed(50)):
            self.assertRaises(ValueError, act)

    def test_playing_shows_the_case_and_leaves_the_live_plant_alone(self) -> None:
        live = self.plant.time_sec
        self.tests.play("PLANT_SST_LOST")
        self.tests.set_speed(5)
        for _ in range(25):
            frame = self.plant.step(0.1)
        self.assertEqual(frame["faults"], ["hv_sst_2"])
        self.assertEqual(frame["system_test"]["on"], [["hv_sst_2", "SST 2 trips"]])
        self.assertEqual((self.plant.time_sec, self.plant.faults), (live, set()))
        with self.assertRaisesRegex(ValueError, "being played"):
            self.plant.update_controls({"rack_load_pct": 50.0})
        self.plant.update_controls({"running": False})
        t = frame["system_test"]["t"]
        self.assertEqual(self.plant.step(0.1)["system_test"]["t"], t)
        self.tests.leave()
        self.plant.update_controls({"running": True})
        self.assertNotIn("system_test", self.plant.step(0.1))

    def test_the_live_values_return_after_the_end(self) -> None:
        self.tests.play("PLANT_LOAD_STEPS")
        self.tests.bench.step()
        self.tests.bench.case = plant_tests.Case("short", "", 0.1, (), lambda r: None, ())
        frames = [self.plant.step(0.1) for _ in range(160)]
        self.assertEqual(frames[0]["system_test"]["state"], "finished")
        self.assertNotIn("system_test", frames[-1])


if __name__ == "__main__":
    unittest.main()
