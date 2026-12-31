import asyncio
import json
import unittest
from pathlib import Path

import main


class ClientMessageTest(unittest.TestCase):
    def setUp(self) -> None:
        main.sim.reset()

    def send(self, **msg):
        return main.handle_client_message(json.dumps(msg))

    def test_valid_controls_are_applied(self) -> None:
        self.assertIsNone(self.send(type="controls", patch={"speed_scale": 0.5}))
        self.assertEqual(main.sim.controls.speed_scale, 0.5)

    def test_bad_values_are_rejected_and_not_stored(self) -> None:
        for value in ("abc", float("nan"), float("inf"), 1e308, -1, [1]):
            with self.subTest(value=value):
                reply = self.send(type="controls", patch={"speed_scale": value})
                self.assertEqual(reply["type"], "error")
                self.assertEqual(main.sim.controls.speed_scale, 1.0)

    def test_malformed_messages_are_rejected(self) -> None:
        for raw in ("not json", "[]", '{"type": "controls"}',
                    '{"type": "disturbance", "delta_mm": "x"}'):
            with self.subTest(raw=raw):
                self.assertEqual(main.handle_client_message(raw)["type"], "error")

    def test_disturbance_is_applied(self) -> None:
        self.assertIsNone(self.send(type="disturbance", delta_mm=0.3))
        self.assertEqual(main.sim.disturbance_pulse, 0.3)


    def test_faults_alarm_until_cleared(self) -> None:
        for world_id, equipment_id in (("tcm5_plant", "furnace_1"), ("es_hsm_v31", "hsm_furnace_1"),
                                       ("es_hsm_v31", "hsm_coiler_1")):
            with self.subTest(equipment_id=equipment_id):
                self.assertIsNone(self.send(type="select_world", world_id=world_id))
                self.assertIsNone(self.send(type="disturbance", delta_mm=0, equipment_id=equipment_id))
                frame = main.sim.step(0.1)
                self.assertEqual(frame["equipment"][equipment_id]["status"], "alarm")
                self.assertEqual([a["equipmentId"] for a in frame["alarms"]], [equipment_id])
                self.assertIsNone(self.send(type="clear_faults"))
                self.assertEqual(main.sim.step(0.1)["alarms"], [])

    def test_unknown_equipment_and_world_are_reported(self) -> None:
        self.assertIn("nope", self.send(type="disturbance", equipment_id="nope")["message"])
        self.assertIn("nope", self.send(type="select_world", world_id="nope")["message"])

    def test_selecting_the_active_world_keeps_its_state(self) -> None:
        self.send(type="select_world", world_id="es_hsm_v31")
        before = main.sim
        self.send(type="select_world", world_id="es_hsm_v31")
        self.assertIs(main.sim, before)
        self.assertIn("es_hsm_v31", before.step(0.1)["world_ids"])


class NominalOperationTest(unittest.TestCase):
    def run_plant(self, cls, seconds=120, **controls):
        plant = cls()
        plant.update_controls(controls)
        return [plant.step(0.1) for _ in range(seconds * 10)]

    def test_no_alarms_or_warnings_in_normal_running(self) -> None:
        for cls in main.ADAPTERS.values():
            for agc in (True, False):
                with self.subTest(plant=cls.name, agc=agc):
                    for frame in self.run_plant(cls, agc_enabled=agc):
                        self.assertEqual(frame["alarms"], [])
                        self.assertEqual({e["status"] for e in frame["equipment"].values()}, {"nominal"})

    def test_tcm_forces_match_the_world_file(self) -> None:
        world = json.loads((Path(__file__).parents[2] / "worlds/tcm5_plant.world.json").read_text())
        frames = self.run_plant(main.Tcm5PlantAdapter)
        for binding in world["telemetryBindings"]:
            mean = sum(f["tags"][binding["tag"]] for f in frames) / len(frames)
            self.assertAlmostEqual(mean / binding["nominal"], 1.0, delta=0.03, msg=binding["tag"])

    def test_large_disturbance_still_raises_an_alarm(self) -> None:
        for cls in main.ADAPTERS.values():
            with self.subTest(plant=cls.name):
                plant = cls()
                plant.inject_disturbance(delta_mm=3)
                self.assertTrue(plant.step(0.1)["alarms"])


class LocalOnlyTest(unittest.TestCase):
    def test_only_local_hosts_and_origins(self) -> None:
        def allowed(host, origin=None):
            headers = {b"host": host}
            if origin:
                headers[b"origin"] = origin
            return main.is_allowed_request(headers)

        self.assertTrue(allowed(b"127.0.0.1:4200"))
        self.assertTrue(allowed(b"127.0.0.1:4200", b"http://localhost:5174"))
        self.assertTrue(allowed(b"[::1]:4200"))
        self.assertFalse(allowed(b"127.0.0.1:4200", b"http://evil.example"))
        self.assertFalse(allowed(b"127.0.0.1:4200", b"null"))
        self.assertFalse(allowed(b"evil.example"))
        self.assertFalse(allowed(b""))


class SimLoopTest(unittest.IsolatedAsyncioTestCase):
    async def test_loop_survives_a_failing_step(self) -> None:
        main.sim.reset()
        main.sim.controls.speed_scale = "abc"  # bypasses validation on purpose
        with self.assertLogs("uvicorn.error", "ERROR") as logs:
            task = asyncio.create_task(main._sim_loop())
            await asyncio.sleep(0.35)
        self.assertEqual(len(logs.records), 1)
        self.assertFalse(task.done())

        main.sim.reset()
        before = main.sim.time_sec
        await asyncio.sleep(0.3)
        self.assertGreater(main.sim.time_sec, before)
        task.cancel()


if __name__ == "__main__":
    unittest.main()
