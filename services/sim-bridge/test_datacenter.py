import json
import unittest
from pathlib import Path
from unittest import mock

import blocks
import datacenter as dc
import main
from adapter import Tcm5PlantAdapter

# From the switched C model of the SST (PINN_SST_ISOP_improved), 10 us steps, a grid of short-circuit ratio 10 and a
# coolant of 35 C. The loss of the grid is of commit 1bcdafe. The steady values and the swing are of 8992de7; measured
# the same way, 1bcdafe differs from it by at most 0.01 MW, 0.1 C and 1 V.
# 800 V power -> grid power (MW), junction (C)
C_MODEL_STEADY = {2.0: (2.022, 61.8), 4.0: (4.060, 69.9), 6.5: (6.632, 87.6), 8.8: (9.014, 115.6)}
# Racks swinging between 8.8 and 3.82 MW once a second, by ramp time: lowest and highest bus voltage (V)
C_MODEL_SWING = {0.005: (788.0, 812.5), 0.1: (796.8, 803.0)}
# Loss of the grid at 8.8 MW: lowest bus voltage, the bus after 0.1 s and after 1.1 s, battery MW and load served
C_MODEL_GRID_LOSS = (680.9, 794.4, 799.3, 2.20, 0.25)


def run(model: dc.AiDatacenter, seconds: float) -> dict:
    """Of SST 1, as the reference values are those of one SST."""
    for _ in range(round(seconds * 10)):
        model.step(0.1)
    return model.last_frame["datacenter"]["ssts"][0]


class AgainstCModelTest(unittest.TestCase):
    def test_losses_and_temperature(self) -> None:
        for load, (grid, junction) in C_MODEL_STEADY.items():
            with self.subTest(load=load):
                self.assertAlmostEqual(load + dc.sst_loss_mw(load), grid, delta=0.01)
                self.assertAlmostEqual(dc.junction_c(load), junction, delta=1.0)

    def test_bus_voltage_while_the_load_swings(self) -> None:
        for ramp, (low, high) in C_MODEL_SWING.items():
            with self.subTest(ramp=ramp), mock.patch.multiple(
                dc, SWING_RAMP_SEC=ramp, SWING_PERIOD_SEC=1.0, SWING_LOW_SEC=0.5
            ):
                model = dc.AiDatacenter()
                run(model, 4)
                frames = [run(model, 0.1) for _ in range(20)]
                self.assertAlmostEqual(min(f["bus_min_v"] for f in frames), low, delta=2.0)
                self.assertAlmostEqual(max(f["bus_max_v"] for f in frames), high, delta=2.0)
                self.assertEqual({f["served_pct"] for f in frames}, {100})

    def test_loss_of_the_grid(self) -> None:
        low, soon, settled, battery, served = C_MODEL_GRID_LOSS
        model = dc.AiDatacenter()
        model.update_controls({"load_profile": "steady"})
        run(model, 3)
        model.inject_disturbance(equipment_id="grid_line")
        now = run(model, 0.1)
        self.assertAlmostEqual(now["bus_min_v"], low, delta=15.0)
        self.assertAlmostEqual(now["bus_v"], soon, delta=0.5)
        now = run(model, 1)
        self.assertEqual((now["state"], now["served_pct"], now["grid_mw"]), ("battery", served * 100, 0.0))
        self.assertAlmostEqual(now["bus_v"], settled, delta=0.5)
        self.assertAlmostEqual(now["battery_mw"], battery, delta=0.05)


class DatacenterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.model = dc.AiDatacenter()
        self.model.update_controls({"load_profile": "steady"})
        run(self.model, 3)

    def assert_power_adds_up(self) -> None:
        now, parts = self.model.last_frame["datacenter"], self.model.last_frame["equipment"]
        self.assertAlmostEqual(now["sst_mw"] + now["battery_mw"], now["load_mw"], delta=0.03)
        feeders = sum(parts[f"dc_feeder_{n}"]["power_kw"] for n in range(1, 13))
        self.assertAlmostEqual(feeders, now["load_mw"] * 1000, delta=25)  # three rounded powers
        rows_on = sum(parts[f"dc_feeder_{n}"]["closed"] and parts[f"dc_feeder_{n}"]["voltage_v"] > 0 for n in range(1, 13))
        racks = sum(e["power_kw"] for i, e in parts.items() if i.startswith("rack_"))
        self.assertAlmostEqual(racks + rows_on * 125, feeders, delta=10)

    def test_sizes(self) -> None:
        ids = list(self.model.last_frame["equipment"])
        self.assertEqual(sum(i.startswith("rack_") for i in ids), 192)
        self.assertEqual(sum(i.startswith("cdu_") for i in ids), 24)
        self.assertEqual(self.model.last_frame["alarms"], [])
        self.assert_power_adds_up()

    def test_opening_a_feeder_darkens_its_row_only(self) -> None:
        self.model.update_controls({"breakers": {"dc_feeder_2": False}})
        now = run(self.model, 2)
        parts = self.model.last_frame["equipment"]
        self.assertEqual(parts["rack_2_01"]["power_kw"], 0)
        self.assertEqual(parts["cdu_2_a"]["flow_lpm"], 0)
        self.assertGreater(parts["rack_1_01"]["power_kw"], 120)
        self.assertEqual(now["served_pct"], 100)
        self.assertAlmostEqual(now["load_mw"], 8.82 * 3 / 4, delta=0.03)
        self.assert_power_adds_up()

    def test_a_tripped_breaker_stays_open_until_cleared_and_closed(self) -> None:
        self.model.inject_disturbance(equipment_id="dc_feeder_1")
        with self.assertRaisesRegex(ValueError, "Clear the faults"):
            self.model.update_controls({"breakers": {"dc_feeder_1": True}})
        self.model.clear_faults()
        run(self.model, 1)
        self.assertFalse(self.model.last_frame["equipment"]["dc_feeder_1"]["closed"])
        self.model.update_controls({"breakers": {"dc_feeder_1": True}})
        self.assertAlmostEqual(run(self.model, 1)["load_mw"], 8.82, delta=0.03)

    def test_grid_returns_after_a_restart_sequence(self) -> None:
        self.model.inject_disturbance(equipment_id="grid_line")
        run(self.model, 5)
        self.assert_power_adds_up()
        self.model.clear_faults()
        self.assertEqual(run(self.model, dc.RESTART_SEC - 1)["state"], "battery")
        now = run(self.model, 3)
        self.assertEqual((now["state"], now["served_pct"]), ("grid", 100))
        self.assertAlmostEqual(now["bus_v"], 800, delta=1)
        self.assert_power_adds_up()

    def test_without_grid_and_battery_everything_is_off_and_recovers(self) -> None:
        self.model.update_controls({"breakers": {"dc_battery_1": False, "hv_sst_1": False}})
        now = run(self.model, 1)
        self.assertEqual((now["state"], now["bus_v"], now["load_mw"], now["served_pct"]), ("off", 0, 0, 0))
        self.assert_power_adds_up()
        self.model.update_controls({"breakers": {"hv_sst_1": True}})
        now = run(self.model, dc.RESTART_SEC + 2)
        self.assertEqual((now["state"], now["served_pct"]), ("grid", 100))

    def test_the_battery_runs_down_to_its_reserve(self) -> None:
        self.model.inject_disturbance(equipment_id="grid_line")
        self.model.blocks[0].soc = 0.201
        now = run(self.model, 30)
        self.assertEqual(now["state"], "off")
        self.assertAlmostEqual(now["soc_pct"], 20, delta=0.1)

    def test_battery_setpoint_moves_power_to_and_from_the_grid(self) -> None:
        self.model.update_controls({"battery_mw": 4.5})
        now = run(self.model, 3)
        self.assertAlmostEqual(now["battery_mw"], 1.5, delta=0.05)
        self.assertAlmostEqual(now["sst_mw"], 8.82 - 1.5, delta=0.05)
        # Charging may only use what the SST has left.
        self.model.update_controls({"battery_mw": -7.5})
        now = run(self.model, 3)
        self.assertLess(now["sst_mw"], dc.SST_RATED_MW)
        self.assertLess(now["battery_mw"], -0.3)
        self.model.update_controls({"rack_load_pct": 50})
        self.assertAlmostEqual(run(self.model, 3)["battery_mw"], -2.5, delta=0.05)
        before = self.model.blocks[0].soc
        run(self.model, 60)
        self.assertAlmostEqual(self.model.blocks[0].soc - before, 2500 / 60 / dc.BATTERY_KWH, delta=0.002)

    def test_coolant_warms_by_the_heat_it_takes(self) -> None:
        cdu = self.model.last_frame["equipment"]["cdu_1_a"]
        heat_kw = cdu["flow_lpm"] / 60 * dc.COOLANT_KJ_PER_LITRE_K * (cdu["temp_c"] - cdu["supply_c"])
        self.assertAlmostEqual(heat_kw, cdu["power_kw"], delta=10)

    def test_a_fault_at_one_sst_leaves_the_others_alone(self) -> None:
        self.model.inject_disturbance(equipment_id="hv_sst_2")
        run(self.model, 2)
        frame = self.model.last_frame
        one, two, three = frame["datacenter"]["ssts"]
        self.assertEqual([s["state"] for s in (one, two, three)], ["grid", "battery", "grid"])
        self.assertEqual((one["served_pct"], two["served_pct"]), (100, 25))
        self.assertEqual(frame["datacenter"]["state"], "mixed")
        self.assertEqual(frame["datacenter"]["served_pct"], 75)
        self.assertGreater(frame["equipment"]["rack_1_01"]["power_kw"], 120)
        self.assertLess(frame["equipment"]["rack_5_01"]["power_kw"], 40)
        self.assertGreater(frame["equipment"]["rack_12_16"]["power_kw"], 120)
        self.assert_power_adds_up()

    def test_blocks_computed_once_or_each_give_the_same(self) -> None:
        alone = dc.AiDatacenter()
        with mock.patch.object(dc.PowerBlock, "situation", lambda block: (block.number,)):
            for fault in ("grid_line", "cdu_6_a", "dc_feeder_9"):
                alone.step(0.1)
                alone.inject_disturbance(equipment_id=fault)
            run(alone, 3)
        shared = dc.AiDatacenter()
        for fault in ("grid_line", "cdu_6_a", "dc_feeder_9"):
            shared.step(0.1)
            shared.inject_disturbance(equipment_id=fault)
        run(shared, 3)
        self.assertEqual(alone.last_frame, shared.last_frame)

    def test_every_machine_belongs_to_its_block(self) -> None:
        self.assertEqual([blocks.global_id(n, 3) for n in ("sst", "dc_feeder_4", "rack_1_16", "cdu_2_b", "ess_2", "hv_relays")],
                         ["sst_3", "dc_feeder_12", "rack_9_16", "cdu_10_b", "ess_6", "hv_relays"])
        found = [blocks.block_of(i) for i in self.model.last_frame["equipment"]]
        self.assertEqual([found.count(b) for b in (None, 1, 2, 3)], [7, 83, 83, 83])

    def test_pause_holds_everything(self) -> None:
        self.model.update_controls({"running": False})
        before = self.model.step(0.1)
        self.assertEqual(self.model.step(0.1), before)


class WorldTest(unittest.TestCase):
    def test_the_world_and_the_model_use_the_same_names(self) -> None:
        world = json.loads((Path(__file__).parents[2] / "worlds/ai_datacenter.world.json").read_text("utf-8"))
        frame = dc.AiDatacenter().last_frame
        self.assertIn(world["id"], frame["world_ids"])
        self.assertEqual(frame["equipment"].keys(), {e["id"] for e in world["equipment"]})
        tags = {f["telemetryTag"] for f in world["flows"]} | {b["tag"] for b in world["telemetryBindings"]}
        self.assertLessEqual(tags, frame["tags"].keys())


class ServiceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        main.sim = Tcm5PlantAdapter()
        self.addCleanup(setattr, main, "sim", Tcm5PlantAdapter())

    async def test_the_world_selects_it_and_controls_are_checked(self) -> None:
        self.assertEqual((await main.select_world("ai_datacenter"))["adapter"], "ai_datacenter")
        ok = '{"type":"controls","patch":{"breakers":{"dc_feeder_3":false},"battery_mw":7}}'
        self.assertIsNone(await main.handle_client_message(ok))
        self.assertFalse(main.sim.controls["breakers"]["dc_feeder_3"])
        for bad in ('{"battery_mw":9}', '{"load_profile":"x"}', '{"breakers":{"nope":true}}', '{"agc_enabled":true}'):
            with self.subTest(bad=bad):
                reply = await main.handle_client_message('{"type":"controls","patch":%s}' % bad)
                self.assertEqual(reply["type"], "error")


if __name__ == "__main__":
    unittest.main()
