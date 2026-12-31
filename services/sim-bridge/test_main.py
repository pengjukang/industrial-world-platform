import asyncio
import json
import unittest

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
