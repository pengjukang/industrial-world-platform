"""The neural fault detector: its rule for showing a fault, and its way through recorded and played cases."""

import unittest
from unittest import mock

import numpy as np

import detection
from detection import Companion, net
from test_sst_tests import first_moments

from sst_tests import Run


def run_of(records: int) -> Run:
    """The first 10 ms of a real case, repeated."""
    run = Run("DC_SHORT_FULL")
    for n in range(records):
        moment = first_moments[n % len(first_moments)]
        run.add({**moment, "row": {**moment["row"], "t": (n + 1) * net.SAMPLE_SEC}})
    run.status = "done"
    return run


class AlarmTest(unittest.TestCase):
    def test_a_fault_must_lead_for_a_while(self) -> None:
        sure, unsure = np.array([0.0, 0.95, 0.05]), np.array([0.3, 0.4, 0.3])
        normal = np.array([0.97, 0.02, 0.01])
        rows = [sure, sure, normal, sure, sure, sure, unsure, *[np.array([0.6, 0.3, 0.1])] * net.CLEAR_HOLD]
        self.assertEqual(net.shown(np.array(rows), 0.9, 3).tolist(), [0, 0, 0, 0, 0, *[1] * (net.CLEAR_HOLD + 1), 0])


class NetworkTest(unittest.TestCase):
    def test_a_short_circuit_unbalances_the_power(self) -> None:
        run = run_of(60)
        cols = {k: np.array(run.cols[k]) for k in ("t", *net.SIGNALS)}
        calm = net.channels(cols)
        self.assertEqual(calm.shape, (len(net.SIGNALS) + len(net.PHYSICS), 60))
        self.assertTrue(np.isfinite(calm).all())
        cols["vbus"] = np.linspace(800, 600, 60)  # the bus empties although supply and load stay the same
        row = len(net.SIGNALS) + net.PHYSICS.index("dc_power_balance")
        missing_mw = 5 * (net.channels(cols)[row, 1:].mean() - calm[row, 1:].mean())
        self.assertAlmostEqual(missing_mw, 0.5 * net.BUS_STORAGE_F * (800**2 - 600**2) / 0.0295 / 1e6, delta=0.05)

    def test_it_names_every_class_and_adds_up(self) -> None:
        self.assertEqual(set(net.NAMES), set(net.CLASSES))
        p = detection.detector.probabilities(net.windows(net.channels(run_of(60).cols)))
        self.assertEqual(p.shape, (21, len(net.CLASSES)))
        np.testing.assert_allclose(p.sum(1), 1, atol=1e-6)


class PlayedCaseTest(unittest.TestCase):
    def test_along_the_way_and_afterwards_agree(self) -> None:
        run = run_of(160)
        cols = {k: run.cols[k] for k in ("t", *net.SIGNALS)}
        _, verdict, _ = detection.detector.watch(cols)
        companion = Companion()
        self.assertIsNone(companion.at(run, 10))
        for index in range(41, 160, 7):
            shown = companion.at(run, index)
            self.assertEqual(shown["kind"], net.CLASSES[verdict[index - net.WINDOW + 1]], index)
        self.assertEqual(companion.at(run, 60)["kind"], net.CLASSES[verdict[60 - net.WINDOW + 1]])  # wound back

    def test_the_findings_cover_the_whole_case(self) -> None:
        found = detection.of_run(run_of(100))
        self.assertEqual((found["verdicts"][0]["from_ms"], found["verdicts"][-1]["to_ms"]), (20.0, 50.0))

    def test_reliability_is_that_of_the_fault_on_fresh_plants(self) -> None:
        found = detection._reliability({"Earth fault on the 800 V side", "Normal"})
        self.assertEqual(found["faults"], detection.REPORT["fresh_plants"]["faults"])
        self.assertEqual(list(found["faults_named_here"]), ["Earth fault on the 800 V side"])
        self.assertIn("Short circuit on a feeder", found["weakest_faults"])

    def test_a_bypassed_module_comes_from_the_ssts_own_count(self) -> None:
        run = run_of(100)
        for n in range(70, 100):
            run.cols["act"][n] = 71
        self.assertEqual(detection.of_run(run)["modules_bypassed_by_sst_count"], [{"ms": 35.5, "bypassed": 1}])
        with mock.patch.object(net.Alarm, "add", return_value=0):
            self.assertEqual([Companion().at(run, n)["kind"] for n in (60, 90)], ["normal", "module"])

    def test_without_weights_it_says_so(self) -> None:
        with mock.patch.object(detection, "detector", None):
            self.assertIsNone(Companion().at(run_of(60), 50))
            with self.assertRaises(ValueError):
                detection.of_run(run_of(60))


if __name__ == "__main__":
    unittest.main()
