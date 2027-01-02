"""Run with: uv --directory mcp-servers/sim-mcp run python -m unittest"""

import json
import unittest
from unittest import mock

import server

COIL = {"coil": 2, "key": "b-2", "spacing_m": 2, "limits": {"ct_c": {"marginal": 20}}}
OLDER = {**COIL, "coil": 1, "key": "a-1"}


class CoilToolsTest(unittest.TestCase):
    def ask(self, tool, replies, **args):
        asked = []

        def fetch(method, path, body=None):
            asked.append(path)
            return json.loads(json.dumps(replies[path]))

        with mock.patch.object(server, "_fetch", fetch):
            return json.loads(tool(**args)), asked

    def test_lists_the_newest_coils(self):
        result, _ = self.ask(server.list_coils, {"/api/coils": [COIL, OLDER]}, limit=1)
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["limits"], COIL["limits"])
        self.assertEqual(result["coils"], [{"coil": 2, "key": "b-2"}])

    def test_the_latest_coil_is_the_default(self):
        profile = {"ct_c": [550, 552, None, 540, 541]}
        replies = {"/api/coils": [COIL, OLDER], "/api/coils/b-2": {**COIL, "profile": profile}}
        result, asked = self.ask(server.get_coil, replies, sections=2)
        self.assertEqual(asked, ["/api/coils", "/api/coils/b-2"])
        self.assertEqual(
            result["profile"]["ct_c"],
            [
                {"from_m": 0, "to_m": 4, "mean": 551, "min": 550, "max": 552},
                {"from_m": 4, "to_m": 10, "mean": 540.5, "min": 540, "max": 541},
            ],
        )

    def test_sections_without_readings_and_short_coils(self):
        self.assertEqual(server._sections([], 2, 5), [])
        self.assertEqual([s["mean"] for s in server._sections([1, None], 2, 5)], [1, None])

    def test_problems_are_reported(self):
        down = {"ok": False, "error": "connection refused"}
        for tool in (server.list_coils, server.get_coil):
            self.assertEqual(self.ask(tool, {"/api/coils": down})[0], down)
        self.assertIn("No coil", self.ask(server.get_coil, {"/api/coils": []})[0]["error"])
        missing = {"ok": False, "status": 404, "error": "No coil"}
        self.assertEqual(self.ask(server.get_coil, {"/api/coils/x%2Fy": missing}, key="x/y")[0], missing)

    def test_rejected_gains_are_not_shown_as_a_proposal(self):
        found = {"state": "done", "verdict": "v", "gains_as_multiples_of_design": {"droop": 0.9}, "score": 0.9, "score_other_plants": {}, "design": {},
                 "proposed": {}, "finished_at": "", "about": "", "settings": {"droop": "40 now, 36 found"}, "better_than_design": False}
        self.assertNotIn("0.9}", server._tuning_report(dict(found)))
        self.assertNotIn("36 found", server._tuning_report(dict(found)))
        self.assertIn("36 found", server._tuning_report({**found, "better_than_design": True}))

    def test_a_running_search_is_not_waited_for(self):
        with mock.patch.object(server, "_fetch", return_value={"state": "searching", "runs_done": 3, "runs_total": 52}) as fetch:
            self.assertIn("Do not read it again now", server.get_sst_tuning("dcdc"))
        fetch.assert_called_once_with("GET", "/api/sst-tuning?converter=dcdc")

    def test_sst_tests_are_listed_without_details(self):
        case = {"id": "SAG_60", "title": "Sag", "group": "G", "area": "sst", "status": "done", "passed": True, "finished_at": "x",
                "note": "long", "check": [[True, "bus 714 to 868 V"]], "views": []}
        replies = {"/api/sst-tests": {"model": {"f": 50}, "cases": [case]}}
        listed, _ = self.ask(server.list_sst_tests, replies)
        self.assertEqual(listed["model"], {"f": 50})
        self.assertNotIn("check", listed["cases"][0])
        self.assertEqual(self.ask(server.list_sst_tests, replies, case="SAG_60")[0]["check"], case["check"])
        self.assertFalse(self.ask(server.list_sst_tests, replies, case="NOPE")[0]["ok"])

    def test_a_work_order_is_not_written_as_a_file(self):
        refused, asked = self.ask(server.write_report, {}, title="Work Order: CDU 5 B Strainer", text="Clean it")
        self.assertEqual((refused["ok"], asked), (False, []))
        written, _ = self.ask(server.write_report, {"/api/reports": {"ok": True, "plots": []}}, title="Work orders of this month", text="One")
        self.assertTrue(written["ok"])

    def test_a_system_test_tells_what_failed(self):
        cases = [{"id": "PLANT_A", "title": "A", "group": "G", "status": "done", "passed": False, "check": [[True, "fine"], [False, "bus 676 V"]], "panels": []}]
        replies = {"/api/system-tests": {"ok": True, "cases": cases}, "/api/system-tests/PLANT_A": {"alarms": [[10.1, "grid_line", "alarm", "lost"]]}}
        self.assertEqual(self.ask(server.run_system_tests, replies, cases=["PLANT_A"])[0]["not_passed"], {"PLANT_A": ["bus 676 V"]})
        self.assertEqual(self.ask(server.list_system_tests, replies, case="PLANT_A")[0]["alarms"], ["10.1 s, grid_line: lost"])
        self.assertEqual(self.ask(server.list_system_tests, replies, case="PLANT_...")[0][0]["passed"], False)
        self.assertFalse(self.ask(server.list_system_tests, replies, case="NOPE")[0]["ok"])
        # A model often asks the tool of the SST tests, and made up a voltage when that gave only an error.
        self.assertEqual(self.ask(server.analyze_sst_test, replies, case="PLANT_A")[0]["check"][1], [False, "bus 676 V"])


if __name__ == "__main__":
    unittest.main()
