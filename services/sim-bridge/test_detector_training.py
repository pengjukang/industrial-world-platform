import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

import condition
import plant_watch
from datacenter import AiDatacenter
from detector_training import Training, verdict

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import trainer


def score(named: int, false: int) -> dict:
    return {"plants": 30, "faults": 100, "named_right": named, "runs_with_false_alarm": false, "runs": 200,
            "by_kind": {"sag": {"runs": 100, "noticed": named, "named_right": named}, "dispatch": {"runs": 100, "false_alarms": false}}}


class TrainingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.place = tempfile.TemporaryDirectory()
        self.addCleanup(self.place.cleanup)
        root = Path(self.place.name)
        (root / "came").mkdir()
        (root / "came/weights.npz").write_text("came")
        self.folder, self.reloaded = root / "training", []
        self.training = Training(self.folder, {"sst_cases": root / "came", "plant": root / "none"},
                                 {n: lambda n=n: self.reloaded.append(n) for n in ("sst_cases", "plant")})

    def candidate(self, number: str, named: int = 90) -> None:
        place = self.folder / "candidate/sst_cases"
        place.mkdir(parents=True)
        (place / "weights.npz").write_text(number)
        (place / "report.json").write_text('{"classes": {}}')
        (place / "comparison.json").write_text(json.dumps({"id": number, "trained_at": "2027-01-01T12:00:00+00:00", "new": score(named, 1), "in_use": score(80, 1)}))

    def weights(self) -> str:
        return (self.training.in_use("sst_cases") / "weights.npz").read_text()

    def test_an_order_waits_for_the_worker_and_can_be_taken_back(self) -> None:
        self.assertEqual(self.training.order("plant", "existing")["state"], "waiting")
        with self.assertRaises(ValueError):
            self.training.order("plant", "existing")
        self.training.stop()
        self.assertEqual(self.training.status()["state"], "not run")
        with self.assertRaises(ValueError):
            self.training.stop()

    def test_a_network_is_used_only_when_told_and_the_old_one_comes_back(self) -> None:
        self.candidate("first")
        self.assertEqual(self.weights(), "came")
        found = self.training.report()["networks"]["sst_cases"]
        self.assertTrue(found["candidate"]["better"])
        self.assertEqual(found["candidate"]["by_kind"]["new"], {"sag": [90, 100]})
        with self.assertRaises(ValueError):
            self.training.use("sst_cases", "another")
        self.training.use("sst_cases", "first")
        self.assertEqual(self.weights(), "first")
        self.assertEqual(json.loads((self.training.in_use("sst_cases") / "report.json").read_text())["fresh_plants"]["named_right"], 90)
        self.candidate("second")
        self.training.use("sst_cases", "second")
        self.assertEqual(self.weights(), "second")
        self.training.back("sst_cases")
        self.assertEqual(self.weights(), "first")
        self.training.back("sst_cases")
        self.assertEqual(self.weights(), "came")
        with self.assertRaises(ValueError):
            self.training.back("sst_cases")
        self.assertEqual(self.reloaded, ["sst_cases"] * 4)

    def test_more_false_alarms_are_not_simply_better(self) -> None:
        self.assertTrue(verdict(score(90, 1), score(80, 1))[0])
        self.assertIn("Mixed", verdict(score(90, 5), score(80, 1))[1])
        self.assertIn("No better", verdict(score(80, 1), score(80, 1))[1])

    def test_the_worker_reports_a_failure_and_obeys_a_stop(self) -> None:
        self.training.order("plant", "existing")
        runs, trainer.RUNS = trainer.RUNS, {"plant": (self.folder / "missing.py", "--runs", [("plant", 0, 2)])}
        self.addCleanup(setattr, trainer, "RUNS", runs)
        trainer.work(self.folder)
        status = self.training.status()
        self.assertEqual(status["state"], "failed", status)
        self.assertIn("missing.py", status["error"])
        slow = self.folder / "slow.py"
        slow.write_text("import time\nprint('run', flush=True)\ntime.sleep(60)\n")
        job = trainer.Job({"id": "x", "network": "plant"}, self.folder)
        with self.assertRaises(trainer.Stopped):
            job.run(sys.executable, slow, heard=lambda line: (self.folder / "stop").touch())


class PlantWatchTest(unittest.TestCase):
    def watch(self, fault: tuple[str, str] | None, seconds: int = 150) -> tuple[plant_watch.PlantWatch, condition.ConditionHistory]:
        sim, history, watch = AiDatacenter(), condition.ConditionHistory(), plant_watch.PlantWatch()
        watch.load(plant_watch.FOLDER)
        sim.update_controls({"battery_mw": 6.0, "load_profile": "steady"})
        if fault:
            sim.inject_disturbance(equipment_id=fault[0], kind=fault[1])
        for _ in range(seconds):
            frame = sim.step(0.1)
            for _ in range(10):  # the machines settle within seconds, so one step stands for a second here
                history.add(frame["equipment"])
                watch.look(history)
        return watch, history

    def test_nothing_is_said_without_two_minutes_of_values(self) -> None:
        if not plant_watch.net.WEIGHTS.exists():
            self.skipTest("not trained")
        self.assertEqual(self.watch(None, 20)[0].report()["state"], "starting")

    def test_an_untrained_detector_says_so(self) -> None:
        watch = plant_watch.PlantWatch()
        with tempfile.TemporaryDirectory() as empty:
            watch.load(Path(empty))
        watch.look(condition.ConditionHistory())
        self.assertEqual(watch.report()["state"], "not trained")

    def test_signals_are_recorded_values(self) -> None:
        for kind, signals in plant_watch.net.SIGNALS.items():
            self.assertLessEqual(set(signals), set(condition.SIGNALS[kind]))
            self.assertLessEqual(set(signals), set(plant_watch.net.NOISE))

    def test_bad_cooling_of_an_sst_is_seen_by_its_rule(self) -> None:
        history = self.watch(("sst_2", "cooling"), 70)[1]
        found = history.inspect("sst", 1)
        self.assertEqual([u["state"] for u in found["units"]], ["normal", "act", "normal"])
        self.assertAlmostEqual(found["units"][1]["junction_rise_times_usual"], 1.3, delta=0.05)


if __name__ == "__main__":
    unittest.main()
