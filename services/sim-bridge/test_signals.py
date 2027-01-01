"""Signal processing against signals with known content."""

import unittest

import numpy as np

import signals
from analysis import swing_period

DT = 0.0005
T = np.arange(1200) * DT


class SignalsTest(unittest.TestCase):
    def test_frequencies_and_amplitudes_are_found(self) -> None:
        found = signals.spectrum(800 + 20 * T + 5 * np.sin(2 * np.pi * 100 * T) + 1.5 * np.sin(2 * np.pi * 333 * T), DT)
        self.assertEqual(len(found["peaks"]), 2)
        for peak, (hz, size) in zip(found["peaks"], ((100, 5), (333, 1.5)), strict=True):
            self.assertAlmostEqual(peak["hz"], hz, delta=0.5)
            self.assertAlmostEqual(peak["amplitude"], size, delta=0.05)
        self.assertEqual(found["highest_hz"], 1000)

    def test_harmonics_do_not_need_whole_periods(self) -> None:
        w = 2 * np.pi * 50 * T[:1111]
        found = signals.spectrum(np.sin(w) + 0.05 * np.sin(5 * w + 1) + 0.03 * np.sin(7 * w), DT, 50.0)["harmonics"]
        self.assertAlmostEqual(found["thd_pct"], 100 * np.hypot(0.05, 0.03), delta=0.05)
        self.assertEqual(list(found["largest_pct_of_fundamental"])[:2], ["5", "7"])

    def test_wavelets_tell_when(self) -> None:
        burst = np.where((T > 0.2) & (T < 0.3), 10 * np.sin(2 * np.pi * 200 * T), 0.0)
        bands = signals.wavelet(800 + burst, DT)["bands"]
        strongest = max(bands, key=lambda b: b["largest_amplitude"])
        self.assertTrue(140 < strongest["hz"] < 280, strongest)
        self.assertTrue(200 <= strongest["at_ms"] <= 300 and strongest["strong_from_ms"] > 180 and strongest["strong_to_ms"] < 320)

    def test_a_step_is_dated(self) -> None:
        noise = np.random.default_rng(1).normal(0, 0.1, len(T))
        found = signals.wavelet(800 + noise - 100 * (T >= 0.25), DT)["sudden_changes"]
        self.assertEqual([c["ms"] for c in found], [250.0])
        self.assertAlmostEqual(found[0]["largest_step"], -100, delta=1)

    def test_constant_and_short_signals(self) -> None:
        self.assertEqual(signals.spectrum(np.full(100, 5.0), DT)["rms_around_mean"], 0)
        self.assertEqual(signals.wavelet(np.full(100, 5.0), DT)["sudden_changes"], [])
        with self.assertRaises(ValueError):
            signals.spectrum(np.arange(10.0), DT)

    def test_the_period_of_a_swing(self) -> None:
        t = np.arange(600) * 0.1
        self.assertAlmostEqual(swing_period(np.where(t % 2 < 1.4, 8.8, 3.8), 0.1), 2.0, delta=0.05)
        self.assertIsNone(swing_period(np.random.default_rng(2).normal(size=600), 0.1))
        self.assertIsNone(swing_period(np.full(600, 8.8), 0.1))


if __name__ == "__main__":
    unittest.main()
