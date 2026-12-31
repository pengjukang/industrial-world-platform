import asyncio
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import main


class ClientMessageTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        main.sim = main.Tcm5PlantAdapter()

    async def send(self, **msg):
        return await main.handle_client_message(json.dumps(msg))

    async def test_valid_controls_are_applied(self) -> None:
        self.assertIsNone(await self.send(type="controls", patch={"speed_scale": 0.5}))
        self.assertEqual(main.sim.controls.speed_scale, 0.5)

    async def test_bad_values_are_rejected_and_not_stored(self) -> None:
        for value in ("abc", float("nan"), float("inf"), 1e308, -1, [1]):
            with self.subTest(value=value):
                reply = await self.send(type="controls", patch={"speed_scale": value})
                self.assertEqual(reply["type"], "error")
                self.assertEqual(main.sim.controls.speed_scale, 1.0)

    async def test_malformed_messages_are_rejected(self) -> None:
        for raw in ("not json", "[]", '{"type": "controls"}',
                    '{"type": "disturbance", "delta_mm": "x"}'):
            with self.subTest(raw=raw):
                self.assertEqual((await main.handle_client_message(raw))["type"], "error")

    async def test_disturbance_is_applied(self) -> None:
        self.assertIsNone(await self.send(type="disturbance", delta_mm=0.3))
        self.assertEqual(main.sim.disturbance_pulse, 0.3)


    async def test_faults_alarm_until_cleared(self) -> None:
        for equipment_id in ("furnace_1", "stand_2"):
            with self.subTest(equipment_id=equipment_id):
                self.assertIsNone(await self.send(type="disturbance", delta_mm=0, equipment_id=equipment_id))
                frame = main.sim.step(0.1)
                self.assertEqual(frame["equipment"][equipment_id]["status"], "alarm")
                self.assertEqual([a["equipmentId"] for a in frame["alarms"]], [equipment_id])
                self.assertIsNone(await self.send(type="clear_faults"))
                self.assertEqual(main.sim.step(0.1)["alarms"], [])

    async def test_unknown_equipment_and_world_are_reported(self) -> None:
        self.assertIn("nope", (await self.send(type="disturbance", equipment_id="nope"))["message"])
        self.assertIn("nope", (await self.send(type="select_world", world_id="nope"))["message"])

    async def test_selecting_the_active_world_keeps_its_state(self) -> None:
        await self.send(type="select_world", world_id="tcm5_plant")
        before = main.sim
        await self.send(type="select_world", world_id="tcm5_plant")
        self.assertIs(main.sim, before)
        self.assertIn("tcm5_plant", before.step(0.1)["world_ids"])


class NominalOperationTest(unittest.TestCase):
    def run_plant(self, cls, seconds=120, **controls):
        plant = cls()
        plant.update_controls(controls)
        return [plant.step(0.1) for _ in range(seconds * 10)]

    def test_no_alarms_or_warnings_in_normal_running(self) -> None:
        for cls in (main.Tcm5PlantAdapter,):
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
        for cls in (main.Tcm5PlantAdapter,):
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


class StartWorldTest(unittest.IsolatedAsyncioTestCase):
    async def start_with(self, world: str) -> str:
        main.sim = main.Tcm5PlantAdapter()
        with (
            mock.patch.dict(os.environ, FORGEWORLD_START_WORLD=world),
            mock.patch.object(main.twin, "start"),  # no background process in this test
        ):
            async with main.lifespan(main.app):
                return main.sim.name

    async def test_the_configured_world_runs_without_a_studio(self) -> None:
        self.assertEqual(await self.start_with("es_hsm_v31"), "es_hsm_v31")

    async def test_a_world_without_a_simulation_does_not_stop_the_start(self) -> None:
        with self.assertLogs("uvicorn.error", "WARNING"):
            self.assertEqual(await self.start_with("my_plant"), "tcm5")


class SimLoopTest(unittest.IsolatedAsyncioTestCase):
    async def test_loop_survives_a_failing_step(self) -> None:
        main.sim = main.Tcm5PlantAdapter()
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
