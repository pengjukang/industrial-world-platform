import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import coils
from coils import CoilHistory, summarize
from twin import TWIN_DIR

SAMPLE = json.loads((TWIN_DIR / "coil.sample.json").read_text())


def numbered(i: int) -> dict:
    return {**copy.deepcopy(SAMPLE), "coil": i}


class SummaryTest(unittest.TestCase):
    def test_a_recorded_coil_is_graded(self) -> None:
        summary = summarize(SAMPLE)
        self.assertEqual(summary["quality"], "good")
        ct = summary["results"]["ct_c"]
        self.assertEqual((ct["min"], ct["max"]), (min(SAMPLE["profile"]["ct_c"]), max(SAMPLE["profile"]["ct_c"])))

    def test_share_within_tolerance_and_grade_follow_the_readings(self) -> None:
        coil = numbered(1)
        coil["profile"]["ct_c"] = [550, 569, 571, None, 600]
        summary = summarize(coil)
        self.assertEqual(summary["results"]["ct_c"]["within_pct"], 50)
        self.assertEqual(summary["quality"], "marginal")
        coil["profile"]["thickness_mm"] = [2.06, 2.06]
        self.assertEqual(summarize(coil)["quality"], "reject")

    def test_unusable_coils_are_rejected(self) -> None:
        for change in ({"spacing_m": 0}, {"length_m": float("nan")}, {"coil": "1"},
                       {"profile": {**SAMPLE["profile"], "fdt_c": []}}):
            with self.subTest(change=change), self.assertRaises((ValueError, KeyError, TypeError)):
                summarize({**SAMPLE, **change})


class HistoryTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "data" / "coils.jsonl"

    def test_history_survives_a_restart_without_duplicates(self) -> None:
        history = CoilHistory(self.path)
        for i in (1, 2, 2):
            history.add(numbered(i))
        again = CoilHistory(self.path)
        self.assertEqual([c["coil"] for c in again.summaries()], [2, 1])
        self.assertEqual(again.coils[again.latest]["profile"], SAMPLE["profile"])
        self.assertNotIn("profile", again.summaries()[0])

    def test_a_damaged_line_loses_only_that_coil(self) -> None:
        with mock.patch.object(coils, "KEEP", 3):
            history = CoilHistory(self.path)
            history.add(numbered(1))
            with self.path.open("a") as file:
                file.write('{"coil": 2, "cut off\n')
            with self.assertLogs("uvicorn.error", "WARNING"):
                self.assertEqual(len(CoilHistory(self.path).coils), 1)

    def test_only_the_latest_coils_are_kept(self) -> None:
        with mock.patch.object(coils, "KEEP", 3):
            history = CoilHistory(self.path)
            for i in range(20):
                history.add(numbered(i))
                self.assertLessEqual(len(self.path.read_text().splitlines()), 6)
            for h in (history, CoilHistory(self.path)):
                self.assertEqual([c["coil"] for c in h.summaries()], [19, 18, 17])


if __name__ == "__main__":
    unittest.main()
