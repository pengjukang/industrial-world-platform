"""Live analysis, parameter estimates, battery settings, gain tuning and work orders."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import analysis
import ems_optimizer
import parameters
from datacenter import AiDatacenter
from sst_tests import CATALOGUE
from tuning import CONVERTERS, DCDC_GAINS, GAINS, Tuning
from work_orders import WorkOrders


def watched(seconds: float, **controls: object) -> tuple[AiDatacenter, analysis.History]:
    sim, history = AiDatacenter(), analysis.History()
    sim.update_controls(controls)
    for _ in range(round(seconds * 10)):
        history.add(sim.step(0.1))
    return sim, history


class AnalysisTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.sim, cls.history = watched(60, battery_mw=6.0)

    def test_normal_running_passes_its_checks(self) -> None:
        found = self.history.analyze(5)
        self.assertTrue(all(c["ok"] for c in found["checks"]), found["checks"])
        self.assertEqual(found["load_swing"]["period_sec"], 2.0)
        self.assertEqual(found["events"], [])
        # 6 MW for one minute, 2 of them from each battery
        self.assertAlmostEqual(found["energy"]["battery_discharged_kwh"], 100, delta=4.5)
        one = self.history.analyze(5, sst=1)
        self.assertAlmostEqual(one["energy"]["battery_discharged_kwh"], 33.3, delta=1.5)
        self.assertEqual(one["outlook"]["if_grid_is_lost_now"], found["outlook"]["if_grid_is_lost_now"])
        self.assertIn("if_grid_is_lost_now", found["outlook"])

    def test_grid_loss_is_found_with_its_time(self) -> None:
        sim, history = watched(20)
        sim.inject_disturbance(0, "grid_line")
        for _ in range(50):
            history.add(sim.step(0.1))
        found = history.analyze(1)
        self.assertFalse(all(c["ok"] for c in found["checks"]))
        lost = next(e for e in found["events"] if "grid supply is lost" in e["what"])
        self.assertAlmostEqual(lost["sec_ago"], 4.9, delta=0.2)

    def test_checks_name_the_sst_that_differs(self) -> None:
        sim, history = watched(15)
        sim.inject_disturbance(0, "hv_sst_2")
        for _ in range(50):
            history.add(sim.step(0.1))
        found = history.analyze(1)
        served = next(c for c in found["checks"] if "load served" in c["check"])
        self.assertFalse(served["ok"])
        self.assertIn("SST 1: lowest 100 %, SST 2: lowest 25 %", served["measured"])
        self.assertTrue(found["outlook"]["holds_for"].startswith("SST 2"))

    def test_parameters_come_out_as_designed(self) -> None:
        found = parameters.live({k: self.history.values(k, 5, 1) for k in analysis.LIVE}, self.history.values("grid_mw", 5))["parameters"]
        grid = found.pop()  # the live model assumes it, and must not pass it for an estimate
        self.assertEqual((grid["parameter"], grid["estimate"], grid["assumed"]), ("grid strength (short-circuit ratio)", None, 10.0))
        for entry in found:
            self.assertIsNotNone(entry["estimate"], entry)
            self.assertLess(abs(entry["difference_pct"]), 15, entry)
        json.dumps(found)

    def test_a_steady_load_does_not_tell_the_loss_curve(self) -> None:
        _, history = watched(20, load_profile="steady")
        found = parameters.live({k: history.values(k, 0.2, 2) for k in analysis.LIVE}, history.values("grid_mw", 0.2))["parameters"]
        self.assertIsNone(found[0]["estimate"])


class EnergyManagementTest(unittest.TestCase):
    def test_modes_do_what_they_promise(self) -> None:
        def grid(**controls: object) -> tuple[float, float]:
            _, history = watched(50, **controls)
            values = history.values("grid_mw", 0.4)
            return values.min(), values.max()

        low, high = grid()
        self.assertGreater(high - low, 13.5)
        low, high = grid(ems_mode="smooth", reserve_pct=60)
        self.assertLess(high - low, 6.0)
        self.assertLess(grid(ems_mode="limit_grid", grid_limit_mw=22.5)[1], 23.1)

    def test_reserve_charges_and_then_stands_by(self) -> None:
        sim = AiDatacenter()
        for block in sim.blocks:
            block.soc = 0.50
        sim.update_controls({"ems_mode": "reserve", "reserve_pct": 52})
        for _ in range(3000):
            frame = sim.step(0.1)
        self.assertAlmostEqual(frame["datacenter"]["soc_pct"], 52, delta=1)
        self.assertLess(abs(frame["datacenter"]["battery_mw"]), 1.5)

    def test_options_are_tried_on_copies(self) -> None:
        sim = AiDatacenter()
        soc = sim.blocks[0].soc
        found = ems_optimizer.compare(sim, "low_peak")
        self.assertEqual((sim.blocks[0].soc, sim.controls["ems_mode"]), (soc, "manual"))
        best, peaks = found["best_first"][0], {json.dumps(r["setting"]): r["grid_peak_mw"] for r in found["best_first"]}
        self.assertEqual(best["setting"]["ems_mode"], "limit_grid")
        self.assertLess(best["grid_peak_mw"], peaks[json.dumps({"ems_mode": "manual", "battery_mw": 0.0})])
        # A limit that empties the battery within the hour is not recommended.
        self.assertGreater(best.get("hours_until_battery_reserve", 99), 1)
        with self.assertRaises(ValueError):
            ems_optimizer.compare(sim, "cheapest")


class CoolingTest(unittest.TestCase):
    def test_racks_slow_down_switch_off_and_come_back(self) -> None:
        sim = AiDatacenter()
        sim.inject_disturbance(0, "cdu_2_b")
        frames = [sim.step(0.1) for _ in range(900)]
        rack = [f["equipment"]["rack_2_12"]["power_kw"] for f in frames]
        self.assertGreater(rack[50], 120)
        self.assertEqual(rack[-1], 0)
        last = frames[-1]
        self.assertGreater(last["equipment"]["rack_2_02"]["power_kw"], 40)
        self.assertEqual(last["equipment"]["cdu_2_b"]["flow_lpm"], 0)
        self.assertTrue(any("off: coolant too hot" in a["message"] for a in last["alarms"]))
        # What the racks and pumps take is what the bus gives.
        rows = sum(last["equipment"][f"dc_feeder_{r}"]["power_kw"] for r in range(1, 13))
        self.assertAlmostEqual(rows / 1000, last["datacenter"]["load_mw"], delta=0.01)
        sim.clear_faults()
        for _ in range(900):
            last = sim.step(0.1)
        self.assertEqual(last["alarms"], [])


class TuningTest(unittest.TestCase):
    def search(self, best: dict[str, float], file: Path | None = None, converter: str = "sst") -> dict:
        def run(gains: dict[str, float], plant: str, converter: str) -> dict[str, float]:
            off = 1 + sum(abs(gains.get(k, 1.0) - v) for k, v in best.items())
            return {"dip_v": 60 * off, "overshoot_v": 30 * off, "sag_dip_v": 20, "ripple_v": 3, "link_over_v": 80, "grid_current_pu": 1, "tripped": 0.0,
                    "grid_loss_dip_v": 14 * off, "grid_loss_error_v": 8 * off, "battery_overshoot_mw": 0.3 * off}

        tuning = Tuning(file, run=run, converter=converter)
        tuning.start([])
        with self.assertRaises(ValueError):
            tuning.start(["no_such_gain"])
        for _ in range(500):
            if tuning.status["state"] != "searching":
                break
            time.sleep(0.01)
        return tuning.status

    def test_it_finds_better_gains_and_keeps_the_result(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "tuning.json"
            found = self.search({"energy_p": 1.8}, file)
            self.assertEqual(found["state"], "done", found)
            self.assertTrue(found["better_than_design"])
            self.assertAlmostEqual(found["gains_as_multiples_of_design"]["energy_p"], 1.8, delta=0.35)
            self.assertEqual(Tuning(file).status, found)
            with mock.patch.dict(CATALOGUE, engine="other"):  # its controllers may differ
                self.assertEqual(Tuning(file).status["state"], "not run")

    def test_the_dcdc_converter_has_its_own_gains(self) -> None:
        found = self.search({"response_time": 0.42}, converter="dcdc")
        self.assertEqual(found["state"], "done", found)
        self.assertEqual(set(found["gains_as_multiples_of_design"]), set(DCDC_GAINS))
        self.assertEqual(found["at_the_edge_of_the_range"], ["response_time"])
        self.assertIn("1 now", found["settings"]["response_time"])
        self.assertIn("cannot be tuned here", found["limits_of_the_model"])

    def test_the_pll_is_judged_by_its_margins_on_a_weak_grid(self) -> None:
        asked = []

        def run(gains: dict[str, float], plant: str, converter: str) -> dict[str, float]:
            asked.append(plant)
            close = 4.0 - 0.6 * gains.get("pll_damping", 1.0)
            return {"tripped": 0.0, "one_over_distance": close, "size_at_180_deg": 0.7, "one_over_phase_margin": 0.05}

        search = Tuning(None, 2, run, "pll")
        search.start([])
        for _ in range(500):
            if search.status["state"] != "searching":
                break
            time.sleep(0.01)
        self.assertEqual(search.status["state"], "done", search.status)
        self.assertEqual({p: asked.count(p) for p in set(asked)}, {"scr_2.5": 11, "scr_4": 2, "scr_10": 2})
        self.assertEqual(search.total, 15)
        self.assertGreater(search.status["gains_as_multiples_of_design"]["pll_damping"], 2)
        self.assertIn("0.707 now", search.status["settings"]["pll_damping"])

    def test_the_verdict_gives_the_real_reason(self) -> None:
        before = {p: dict.fromkeys(DCDC_GAINS, 0) | {k: 20.0 for k in CONVERTERS["dcdc"].floor} for p in ("strong_low_lc", "weak_high_lc")}
        after = {**before, "weak_high_lc": {**before["weak_high_lc"], "ripple_v": 25.0}}
        tuning = Tuning(converter="dcdc")
        self.assertRegex(tuning._verdict(0.89, {"strong_low_lc": 0.9, "weak_high_lc": 1.3}, before, after), "11 % better.*weak grid.*ripple_v goes from 20 to 25")
        self.assertIn("too little", tuning._verdict(0.99, {"strong_low_lc": 0.9, "weak_high_lc": 0.9}, before, after))
        self.assertIn("Worth trying: 11 %", tuning._verdict(0.89, {"strong_low_lc": 0.9, "weak_high_lc": 0.9}, before, after))

    def test_progress_tells_the_time_left(self) -> None:
        tuning = Tuning()
        self.assertEqual(tuning.progress(), {"state": "not run"})
        tuning.status, tuning._began = {"state": "searching", "runs_done": 13, "runs_total": 52}, time.monotonic() - 300
        found = tuning.progress()
        self.assertEqual((found["minutes_so_far"], found["minutes_left_about"]), (5, 16))
        tuning.status["runs_done"] = 0
        self.assertIsNone(tuning.progress()["minutes_left_about"])

    def test_a_good_design_stays(self) -> None:
        found = self.search({k: 1.0 for k in GAINS})
        self.assertFalse(found["better_than_design"])
        self.assertEqual(set(found["gains_as_multiples_of_design"].values()), {1.0})


class WorkOrderTest(unittest.TestCase):
    def test_orders_are_kept_and_not_written_twice(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            orders = WorkOrders(Path(folder) / "orders.json")
            first = orders.add("cdu_2_b", "Replace the pump", "no flow", "now")
            with self.assertRaises(ValueError):
                orders.add("cdu_2_b", "Replace the pump", "again", "now")
            with self.assertRaises(ValueError):
                orders.add("cdu_2_b", "Other", "", "someday")
            self.assertEqual(orders.add("sst_1", "Check", "", "this week")["id"], 2)
            self.assertFalse(orders.close(first["id"])["open"])
            self.assertEqual([o["open"] for o in WorkOrders(orders.file).all()], [False, True])
            with self.assertRaises(ValueError):
                orders.close(99)


if __name__ == "__main__":
    unittest.main()
