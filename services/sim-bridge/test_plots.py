"""Plots of live, recorded and coil data."""

import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

import analysis
import main
import plots
from datacenter import AiDatacenter


class DrawingTest(unittest.TestCase):
    def test_a_spike_survives_thinning(self) -> None:
        x, y = np.arange(36000.0), np.zeros(36000)
        y[12345], y[20000] = 7.0, np.nan
        tx, ty = plots.thin(x, y)
        self.assertLessEqual(len(tx), 2 * plots.BUCKETS)
        self.assertEqual(np.nanmax(ty), 7.0)
        self.assertTrue((np.diff(tx) >= 0).all())

    def test_each_unit_gets_its_own_panel(self) -> None:
        x = np.arange(100.0)
        lines = [plots.Line("A <b>", "MW", x, x), plots.Line("B", "MW", x, 2 * x), plots.Line("C", "V", x, x + 800)]
        svg = plots.draw("Title & more", lines, "s")
        ET.fromstring(svg)
        self.assertEqual(svg.count("rotate(-90"), 2)
        self.assertNotIn("<b>", svg)

    def test_too_much_or_nothing_is_refused(self) -> None:
        x = np.arange(10.0)
        with self.assertRaises(ValueError):
            plots.draw("t", [plots.Line(str(i), "V", x, x) for i in range(5)], "s")
        with self.assertRaises(ValueError):
            plots.draw("t", [plots.Line("a", "V", x, x * np.nan)], "s")

    def test_spectrum_has_the_amplitude_of_a_sine(self) -> None:
        t = np.arange(2000) * 0.001
        found = plots.amplitudes(plots.Line("a", "V", t, 5 + 3 * np.sin(2 * np.pi * 50 * t)), 0.001)
        self.assertAlmostEqual(found.x[found.y.argmax()], 50, delta=0.6)
        self.assertAlmostEqual(found.y.max(), 3, delta=0.05)

    def test_plots_survive_a_restart_and_names_are_checked(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            name = plots.PlotStore(Path(folder)).add("<svg/>")
            again = plots.PlotStore(Path(folder))
            self.assertEqual(again.get(name), "<svg/>")
            for bad in ("../secret", "1-2"):
                with self.assertRaises(KeyError):
                    again.get(bad)


class RequestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        sim, cls.history = AiDatacenter(), analysis.History()
        for _ in range(300):
            cls.history.add(sim.step(0.1))

    def setUp(self) -> None:
        for patch in (mock.patch.object(main, "history", self.history), mock.patch.object(main, "_datacenter"),
                      mock.patch.object(main, "plot_store", plots.PlotStore())):
            patch.start()
            self.addCleanup(patch.stop)

    def plot(self, **request: object) -> dict:
        return main.make_plot(main.PlotRequest(**request))

    def test_live_signals_by_sst_and_machine(self) -> None:
        found = self.plot(signals=["sst_mw"], ssts=[1, 2, 3])
        self.assertEqual([line["line"][-5:] for line in found["lines"]], ["SST 1", "SST 2", "SST 3"])
        self.assertAlmostEqual(found["lines"][0]["last"], self.history.values("sst_mw", 1, 1)[-1], places=3)
        ET.fromstring(main.get_plot(found["plots"][0].split("/")[1]).body)
        same = self.plot(signals=["ssts[0].sst_mw", "sst_2.sst_mw", "ssts[2].sst_mw"], ssts=[0, 1, 2])
        self.assertEqual(same["lines"], found["lines"])
        found = self.plot(signals=["ess_3.cell_min_mv", "cdu_7_a.strainer_kpa"])
        self.assertEqual([line["unit"] for line in found["lines"]], ["mV", "kPa"])
        self.assertEqual(self.plot(signals=["sst_1.power_kw"])["lines"][0]["unit"], "kW")

    def test_wrong_names_say_what_exists(self) -> None:
        for signal, hint in (("power", "grid_mw"), ("ess_3.volts", "cell_min_mv"), ("sst_1.volts", "temp_c"), ("ssts[7].sst_mw", "only 3")):
            with self.assertRaises(main.HTTPException) as caught:
                self.plot(signals=[signal])
            self.assertEqual(caught.exception.status_code, 422)
            self.assertIn(hint, caught.exception.detail)

    def test_spectrum_names_the_training_rhythm(self) -> None:
        found = self.plot(signals=["load_mw"], kind="spectrum")
        self.assertAlmostEqual(found["lines"][0]["strongest_frequencies"][0]["hz"], 0.5, delta=0.03)

    def test_spectra_of_different_rates_are_refused(self) -> None:
        with self.assertRaises(main.HTTPException):
            self.plot(signals=["grid_mw", "ess_3.soc_pct"], kind="spectrum")

    def test_test_case_keeps_its_own_time(self) -> None:
        t = np.arange(400) * main.RECORD_SEC
        run = SimpleNamespace(cols={"t": list(t), "vbus": list(800 - 50 * (t > 0.1))}, records=400)
        case = next(iter(main.CASES))
        with mock.patch.object(main, "_recorded", return_value=run):
            title, _, lines, _ = main._plot_lines(main.PlotRequest(signals=["vbus"], cases=[case], t_from=0.05))
        self.assertIn(case, title)
        self.assertAlmostEqual(lines[0].x[0], 50, delta=0.6)
        self.assertAlmostEqual(float(lines[0].x[lines[0].y < 790][0]), 100, delta=1)

    def test_coil_with_target_and_limits(self) -> None:
        coil = {"key": "k", "coil": 7, "source": "simulation", "spacing_m": 5.0, "targets": {"thickness_mm": 2.0},
                "limits": {"thickness_mm": {"marginal": 0.02}}, "profile": {"thickness_mm": [2.0, None, 2.01]}}
        with mock.patch.dict(main.coils["simulation"].coils, {"k": coil}):
            _, _, lines, _ = main._plot_lines(main.PlotRequest(signals=["thickness_mm"], coil="k"))
            self.assertEqual(lines[0].limits, (1.98, 2.0, 2.02))
            self.assertEqual(lines[0].x[-1], 10)
            self.assertTrue(self.plot(signals=["thickness_mm"], coil="k")["ok"])


if __name__ == "__main__":
    unittest.main()
