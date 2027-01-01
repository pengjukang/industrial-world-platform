"""The SST test cases: the engine, the runner and the player. A whole case takes too long here."""

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import datacenter
import main
import parameters
import sst_tests
from adapter import Tcm5PlantAdapter
from blocks import global_id
from sst_tests import BENCH, CASES, CATALOGUE, Run, SstTests


def worker(*args: str) -> list[dict]:
    done = subprocess.run([sys.executable, "-B", str(BENCH / "worker.py"), *args], capture_output=True, text=True, check=True)
    return [json.loads(line) for line in done.stdout.splitlines()]


first_moments = worker("DC_SHORT_FULL", "0.01")[:-1]  # without the line for the result


def line(n: int, modules: bool, **changes: float) -> dict:
    row = {**first_moments[-1]["row"], "t": (n + 1) * sst_tests.RECORD_SEC, **changes}
    return {"row": row, "on": [], "grid": [1.0, 50.0], **({"modules": {"link": [1490.0] * 72, "bypass": [0] * 72}} if modules else {})}


def recorded(case: str = "SAG_60", records: int = 100, ok: bool = True) -> Run:
    run = Run(case)
    for n in range(records):
        run.add(line(n, n % sst_tests.MODULES_EVERY == 0, vbus=800.0 + n, i_flt=50.0 if n == 41 else 0.0))
    run.add({"check": [[ok, "bus as expected"]]})
    run.status, run.finished_at = "done", "2026-12-31T20:00:00+00:00"
    return run


class EngineTest(unittest.TestCase):
    def test_the_catalogue_is_the_engines(self) -> None:
        self.assertEqual(worker("--list"), [CATALOGUE])
        self.assertEqual({area: sum(c["area"] == area for c in CASES.values()) for area in ("sst", "dcdc")}, {"sst": 42, "dcdc": 6})

    def test_it_gives_the_dashboards_own_values(self) -> None:
        # Recorded by the dashboard at commit 1bcdafe (outputs/dashboard_runs.json.gz)
        reference = {
            "va": 0.19469, "ia": -0.014771, "P": 0.83294, "Pdc": 0.65005, "Pbat": 1.1172,
            "vbus": 793.51, "vdc1": 1487.4, "lmax": 1491.0, "tj": 40.797, "f": 49.763,
        }
        row = next(m["row"] for m in first_moments if m.get("row", {}).get("t") == 0.0095)
        for key, value in reference.items():
            self.assertAlmostEqual(row[key], value, delta=1e-3 * max(1.0, abs(value)), msg=key)


class EstimatorTest(unittest.TestCase):
    def test_ageing_found_by_the_controller_is_kept_and_shown(self) -> None:
        run = recorded()
        aged = {"r": [5.0] * 72, "f": [20.0] * 72, "al_r": [0] * 72, "al_f": [0] * 72, "r_valid": 1, "design": {"r": 5.0, "f": 20.0}}
        aged["r"][29], aged["al_r"][29] = 7.5, 1
        run.add({"check": [[True, "ok"]], "transformers": aged})
        run = Run.from_json(json.loads(json.dumps(run.to_json())))
        found = {p["parameter"]: p for p in parameters.of_test(run)["parameters"]}
        resistance = found["resistance of transformer and switches, part of design"]
        self.assertEqual((resistance["median"], resistance["alarm_in"]), (1.0, ["module 30 (phase B, position 6)"]))
        self.assertEqual(resistance["furthest_from_design"]["module 30 (phase B, position 6)"], 1.5)
        self.assertEqual(found["resonance of the transformer's tank, part of design"]["alarm_in"], [])

    def test_records_without_these_values_can_still_be_read(self) -> None:
        data = recorded().to_json()
        del data["transformers"]
        self.assertEqual(len(parameters.of_test(Run.from_json(data))["parameters"]), 4)

    def test_the_start_value_of_the_grid_strength_is_not_shown_as_measured(self) -> None:
        run = recorded()
        n = len(run.cols["t"])
        run.cols.update(scr=[5.0] * n, scr_true=[10.0] * n, probes=[0] * n)
        grid = parameters.of_test(run)["parameters"][0]
        self.assertIsNone(grid["estimate"])
        self.assertIn("start value 5", grid["note"])
        self.assertEqual(parameters.measured_in_tests({"SAG_60": run})["cases"], {})
        run.cols.update(scr=[9.9] * n, probes=[0] * (n - 1) + [1])
        self.assertEqual(parameters.measured_in_tests({"SAG_60": run})["cases"], {"SAG_60": {"measured": 9.9, "simulated": 10.0, "measurements": 1}})

    def test_the_engine_gives_them(self) -> None:
        last = worker("DC_SHORT_FULL", "0.01")[-1]["transformers"]
        self.assertEqual([len(last[k]) for k in ("r", "f", "al_r", "al_f")], [72] * 4)
        for key in ("r", "f"):  # they start at the design
            self.assertAlmostEqual(last[key][0] / last["design"][key], 1, delta=0.01)


class PlayerTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "sst_tests"
        self.tests = SstTests(self.folder)
        self.addCleanup(self.tests.stop)

    def keep(self, run: Run) -> None:
        self.tests.results[run.case] = run.summary()
        self.tests._save(run)

    def play_for(self, seconds: float) -> dict:
        for _ in range(round(seconds / 0.1)):
            self.tests.step(0.1)
        return self.tests.moment()

    def test_a_recorded_case_plays_in_slow_motion_and_survives_a_restart(self) -> None:
        self.keep(recorded())
        self.tests = SstTests(self.folder)
        self.assertEqual(self.tests.results["SAG_60"]["passed"], True)
        self.tests.play("SAG_60")
        now = self.play_for(1.0)  # 20 ms of the case at 1/50
        self.assertEqual((now["state"], now["t"]), ("playing", 0.02))
        self.assertEqual(now["values"]["vbus"], 839.0)
        # The fault current lasts one record only, between two frames, and is still shown.
        self.assertEqual(self.play_for(0.1)["values"]["i_flt"], 50.0)
        self.assertEqual(self.play_for(5)["state"], "finished")
        self.tests.seek(0.01)
        self.assertEqual(self.tests.moment()["t"], 0.01)
        self.tests.leave()
        self.assertIsNone(self.tests.moment())

    def test_the_live_values_return_after_the_end(self) -> None:
        self.keep(recorded())
        self.tests.play("SAG_60")
        self.assertNotIn("live_in", self.play_for(1))
        self.assertEqual(self.play_for(6)["state"], "finished")
        self.assertLessEqual(self.tests.moment()["live_in"], sst_tests.LIVE_AFTER_SEC)
        self.tests.seek(0.05)  # whoever still looks at it gets the full time again
        self.assertEqual(self.play_for(sst_tests.LIVE_AFTER_SEC - 1)["state"], "finished")
        self.assertIsNone(self.play_for(1.2))
        self.assertEqual(self.tests.results["SAG_60"]["passed"], True)

    def test_results_of_another_engine_are_not_shown(self) -> None:
        self.keep(recorded())
        with mock.patch.dict(CATALOGUE, engine="other"):
            self.assertEqual(SstTests(self.folder).results, {})

    def test_columns_from_a_record_on(self) -> None:
        self.keep(recorded())
        found = self.tests.columns("SAG_60", ["vbus", "nope"], since=98)
        self.assertEqual(found["cols"], {"t": [0.0495, 0.05], "vbus": [898.0, 899.0]})
        self.assertEqual((found["end"], found["passed"]), (100, True))
        self.assertIsNone(self.tests.columns("SAG_DEEP", ["vbus"]))

    def test_commands_are_checked(self) -> None:
        for attempt in (lambda: self.tests.start(["NOPE"]), lambda: self.tests.start([]), lambda: self.tests.play("SAG_60"),
                        lambda: self.tests.play("NOPE"), lambda: self.tests.set_speed(1.0), lambda: self.tests.seek(0.1)):
            with self.assertRaises(ValueError):
                attempt()

    def run_batch(self, script: str, cases: list[str]) -> dict:
        file = self.folder.parent / "worker.py"
        file.write_text(script)
        with mock.patch.object(sst_tests, "BENCH", self.folder.parent):
            self.tests.start(cases)
            deadline = time.monotonic() + 20
            while self.tests.progress()["done"] < len(cases):
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
        return self.tests.progress()

    def test_a_batch_is_computed_and_played_one_after_the_other(self) -> None:
        lines = "\n".join(json.dumps(line(n, n % 4 == 0)) for n in range(20))
        script = f"import sys\nprint({lines!r})\nprint('{{\"check\":[[' + str(sys.argv[1] != 'SAG_DEEP').lower() + ',\"x\"]]}}')"
        progress = self.run_batch(script, ["SAG_60", "SAG_DEEP", "OVERLOAD"])
        self.assertEqual((progress["total"], progress["done"], progress["passed"]), (3, 3, 2))
        shown = []
        for _ in range(200):
            self.tests.step(0.1)
            now = self.tests.moment()
            if shown[-1:] != [now["case"]]:
                shown.append(now["case"])
        self.assertEqual(shown, ["SAG_60", "SAG_DEEP", "OVERLOAD"])
        self.assertEqual(self.tests.moment()["state"], "finished")
        self.assertEqual(SstTests(self.folder).results["SAG_DEEP"]["passed"], False)

    def test_a_worker_that_fails_keeps_the_earlier_result(self) -> None:
        self.keep(recorded())
        with self.assertLogs("uvicorn.error", "ERROR"):
            progress = self.run_batch("raise SystemExit('broken')", ["SAG_60"])
        self.assertEqual((progress["done"], progress["passed"]), (1, 0))
        self.assertEqual(self.tests.moment()["state"], "failed")
        self.assertEqual(next(c for c in self.tests.overview()["cases"] if c["id"] == "SAG_60")["status"], "failed")

    def test_stopping_ends_the_workers(self) -> None:
        file = self.folder.parent / "worker.py"
        file.write_text("import time\ntime.sleep(60)")
        with mock.patch.object(sst_tests, "BENCH", self.folder.parent):
            self.tests.start(["SAG_60", "SAG_DEEP"])
        states = {c["id"]: c["status"] for c in self.tests.overview()["cases"]}
        self.assertEqual((states["SAG_60"], states["OVERLOAD"]), ("computing", "not run"))
        workers = list(self.tests._workers.values())
        self.assertEqual(len(workers), 2)
        self.tests.stop()
        for w in workers:
            self.assertNotEqual(w.wait(5), 0)
        self.assertEqual(self.tests.progress()["total"], 0)
        self.assertIsNone(self.tests.moment())


class TwinTest(unittest.TestCase):
    """The played values must reach the machines of the 3D world."""

    def setUp(self) -> None:
        tests = SstTests()
        patch = mock.patch.object(datacenter.AiDatacenter, "tests", tests)
        patch.start()
        self.addCleanup(patch.stop)
        self.tests, self.dc = tests, datacenter.AiDatacenter()

    def show(self, changes: dict, on: list[list[str]], bypass: int | None = None) -> dict:
        run = Run("DC_SHORT_FULL")
        entry = line(0, True, **changes)
        entry["on"] = on
        if bypass is not None:
            entry["modules"]["bypass"][bypass] = 1
        run.add(entry)
        self.tests._active = {"DC_SHORT_FULL": run}
        self.tests._play(["DC_SHORT_FULL"])
        return self.dc.step(0.1)

    def test_open_breakers_faults_and_modules(self) -> None:
        frame = self.show({"cf1": 0, "dcbrk": 0, "Pload": 6.0, "vbus": 700.0, "act": 71, "mode": 2, "served": 60.0},
                          [["dc_main", "Short circuit on the 800 V bus"]], bypass=25)
        eq = frame["equipment"]
        self.assertFalse(eq["dc_feeder_1"]["closed"])
        self.assertEqual((eq["dc_feeder_1"]["power_kw"], eq["dc_feeder_2"]["power_kw"]), (0.0, 2000.0))
        self.assertEqual((eq["rack_1_01"]["voltage_v"], eq["rack_2_01"]["power_kw"]), (0.0, 125.0))
        self.assertEqual(frame["tags"]["dc.row2.power"], 2.0)
        self.assertEqual(eq["dc_main_1"]["status"], "alarm")
        self.assertEqual(frame["sst_test"]["on"][0][0], "dc_main_1")
        self.assertEqual(eq["sst_1"]["status"], "warning")
        # The other SSTs are not part of the test.
        self.assertEqual((eq["sst_2"]["status"], eq["sst_2"]["power_kw"], eq["rack_5_01"]["power_kw"]), ("offline", 0.0, 0.0))
        self.assertEqual(frame["tags"]["dc.sst2.power"], 0.0)
        self.assertEqual([s["sst"] for s in frame["datacenter"]["ssts"]], [1])
        self.assertIn("Module 2 of phase B is bypassed", [a["message"] for a in frame["alarms"]])
        self.assertEqual((frame["sst_test"]["mode"], frame["sst_test"]["mode_ok"]), ("Ride-through", False))
        self.assertEqual(frame["datacenter"]["served_pct"], 60)
        json.dumps(frame, allow_nan=False)

    def test_every_disturbance_names_a_machine(self) -> None:
        world = json.loads((Path(__file__).parents[2] / "worlds/ai_datacenter.world.json").read_text("utf-8"))
        machines = {e["id"] for e in world["equipment"]}
        text = (BENCH / "worker.py").read_text("utf-8")
        for name in ("grid_line", "hv_sst", "hv_relays", "dc_main", "dc_battery", "ess_dcdc", "sst", "dc_feeder_4"):
            self.assertIn(global_id(name, 1), machines)
            self.assertIn(name.rstrip("4"), text)

    def test_the_live_plant_waits_and_comes_back_unchanged(self) -> None:
        before = self.dc.step(0.1)
        volts, charge = self.dc.blocks[0].v, self.dc.blocks[0].soc
        self.show({"cf1": 0}, [])
        for _ in range(10):
            self.dc.step(0.1)
        with self.assertRaisesRegex(ValueError, "being played"):
            self.dc.update_controls({"battery_mw": 1})
        with self.assertRaisesRegex(ValueError, "being played"):
            self.dc.inject_disturbance(equipment_id="grid_line")
        self.dc.update_controls({"running": True})
        self.assertEqual((self.dc.blocks[0].v, self.dc.blocks[0].soc), (volts, charge))
        self.tests.leave()
        after = self.dc.step(0.1)
        self.assertNotIn("sst_test", after)
        self.assertEqual(after["alarms"], before["alarms"])
        self.assertTrue(after["equipment"]["dc_feeder_1"]["closed"])


class ServiceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tests = SstTests()
        for target in (mock.patch.object(main, "tests", tests), mock.patch.object(datacenter.AiDatacenter, "tests", tests)):
            target.start()
            self.addCleanup(target.stop)
        main.sim = Tcm5PlantAdapter()
        self.addCleanup(setattr, main, "sim", Tcm5PlantAdapter())

    async def test_cases_only_run_where_they_are_shown(self) -> None:
        run = '{"type":"sst_test","action":"run","cases":["SAG_60"]}'
        self.assertIn("Open the AI data center", (await main.handle_client_message(run))["message"])
        await main.select_world("ai_datacenter")
        for bad in ('"action":"run","cases":["NOPE"]', '"action":"fly"', '"action":"play","case":"SAG_60"', '"action":"speed","speed":3'):
            self.assertEqual((await main.handle_client_message('{"type":"sst_test",%s}' % bad))["type"], "error", bad)
        self.assertEqual(len(main.get_sst_tests()["cases"]), 48)
        for case in ("NOPE", "SAG_60"):
            with self.assertRaises(main.HTTPException):
                main.get_sst_test(case)


if __name__ == "__main__":
    unittest.main()
