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
        carrying = np.zeros((len(rows), 2), dtype=bool)
        self.assertEqual(net.shown(np.array(rows), carrying, 0.9, 3).tolist(), [0, 0, 0, 0, 0, *[1] * (net.CLEAR_HOLD + 1), 0])

    def test_a_tripped_branch_keeps_its_name_until_it_carries_current(self) -> None:
        for kind, branch, meanwhile in (("feeder_short", 0, "normal"), ("battery_short", 1, "battery_off")):
            fault = net.CLASSES.index(kind)
            sure = np.eye(len(net.CLASSES))
            p = np.concatenate([sure[[fault] * 3], sure[[net.CLASSES.index(meanwhile)] * 30], sure[[0] * 15]])
            no_current = np.zeros((len(p), 2), dtype=bool)
            no_current[:33, branch] = True
            found = net.shown(p, no_current, 0.9, 3)
            self.assertEqual(set(found[2:33]), {fault})
            self.assertEqual(found[-1], 0)


class NetworkTest(unittest.TestCase):
    def test_a_short_circuit_unbalances_the_power(self) -> None:
        run = run_of(60)
        cols = {k: np.array(run.cols[k]) for k in ("t", *net.RECORDED)}
        calm = net.channels(cols)
        before = len(net.SIGNALS) + 1
        self.assertEqual(calm.shape, (before + len(net.PHYSICS), 60))
        self.assertTrue(np.isfinite(calm).all())
        cols["vbus"] = np.linspace(800, 600, 60)  # the bus empties although supply and load stay the same
        row = before + net.PHYSICS.index("dc_power_balance")
        missing_mw = 5 * (net.channels(cols)[row, 1:].mean() - calm[row, 1:].mean())
        self.assertAlmostEqual(missing_mw, 0.5 * net.BUS_STORAGE_F * (800**2 - 600**2) / 0.0295 / 1e6, delta=0.05)

    def test_the_phase_shows_a_slow_frequency_change_despite_noise(self) -> None:
        t, rate = np.arange(240) * net.SAMPLE_SEC, 5.0
        angle = 2 * np.pi * (50.1 * t + 0.5 * rate * np.maximum(t - 0.06, 0) ** 2)
        rng = np.random.default_rng(1)
        v = np.stack([np.cos(angle - n * 2 * np.pi / 3) + 0.05 * np.cos(5 * angle + n) for n in range(3)])
        _, _, slow = net._phase(v + 0.01 * rng.standard_normal(v.shape))
        # 20 ms later the same 20 ms of turning is longer by rate * 0.02 s * 0.02 s
        self.assertAlmostEqual(0.03 * slow[-1], 2 * np.pi * rate * 0.02**2, delta=0.004)
        self.assertLess(0.03 * np.abs(slow[:115]).max(), 0.006)

    def test_a_breaker_current_is_told_apart_by_its_branch(self) -> None:
        cols = {k: np.array(run_of(60).cols[k], dtype=float) for k in ("t", *net.RECORDED)}
        cols.update({f"kf{j}": np.full(60, 100.0) for j in net.FEEDERS} | {f"mf{j}": np.zeros(60) for j in net.FEEDERS})
        cols.update(ilp=np.full(60, 8.0), i_flt=np.zeros(60), mb=np.zeros(60), Pbat=np.full(60, 1.0))
        cols["i_flt"][30], cols["i_flt"][50] = 3.0, 2.5
        cols["kf2"][30:] = 0
        cols["Pbat"][50:] = 0
        found = net.breakers(cols)
        self.assertEqual([np.flatnonzero(found[k]).tolist() for k in ("feeder_over", "battery_over", "main_over")], [[30], [50], []])
        self.assertAlmostEqual(found["feeder_gap"][40], 8 / 3)
        self.assertEqual(net.dead(cols).argmax(0).tolist(), [30, 50])

    def test_it_names_every_class_and_adds_up(self) -> None:
        self.assertEqual(set(net.NAMES), set(net.CLASSES))
        p = detection.detector.probabilities(net.windows(net.channels(run_of(60).cols)))
        self.assertEqual(p.shape, (21, len(net.CLASSES)))
        np.testing.assert_allclose(p.sum(1), 1, atol=1e-6)


class PlayedCaseTest(unittest.TestCase):
    def test_along_the_way_and_afterwards_agree(self) -> None:
        run = run_of(300)
        cols = {k: run.cols[k] for k in ("t", *net.RECORDED)}
        _, verdict, _ = detection.detector.watch(cols)
        companion = Companion()
        self.assertIsNone(companion.at(run, 10))
        for index in range(41, 300, 7):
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
        self.assertIn("Grid frequency moving", found["weakest_faults"])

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
