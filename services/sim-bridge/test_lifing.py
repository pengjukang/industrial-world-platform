"""Lifing against the numbers printed in its source, and against hand-counted cycles."""

import unittest

import numpy as np

import lifing
from datacenter import junction_c


class LifingTest(unittest.TestCase):
    def test_the_examples_of_the_application_note(self) -> None:
        # AN 21-001, 2.3: a 60 K swing of a soldered silicon chip from 40 C and up to 150 C
        for mean, cycles in ((70, 880e3), (120, 260e3)):
            self.assertAlmostEqual(lifing.cycles_to_failure(60, mean, 2, "soldered chips", 1.0) / cycles, 1, delta=0.02)

    def test_rainflow_counts_as_in_astm_e1049(self) -> None:
        found = lifing.rainflow(np.array([-2, 1, -3, 5, -1, 3, -4, 4, -2.0]), 1.0)
        by_range: dict[float, float] = {}
        for size, _, _, n in found:
            by_range[size] = by_range.get(size, 0) + n
        self.assertEqual(by_range, {3: 0.5, 4: 1.5, 6: 0.5, 8: 1.0, 9: 0.5})
        self.assertEqual(lifing.rainflow(np.full(50, 80.0), 0.1), [])

    def test_training_swings_wear_and_smoothing_helps(self) -> None:
        t = np.arange(3000) * 0.1
        power = np.where(t % 2 < 1.4, 8.8, 3.8)
        found = lifing.estimate(np.vectorize(junction_c)(power), power, 0.1, junction_c, 2.5)
        sic = found["sic_modules"]
        self.assertEqual(sic["swings_per_hour"], 1800 - 6)
        self.assertLess(sic["typical_swing_with_battery_smoothing_k"], sic["typical_swing_k"] / 2)
        self.assertLess(sic["years_if_this_goes_on"]["worst_case_whole_swing"]["soldered chips"], 1)
        even = sic["years_if_this_goes_on"]["heatsink_stays_even"]["soldered chips"]
        self.assertTrue(isinstance(even, str) or even > 1, even)
        steady = lifing.estimate(np.full(3000, 118.0), np.full(3000, 8.8), 0.1, junction_c, 2.5)
        self.assertEqual(steady["sic_modules"]["years_if_this_goes_on"]["worst_case_whole_swing"]["soldered chips"], "more than 50")

    def test_capacitors_age_faster_when_hot(self) -> None:
        self.assertGreater(lifing.capacitor_hot_spot_c(9.0), lifing.capacitor_hot_spot_c(4.0) + 5)


if __name__ == "__main__":
    unittest.main()
