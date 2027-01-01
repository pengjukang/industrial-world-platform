import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

import stability
import stability_plots
from sst_tests import CATALOGUE
from stability import RUNS, StabilityStudies, margins, setting_of

F = np.geomspace(2, 5000, 90)
F1, R_G, L_G, VOLT = 50.0, 2.6, 0.041, 28600.0


def records(ohm: float, henry: float, swing: float = 0.0, c_damp: float = 0.0, scale: float = 1.0) -> dict[str, dict]:
    """What the recorders would see with a resistance and a reactor in place of the SST, and a damping branch beside them.
    scale: of the admittance of resistance and reactor; a negative one makes the loop unstable."""
    z = stability.grid_dq(F, F1, R_G, L_G)
    y = scale * np.linalg.inv(stability.grid_dq(F, F1, ohm, henry))
    for k, sign in ((0, 1), (1, -1)):
        s = 2j * np.pi * (F + sign * F1)
        y[:, k, k] += s * c_damp / (1 + s * 100.0 * c_damp)
    load = np.linalg.inv(y)
    normal = {
        "f": F, "f1": F1, "r_g": R_G, "l_g": L_G, "l_s": henry, "z_base": 131.5, "c_damp": c_damp, "r_damp": 100.0,
        "v0": VOLT * np.exp(0.7j), "p_mw": 9.0, "bat_mw": 0.3, "vbus": 800.0, "served": 100.0,
        "grid_connected": True, "swing": swing, "swing_hz": 14.0, **{k: np.zeros(len(F), complex) for k in ("bus", "load", "draw")},
        **{k: np.full(len(F), 5.0 + 1j) for k in ("e1", "e2", "v1", "v2", "i1", "i2")},
    }
    runs = {"none": normal}
    for kind, e in (("positive", [57.0, 3.0]), ("negative", [-2.0, 57.0])):
        i = np.linalg.solve(z + load, np.tile(np.array(e, complex)[:, None], (len(F), 1, 1)))
        v = load @ i
        runs[kind] = dict(normal)
        for name, x in (("e", np.tile(e, (len(F), 1))), ("v", v[..., 0]), ("i", i[..., 0])):
            back = np.exp(0.7j)  # recorded in a frame that is not turned along the voltage
            runs[kind] |= {f"{name}1": normal[f"{name}1"] + x[:, 0] * back, f"{name}2": normal[f"{name}2"] + np.conj(x[:, 1]) * back}
    bus = np.full(len(F), 0.5 + 0j)
    runs["bus"] = normal | {"bus": bus, "load": -bus / 0.072, "draw": -bus / 0.004 + bus / 0.072}
    return runs


class MarginsTest(unittest.TestCase):
    def test_a_loop_with_known_margins(self) -> None:
        # k / (1 + s)^3 reaches -1 at k = 8, where the angle is 180 degrees: at sqrt(3) rad/s
        for k, stable in ((2.0, True), (12.0, False)):
            found = margins(F, k / (1 + 1j * F / 100) ** 3)
            self.assertEqual(found["stable"], stable)
            if stable:
                self.assertAlmostEqual(found["gain_margin"][0], 20 * np.log10(8 / k), delta=0.1)
                self.assertAlmostEqual(found["gain_margin"][1], 173, delta=2)
                w = np.sqrt(k ** (2 / 3) - 1)
                self.assertAlmostEqual(found["phase_margin"][0], 180 - 3 * np.degrees(np.arctan(w)), delta=0.5)
            else:
                self.assertEqual(abs(found["encirclements"]), 2)  # a pair of growing swings

    def test_eigenvalues_are_followed(self) -> None:
        loop = np.zeros((len(F), 2, 2), complex)
        loop[:, 0, 0], loop[:, 1, 1] = 0.5 / (1 + 1j * F / 100), 12 / (1 + 1j * F / 100) ** 3
        self.assertFalse(margins(F, loop)["stable"])


class AssessmentTest(unittest.TestCase):
    def test_the_drawn_angle_has_no_jump(self) -> None:
        drawn = stability_plots.unwound([-10, 90, 170, -170, -90, 0, 90])
        self.assertEqual([round(x) for x in drawn], [-370, -270, -190, -170, -90, 0, 90])

    def test_known_impedances_are_found_again(self) -> None:
        m = stability.measure(records(137.0, 0.0175))
        np.testing.assert_allclose(np.linalg.inv(m["y"]), stability.grid_dq(F, F1, 137.0, 0.0175), atol=1e-6)
        self.assertLess(m["recorder_error"].max(), 1e-9)
        np.testing.assert_allclose(1 / m["y_rack"], -0.072)
        np.testing.assert_allclose(m["z_bus"], 0.004)

    def test_a_damping_branch_at_the_connection_does_not_change_the_verdict(self) -> None:
        # Its resistance leaves the curve at 90 degrees at the highest frequency, which is not a turn around -1
        setting = setting_of(10, 95, 0, 3, {})
        found = stability.assess(records(137.0, 0.0175, c_damp=0.5e-6), setting)
        self.assertEqual(found["poc_35kv"]["encirclements_of_minus_1"], 0)
        self.assertEqual(found["verdict"], "stable with good margins")
        # An SST that answers the wrong way round is unstable on this grid, with the branch and without
        for c_damp in (0.0, 0.5e-6):
            runs = records(20.0, 0.0175, c_damp=c_damp, scale=-1.0)
            self.assertEqual(stability.assess(runs, setting)["verdict"], "unstable", c_damp)

    def test_report_and_plots(self) -> None:
        setting = setting_of(10, 95, 0, 3, {})
        found = stability.assess(records(137.0, 0.0175), setting)
        self.assertEqual(found["verdict"], "stable with good margins")
        self.assertFalse(found["poc_35kv"]["middlebrook_met"])  # two reactors: harmless, but not below one half
        self.assertTrue(found["bus_800v"]["middlebrook_met"])
        self.assertEqual(found["bus_800v"]["rack_impedance_at_low_frequency_mohm"], -72)
        for draw in stability.PLOTS.values():
            svg = draw(found["curves"], setting)
            self.assertTrue(svg.startswith("<svg") and "nan" not in svg and "SCR 10" in svg)

    def test_swinging_has_no_margins(self) -> None:
        found = stability.assess(records(137.0, 0.0175, swing=0.1), setting_of(1.3, 95, 0, 3, {}))
        self.assertEqual(found["verdict"], "no steady operation")
        self.assertNotIn("curves", found)

    def test_fewer_ssts_see_a_stronger_grid(self) -> None:
        self.assertEqual(setting_of(4, 95, 0, 1, {})["scr_per_sst"], 12)
        self.assertAlmostEqual(setting_of(4, 50, 3, 3, {})["grid_pu"], 0.5 - 1 / stability.MODEL["mw"], 3)
        with self.assertRaises(ValueError):
            setting_of(4, 95, 0, 3, {"no_such_gain": 2})


class StudiesTest(unittest.TestCase):
    def sweep(self, studies: StabilityStudies, setting: dict) -> dict:
        studies.start(setting)
        for _ in range(1000):
            if studies.status["state"] != "sweeping":
                break
            time.sleep(0.01)
        return studies.status

    def test_a_study_is_kept_and_not_repeated(self) -> None:
        ran = []

        def run(kind: str, setting: dict, folder: Path) -> None:
            ran.append(kind)
            np.savez(folder / f"{kind}.npz", **records(137.0, 0.0175)[kind])

        setting = setting_of(10, 95, 0, 3, {})
        with tempfile.TemporaryDirectory() as name:
            found = self.sweep(StabilityStudies(Path(name), run=run), setting)
            self.assertEqual((found["state"], len(found["plots"]), sorted(ran)), ("done", 5, sorted(RUNS)))
            again = StabilityStudies(Path(name), run=run)
            self.assertEqual(again.start(setting)["id"], found["id"])
            self.assertIn("grid is the source", again.status["poc_35kv"]["middlebrook_meaning"])
            self.assertIn("Met", again.status["bus_800v"]["middlebrook_meaning"])
            self.assertEqual(len(ran), 4)
            bus = again.status["bus_800v"]
            self.assertLess(bus["largest_ratio"]["db"], 0)
            self.assertIn("unlimited, which is the best case", bus["phase_margin"])
            _, study, plot = found["plots"][0].split("/")
            self.assertIn("<svg", again.plot(study, plot))
            with self.assertRaises(KeyError):
                again.plot(study, "../secret")
            with mock.patch.dict(CATALOGUE, engine="other"):
                self.assertEqual(again.start(setting)["state"], "sweeping")
                for _ in range(500):
                    if again.status["state"] != "sweeping":
                        break
                    time.sleep(0.01)

    def test_a_failed_run_is_reported(self) -> None:
        def run(*_: object) -> None:
            raise RuntimeError("no model")

        self.assertIn("no model", self.sweep(StabilityStudies(run=run), setting_of(10, 95, 0, 3, {}))["error"])


if __name__ == "__main__":
    unittest.main()
