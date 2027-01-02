import tempfile
import unittest
from pathlib import Path
from unittest import mock

import load_profiles
from datacenter import AiDatacenter
from load_profiles import LoadProfile, read

SHAPE = LoadProfile("5 1.0\n6 1.0\n7 0.2\n8 0.2\n")  # a file need not begin at 0


class LoadProfilesTest(unittest.TestCase):
    def test_a_shape_is_followed_and_repeats(self):
        for t, power in ((0, 1.0), (1.5, 0.6), (2.5, 0.2), (3.9, 0.2), (4.0, 1.0), (401.5, 0.6)):
            self.assertAlmostEqual(SHAPE.at(t), power, msg=str(t))

    def test_wrong_files_are_left_out(self):
        with tempfile.TemporaryDirectory() as name:
            for file, text in {"good one": "0,0.5\n0.1,1\n", "empty": "", "words": "time power\n0 1\n", "too high": "0 1\n1 1.2\n",
                               "backwards": "1 1\n0 1\n", "nan": "0 nan\n1 1\n"}.items():
                (Path(name) / f"{file}.txt").write_text(text)
            with self.assertLogs("uvicorn.error", "WARNING") as logs:
                self.assertEqual(list(read(Path(name))), ["good one"])
            self.assertEqual(len(logs.output), 5)
        self.assertEqual(read(Path("/nowhere")), {})

    def test_the_racks_follow_it(self):
        with mock.patch.dict(load_profiles.PROFILES, {"Test Shape 1": SHAPE}, clear=True):
            sim = AiDatacenter()
            self.assertEqual(sim.last_frame["datacenter"]["load_profiles"], ["training", "steady", "Test Shape 1"])
            self.assertEqual(sim.update_controls({"load_profile": "test-shape-1"})["load_profile"], "Test Shape 1")
            loads = [sim.step(0.1)["datacenter"]["load_mw"] for _ in range(80)]
            self.assertAlmostEqual(min(loads) / max(loads), 0.2, delta=0.06)  # pumps and fans stay on
            self.assertEqual(sim.last_frame["datacenter"]["served_pct"], 100)
            with self.assertRaisesRegex(ValueError, "training, steady, Test Shape 1"):
                sim.update_controls({"load_profile": "other"})


if __name__ == "__main__":
    unittest.main()
