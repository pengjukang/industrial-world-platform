import asyncio
import copy
import json
import unittest
from unittest import mock

from fastapi import WebSocketDisconnect

import twin as twin_module
from mill_state import MillState
from twin import LAYOUTS, MODEL_VERSION, TWIN_DIR, HsmTwin, build_frame, hmi_page

SAMPLE = json.loads((TWIN_DIR / "snapshot.sample.json").read_text())
COIL = json.loads((TWIN_DIR / "coil.sample.json").read_text())


class FrameTest(unittest.TestCase):
    def test_rolling_snapshot_becomes_telemetry(self) -> None:
        frame = build_frame(SAMPLE, "es_hsm_v31")
        for i, stand in enumerate(SAMPLE["finishing"]["stands"]):
            live = frame["equipment"][f"hsm_f{i + 1}"]
            self.assertEqual(live["force_kn"], round(stand["force_mn"] * 1000))
            self.assertEqual(live["exit_gauge_mm"], stand["exit_mm"])
        self.assertEqual(frame["tags"]["hsm.fdt"], SAMPLE["finishing"]["fdt_c"])
        self.assertEqual(frame["tags"]["hsm.f1.force"], frame["equipment"]["hsm_f1"]["force_kn"])
        self.assertEqual(frame["alarms"], [])
        # Nothing is coiling yet, so no coil temperature is claimed.
        self.assertNotIn("temp_c", frame["equipment"]["hsm_coiler_1"])

    def test_descalers_and_coilbox_show_a_temperature_only_while_they_hold_steel(self) -> None:
        snap = copy.deepcopy(SAMPLE)
        machines = {"descaler": "hsm_descaler", "bar_descaler": "hsm_scale_breaker", "coilbox": "hsm_coilbox"}
        for stage in machines:
            snap[stage] = None
        idle = build_frame(snap, "es_hsm_v31")["equipment"]
        for stage, equipment_id in machines.items():
            self.assertNotIn("temp_c", idle[equipment_id])
            snap[stage] = {"slab": 1, "temp_c": 1100}
            self.assertEqual(build_frame(snap, "es_hsm_v31")["equipment"][equipment_id]["temp_c"], 1100)

    def test_every_mapped_equipment_exists_in_its_world(self) -> None:
        for world_id in LAYOUTS:
            world = json.loads((TWIN_DIR.parents[1] / f"worlds/{world_id}.world.json").read_text())
            ids = {e["id"] for e in world["equipment"]}
            self.assertLessEqual(build_frame(SAMPLE, world_id)["equipment"].keys(), ids)

    def test_overload_and_hmi_alarms_reach_the_equipment(self) -> None:
        snap = copy.deepcopy(SAMPLE)
        snap["finishing"]["stands"][2]["force_mn"] = snap["finishing"]["stands"][2]["max_force_mn"]
        snap["alarms"] = [
            {"id": "force_high", "message": "F3 roll force HIGH", "severity": "alarm"},
            {"id": "ct_high", "message": "CT HIGH", "severity": "warning"},
            {"id": "looper_0", "message": "Looper 1", "severity": "warning"},
            {"id": "furnace_low", "message": "Furnace", "severity": "alarm"},
        ]
        alarms = {a["equipmentId"]: a["severity"] for a in build_frame(snap, "es_hsm_v31")["alarms"]}
        self.assertEqual(alarms, {"hsm_f3": "alarm", "hsm_coiler_1": "warning",
                                  "hsm_f2": "warning", "hsm_furnace_1": "alarm"})

    def test_page_is_the_original_plus_one_script(self) -> None:
        original = twin_module.HMI_FILE.read_text(encoding="utf-8")
        script = f'<script src="/hmi/publisher.js" data-model="{MODEL_VERSION}"></script>\n'
        self.assertEqual(hmi_page().replace(script, ""), original)


class FakeSocket:
    """An HMI copy that answers a release with its state, like publisher.js."""

    def __init__(self, source: str, own_state=None, answers=True, model=MODEL_VERSION) -> None:
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.received: list[dict] = []
        self.state = own_state
        self.answers = answers
        self.closed = False
        self.say({"type": "hello", "source": source, "model": model, "state": own_state})

    def say(self, message) -> None:
        self.incoming.put_nowait(json.dumps(message))

    def leave(self) -> None:
        self.incoming.put_nowait(None)

    async def accept(self) -> None: ...

    async def close(self, code: int) -> None:
        self.closed = True

    async def receive_text(self) -> str:
        raw = await self.incoming.get()
        if raw is None:
            raise WebSocketDisconnect(1000)
        return raw

    async def send_text(self, text: str) -> None:
        message = json.loads(text)
        self.received.append(message)
        if message["type"] == "lead" and message["state"]:
            self.state = message["state"]
        elif message["type"] == "release" and self.answers:
            self.say({"type": "state", "state": self.state})


class HandoverTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.twin = HsmTwin()
        self.tasks = []

    async def asyncTearDown(self) -> None:
        for task in self.tasks:
            task.cancel()

    async def join(self, *args, **kwargs) -> FakeSocket:
        ws = FakeSocket(*args, **kwargs)
        self.tasks.append(asyncio.create_task(self.twin.serve_source(ws)))
        await asyncio.sleep(0.02)
        return ws

    async def test_process_moves_to_the_hmi_and_back(self) -> None:
        background = await self.join("background")
        self.assertEqual(background.received, [{"type": "lead", "state": None}])
        background.state = {"coil": 4}

        hmi = await self.join("hmi")
        self.assertEqual(background.received[-1], {"type": "release"})
        self.assertEqual(hmi.received, [{"type": "lead", "state": {"coil": 4}}])
        self.assertEqual(self.twin.step(0)["source"], "hmi")

        hmi.say({"type": "state", "state": {"coil": 5}})
        await asyncio.sleep(0.01)
        hmi.leave()
        await asyncio.sleep(0.02)
        self.assertEqual(background.received[-1], {"type": "lead", "state": {"coil": 5}})

    async def test_only_the_leader_is_heard(self) -> None:
        background = await self.join("background")
        hmi = await self.join("hmi")
        background.say({"type": "snapshot", "data": SAMPLE})
        await asyncio.sleep(0.01)
        self.assertIn("waiting", self.twin.step(0))
        hmi.say({"type": "snapshot", "data": SAMPLE})
        await asyncio.wait_for(self.twin.wait(), 1)
        self.assertEqual(self.twin.step(0)["time_sec"], SAMPLE["time"])

    async def test_finished_coils_enter_the_history_once(self) -> None:
        background = await self.join("background")
        self.assertIsNone(self.twin.step(0)["latest_coil"])
        background.say({"type": "coil", "data": COIL})
        background.say({"type": "coil", "data": COIL})
        await asyncio.sleep(0.02)
        self.assertEqual(len(self.twin.history.coils), 1)
        self.assertEqual(self.twin.step(0)["latest_coil"], self.twin.history.latest)
        self.assertFalse(background.closed)

    async def test_reconnecting_hmi_keeps_its_own_process(self) -> None:
        await self.join("background")
        hmi = await self.join("hmi", own_state={"coil": 9})
        self.assertEqual(hmi.received, [{"type": "lead", "state": None}])
        self.assertEqual(self.twin.saved.state, {"coil": 9})

    async def test_an_hmi_window_waits_for_the_first_campaign(self) -> None:
        self.twin.background = asyncio.create_task(asyncio.sleep(60))
        self.tasks.append(self.twin.background)
        hmi = await self.join("hmi")
        self.assertEqual(hmi.received, [])
        background = await self.join("background")
        self.assertEqual(background.received, [{"type": "lead", "state": None}])
        background.state = {"coil": 1}
        background.say({"type": "state", "state": {"coil": 1}})
        await asyncio.sleep(0.15)
        self.assertEqual(hmi.received, [{"type": "lead", "state": {"coil": 1}}])

    async def test_a_page_with_an_older_model_must_reload_first(self) -> None:
        background = await self.join("background")
        old_page = await self.join("hmi", own_state={"coil": 9}, model="older")
        self.assertEqual(old_page.received, [{"type": "reload"}])
        self.assertTrue(old_page.closed)
        self.assertIsNone(self.twin.saved.state)
        self.assertEqual(background.received, [{"type": "lead", "state": None}])

    async def restart_background(self, code: int) -> list:
        """The states given to a background copy that ends at once, and to the next one."""
        self.twin.saved.update({"coil": 4})
        started = []

        class Process:
            returncode = code

            async def wait(process) -> int:
                started.append(await self.join("background"))
                started[-1].leave()
                await asyncio.sleep(0.02)
                return code

        with (
            mock.patch.object(twin_module.asyncio, "create_subprocess_exec", mock.AsyncMock(return_value=Process())),
            mock.patch.object(twin_module, "RESTART_DELAY_SEC", 0),
            self.assertLogs("uvicorn.error", "ERROR"),
        ):
            self.twin.start()
            while len(started) < 2:
                await asyncio.sleep(0.01)
            self.twin.background.cancel()
            await asyncio.gather(self.twin.background, return_exceptions=True)
        return [ws.received[0]["state"] for ws in started[:2]]

    async def test_an_unusable_saved_state_does_not_stop_the_mill(self) -> None:
        self.assertEqual(await self.restart_background(code=1), [{"coil": 4}, None])

    async def test_an_orderly_or_forced_stop_keeps_the_saved_state(self) -> None:
        for code in (0, -2, -9):
            self.assertEqual(await self.restart_background(code), [{"coil": 4}, {"coil": 4}])

    async def test_a_saved_state_that_gives_bad_data_is_dropped(self) -> None:
        self.twin.saved.update({"coil": 4})
        with self.assertLogs("uvicorn.error", "ERROR"):
            background = await self.join("background")
            background.say({"type": "snapshot", "data": {"time": 1}})
            await asyncio.sleep(0.02)
        self.assertIsNone(self.twin.saved.state)

    async def test_silent_leader_does_not_block_a_takeover(self) -> None:
        original, twin_module.HANDOVER_TIMEOUT_SEC = twin_module.HANDOVER_TIMEOUT_SEC, 0.05
        try:
            await self.join("hmi", answers=False)
            second = await self.join("hmi")
            await asyncio.sleep(0.1)
            self.assertEqual(second.received[0]["type"], "lead")
        finally:
            twin_module.HANDOVER_TIMEOUT_SEC = original

    async def test_bad_messages_end_only_that_copy(self) -> None:
        with self.assertLogs("uvicorn.error", "ERROR"):
            hmi = await self.join("hmi")
            hmi.say({"type": "snapshot", "data": {"time": 1}})
            await asyncio.sleep(0.02)
        self.assertTrue(hmi.closed)
        self.assertIsNone(self.twin.leader)
        self.assertIn("waiting", self.twin.step(0))

    async def test_controls(self) -> None:
        with self.assertRaisesRegex(ValueError, "not running"):
            self.twin.update_controls({"running": False})
        hmi = await self.join("hmi")
        hmi.say({"type": "snapshot", "data": SAMPLE})
        await self.twin.wait()
        self.twin.step(0)
        self.twin.update_controls({"sim_speed": 10})
        self.twin.inject_disturbance(0.3, "hsm_f2")
        await asyncio.sleep(0.01)
        self.assertEqual(hmi.received[-2:], [{"type": "controls", "patch": {"sim_speed": 10}},
                                             {"type": "disturbance", "delta_mm": 0.3}])
        self.assertEqual(self.twin.step(0)["equipment"]["hsm_f2"]["status"], "alarm")
        self.twin.clear_faults()
        self.assertEqual(self.twin.step(0)["alarms"], [])
        with self.assertRaisesRegex(ValueError, "HMI"):
            self.twin.update_controls({"furnace_setpoint_c": 1200})


if __name__ == "__main__":
    unittest.main()
