"""The permanent record of actions, and the fixed limits for agents."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import limits
import main
from action_log import ActionLog
from datacenter import AiDatacenter

AGENT = {"x-forgeworld-actor": "agent", "host": "127.0.0.1:4200"}
PERSON = {"host": "127.0.0.1:4200"}


def request(method: str, path: str, body: dict | None = None, headers: dict = PERSON) -> SimpleNamespace:
    """One request to the service, without a network and without its live loop."""
    sent: list[dict] = []
    scope = {"type": "http", "http_version": "1.1", "method": method, "path": path, "raw_path": path.encode(), "query_string": b"", "scheme": "http",
             "headers": [(k.encode(), v.encode()) for k, v in {"content-type": "application/json", **headers}.items()]}

    async def receive() -> dict:
        return {"type": "http.request", "body": b"" if body is None else json.dumps(body).encode(), "more_body": False}

    async def send(message: dict) -> None:
        sent.append(message)

    asyncio.run(main.app(scope, receive, send))
    text = b"".join(m.get("body", b"") for m in sent).decode()
    return SimpleNamespace(status_code=sent[0]["status"], text=text, json=lambda: json.loads(text))


class ActionLogTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "log" / "action_log.jsonl"

    def test_the_lines_of_one_action_are_joined_and_survive_a_restart(self) -> None:
        log = ActionLog(self.file)
        number = log.add("proposed", "agent", "set_microgrid_controls", asked={"reserve_pct": 60}, question="more reserve")
        log.add("command", "person", "controls", asked={"running": False})
        log = ActionLog(self.file)
        log.add("approved", "agent", "set_microgrid_controls", id=number)
        log.add("done", "agent", "set_microgrid_controls", id=number)
        latest = log.latest()
        self.assertEqual([a["action"] for a in latest], ["controls", "set_microgrid_controls"])
        self.assertEqual([s["kind"] for s in latest[1]["steps"]], ["proposed", "approved", "done"])
        self.assertEqual((latest[1]["result"], latest[1]["asked"]), ("done", {"reserve_pct": 60}))
        self.assertEqual(len(log.latest(by="person")), 1)
        self.assertEqual(log.intact(), {"ok": True, "lines": 4})

    def test_a_changed_or_missing_line_shows(self) -> None:
        log = ActionLog(self.file)
        for n in range(4):
            log.add("command", "person", "controls", asked={"n": n})
        whole = self.file.read_text()
        self.file.write_text(whole.replace('"n": 1', '"n": 7'))
        self.assertEqual(log.intact(), {"ok": False, "lines": 4, "first_bad_line": 2})
        lines = whole.splitlines(keepends=True)
        self.file.write_text("".join(lines[:2] + lines[3:]))
        self.assertFalse(log.intact()["ok"])

    def test_half_a_line_after_a_power_cut_does_not_stop_it(self) -> None:
        ActionLog(self.file).add("command", "person", "reset")
        with self.file.open("a") as out:
            out.write('{"at": "20')
        log = ActionLog(self.file)
        log.add("command", "person", "controls")
        self.assertEqual([a["action"] for a in log.latest()], ["controls", "reset"])
        self.assertFalse(log.intact()["ok"])

    def test_long_values_are_cut(self) -> None:
        log = ActionLog(self.file)
        log.add("proposed", "agent", "x", question="q" * 9000, asked={"a": "b" * 9000})
        self.assertLess(self.file.stat().st_size, 5000)
        self.assertTrue(log.intact()["ok"])


class LimitsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.sim = AiDatacenter()
        for _ in range(100):
            self.sim.step(0.1)

    def refused(self, **patch) -> str:
        with self.assertRaises(limits.Refused) as caught:
            limits.check(self.sim, patch)
        return str(caught.exception)

    def test_usual_changes_are_allowed(self) -> None:
        for patch in ({"ems_mode": "limit_grid", "grid_limit_mw": 24.5}, {"ems_mode": "reserve", "reserve_pct": 90.0}, {"battery_mw": 3.0},
                      {"rack_load_pct": 50.0}, {"load_profile": "steady"}, {"breakers": {"dc_feeder_3": False}}, {"breakers": {"dc_battery_1": False}}):
            limits.check(self.sim, patch)

    def test_the_grid_is_not_cut_off_while_the_batteries_cannot_carry_the_load(self) -> None:
        for breaker in ("hv_incoming", "hv_sst_2"):
            self.assertIn("SST 2", self.refused(breakers={breaker: False}))
        self.sim.update_controls({"rack_load_pct": 15.0})
        limits.check(self.sim, {"breakers": {"hv_incoming": False}})  # light enough for the batteries
        self.sim.inject_disturbance(equipment_id="grid_line")
        self.assertIn("carries only", self.refused(rack_load_pct=100.0))
        self.assertEqual(self.sim.controls["rack_load_pct"], 15.0)
        self.assertEqual(self.sim.blocks[0].controls, self.sim.controls)

    def test_only_one_row_and_one_battery_at_a_time(self) -> None:
        self.assertIn("2 rows", self.refused(breakers={"dc_feeder_1": False, "dc_feeder_9": False}))
        self.sim.update_controls({"breakers": {"dc_feeder_1": False, "dc_battery_1": False}})
        self.assertIn("2 rows", self.refused(breakers={"dc_feeder_2": False}))
        self.assertIn("2 batteries", self.refused(breakers={"dc_battery_3": False}))
        limits.check(self.sim, {"breakers": {"dc_feeder_1": True}})

    def test_the_batteries_keep_something_for_an_outage(self) -> None:
        self.assertIn("reserve of 30 %", self.refused(reserve_pct=30.0))
        self.assertIn("average need", self.refused(ems_mode="limit_grid", grid_limit_mw=15.0))
        for container in self.sim.blocks[1].containers:
            container.soc = 0.25
        self.assertIn("25 % charge", self.refused(battery_mw=5.0))

    def test_an_agent_cannot_change_the_plant_all_the_time(self) -> None:
        now = [0.0]
        pace = limits.Pace(lambda: now[0])
        for _ in range(limits.MOST_CHANGES):
            pace.check()
            pace.count()
        self.assertRaises(limits.Refused, pace.check)
        now[0] = limits.CHANGES_SEC + 1
        pace.check()


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = ActionLog(Path(folder.name) / "log.jsonl")
        for name, value in (("action_log", self.log), ("sim", AiDatacenter()), ("agent_pace", limits.Pace())):
            patcher = mock.patch.object(main, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_limit_holds_for_an_agent_and_not_for_a_person(self) -> None:
        cut = {"breakers": {"hv_incoming": False}}
        answer = request("POST", "/api/controls", cut, AGENT)
        self.assertEqual(answer.status_code, 403)
        self.assertIn("Not allowed for an agent", answer.text)
        self.assertTrue(main.sim.controls["breakers"]["hv_incoming"])
        self.assertEqual(request("POST", "/api/controls", cut, PERSON).status_code, 200)
        self.assertFalse(main.sim.controls["breakers"]["hv_incoming"])
        self.assertEqual([(a["by"], a["result"]) for a in self.log.latest()], [("person", "command"), ("agent", "refused")])

    def test_what_a_person_does_in_the_studio_is_kept_too(self) -> None:
        asyncio.run(main.handle_client_message('{"type": "controls", "patch": {"reserve_pct": 30}}'))
        asyncio.run(main.handle_client_message('{"type": "disturbance", "equipment_id": "grid_line"}'))
        self.assertEqual([(a["by"], a["action"], a["result"]) for a in self.log.latest()], [("person", "disturbance", "command"), ("person", "controls", "command")])

    def test_every_command_is_kept_also_one_that_fails(self) -> None:
        request("POST", "/api/disturbance", {"equipment_id": "nothing"}, AGENT)
        request("POST", "/api/disturbance", {"equipment_id": "grid_line"}, PERSON)
        request("POST", "/api/faults/clear", None, AGENT)
        request("POST", "/api/reset")
        self.assertEqual([(a["action"], a["result"]) for a in self.log.latest()],
                         [("reset", "command"), ("clear_faults", "command"), ("disturbance", "command"), ("disturbance", "failed")])

    def test_the_agent_service_can_add_lines_but_not_pose_as_a_person(self) -> None:
        entry = {"kind": "proposed", "action": "reset_simulation", "asked": {}, "specialist": "Energy management"}
        number = request("POST", "/api/action-log", entry, PERSON).json()["id"]
        request("POST", "/api/action-log", {"kind": "declined", "action": "reset_simulation", "id": number}, PERSON)
        self.assertEqual(request("POST", "/api/action-log", entry | {"by": "person"}, PERSON).status_code, 422)
        found = request("GET", "/api/action-log").json()
        self.assertEqual((found["intact"]["ok"], found["actions"][0]["result"], found["actions"][0]["by"]), (True, "declined", "agent"))
        json.dumps(found)
        self.assertEqual(request("DELETE", "/api/action-log").status_code, 405)


if __name__ == "__main__":
    unittest.main()
