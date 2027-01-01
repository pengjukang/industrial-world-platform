"""Battery converter, BMS and CDU: what a fault does to the plant, and whether its cause is found in the measurements."""

import unittest

import analysis
import components
import datacenter as dc


def plant(**controls) -> tuple[dc.AiDatacenter, analysis.History]:
    model, history = dc.AiDatacenter(), analysis.History()
    model.update_controls({"load_profile": "steady", **controls})
    return model, history


def run(model, history, seconds: float) -> dict:
    for _ in range(round(seconds * 10)):
        history.add(model.step(0.1))
    return model.last_frame


class ComponentsTest(unittest.TestCase):
    def found(self, history, unit: str) -> tuple[str, str]:
        unit = history.condition.inspect(unit, 5)["units"][0]
        return unit["state"], " ".join(f["finding"] + f["likely_cause"] for f in unit["findings"])

    def test_healthy_units_are_normal_and_hold_full_power(self) -> None:
        model, history = plant(battery_mw=6.0)
        frame = run(model, history, 90)
        for kind in ("dcdc", "bms", "cdu"):
            self.assertEqual(history.condition.inspect(kind, 5)["state"], "normal", kind)
        self.assertEqual(frame["datacenter"]["battery_limit_mw"], 7.5)
        self.assertEqual(history.analyze(1)["components"], dict.fromkeys(("sst", "dcdc", "bms", "cdu"), "normal"))
        self.assertEqual(len(history.condition.inspect("cdu", 1)["normal_units"]["ids"].split(", ")), 24)
        converter = history.condition.inspect("ess_dcdc_2", 1)["units"][0]
        self.assertGreater(converter["efficiency_pct"], 97.5)

    def test_a_lost_converter_module_lowers_the_limit(self) -> None:
        model, history = plant(battery_mw=7.5)
        model.inject_disturbance(equipment_id="ess_dcdc_2")
        frame = run(model, history, 20)
        self.assertEqual([s["battery_limit_mw"] for s in frame["datacenter"]["ssts"]], [2.5, 1.88, 2.5])
        self.assertAlmostEqual(frame["datacenter"]["ssts"][1]["battery_mw"], 1.875, delta=0.01)
        self.assertIn("3 of 4 power modules", self.found(history, "ess_dcdc_2")[1])
        self.assertEqual(self.found(history, "ess_dcdc_1"), ("normal", ""))
        model.inject_disturbance(equipment_id="grid_line")
        served = [s["served_pct"] for s in run(model, history, 2)["datacenter"]["ssts"]]
        self.assertLess(served[1], served[0])

    def test_bad_converter_cooling_is_found_before_it_limits(self) -> None:
        model, history = plant(battery_mw=2.0)
        model.inject_disturbance(equipment_id="ess_dcdc_1", kind="cooling")
        run(model, history, 75)
        state, text = self.found(history, "ess_dcdc_1")
        self.assertEqual(state, "watch")
        self.assertIn("poor cooling", text)
        self.assertEqual(model.blocks[0].discharge_mw, 2.5)
        model.update_controls({"battery_mw": 7.5})
        run(model, history, 60)
        self.assertLess(model.blocks[0].discharge_mw, 2.4)

    def test_a_weak_cell_shows_under_current_only(self) -> None:
        model, history = plant(battery_mw=0.0)
        model.inject_disturbance(equipment_id="ess_3")
        run(model, history, 20)
        self.assertEqual(self.found(history, "ess_3"), ("normal", ""))
        self.assertIn("too little current", history.condition.inspect("ess_3", 1)["units"][0]["worst_cell_resistance_times_usual"])
        model.update_controls({"battery_mw": 6.0})
        frame = run(model, history, 65)
        unit = history.condition.inspect("ess_3", 1)["units"][0]
        self.assertAlmostEqual(unit["worst_cell_resistance_times_usual"], components.WEAK_CELL_FACTOR, delta=0.5)
        self.assertEqual(self.found(history, "ess_4")[0], "normal")
        self.assertTrue(any("rack 3, cell 117" in a["message"] for a in frame["alarms"]))

    def test_bms_disconnects_a_hot_container_and_the_other_goes_on(self) -> None:
        model, history = plant()
        block = model.blocks[0]
        model.inject_disturbance(equipment_id="ess_1")
        run(model, history, 0.2)
        block.containers[0].max_c = 66.0
        frame = run(model, history, 1)
        self.assertEqual((frame["datacenter"]["ssts"][0]["battery_limit_mw"], frame["equipment"]["ess_1"]["online"]), (1.25, False))
        self.assertAlmostEqual(frame["datacenter"]["ssts"][0]["battery_kwh"], 208.3, delta=0.1)
        model.clear_faults()
        block.containers[0].max_c = 44.0
        self.assertEqual(run(model, history, 1)["datacenter"]["battery_limit_mw"], 7.5)

    def test_lost_battery_cooling_is_found(self) -> None:
        model, history = plant(battery_mw=7.5)
        model.inject_disturbance(equipment_id="ess_2", kind="cooling")
        run(model, history, 90)
        self.assertIn("carries off too little heat", self.found(history, "ess_2")[1])
        self.assertEqual(self.found(history, "ess_1")[0], "normal")

    def test_a_clogging_strainer_is_seen_before_the_racks_slow_down(self) -> None:
        model, history = plant()
        model.inject_disturbance(equipment_id="cdu_5_a", kind="strainer")
        frame = run(model, history, 30)
        self.assertEqual(frame["equipment"]["cdu_5_a"]["flow_lpm"], 1000.0)
        self.assertIn("strainer", self.found(history, "cdu_5_a")[1])
        self.assertEqual(model.blocks[1].cdu_racks[0], 1.0)
        frame = run(model, history, 200)
        self.assertLess(frame["equipment"]["cdu_5_a"]["flow_lpm"], 700)
        self.assertLess(model.blocks[1].cdu_racks[0], 1.0)
        found = history.condition.inspect("cdu", 5)
        self.assertEqual([u["id"] for u in found["units"]], ["cdu_5_a"])
        model.clear_faults()
        self.assertEqual(run(model, history, 1)["equipment"]["cdu_5_a"]["flow_lpm"], 1000.0)

    def test_a_stopped_pump_is_found(self) -> None:
        model, history = plant()
        run(model, history, 11)
        model.inject_disturbance(equipment_id="cdu_12_b")
        run(model, history, 5)
        self.assertIn("pump has stopped", self.found(history, "cdu_12_b")[1])

    def test_unknown_names_are_refused(self) -> None:
        model, history = plant()
        run(model, history, 11)
        for call in (lambda: model.inject_disturbance(equipment_id="ess_1", kind="pump"), lambda: history.condition.inspect("rack_1_01", 5),
                     lambda: model.inject_disturbance(equipment_id="hv_sst_1", kind="cell")):
            self.assertRaises(ValueError, call)
        self.assertEqual(model.faults, set())


if __name__ == "__main__":
    unittest.main()
