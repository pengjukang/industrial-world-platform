"""Search and tracing in the specifications and control code, on a small library made up for the test."""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import library
import server

CODE = """float limit_defaults(float x) {
    p->v_trip = V_TRIP; // V
    if (x > p->v_trip) return 0.0f;
    return x;
}
#define V_TRIP 1750.0f""".splitlines()


def entry(name, title, machine, text="", **more):
    return {"id": name, "title": title, "machine": machine, "file": "docs/a.md", "line": 1, "kind": "document", "text": text, **more}


DATA = {
    "built": "2027-01-01", "commits": {"model": "abc", "specs": "def"}, "compiler": ["src/a.c:3:9: warning: v_trip looks odd [-Wshadow]"],
    "files": {"src/a.c": CODE},
    "entries": [
        entry("design_basis 1", "Load shedding", "35 kV star SST", "## Load shedding\nLoad is shed in steps of 5 %.\n"),
        entry("design_spec 8.4", "Load shedding", "13.8 kV delta SST", "## Load shedding\nLoad is shed in steps of 10 %.\n" + "x\n" * 4000),
        entry("src/a.c:limit_defaults", "limit_defaults (C)", "35 kV star SST", file="src/a.c", line=1, end=5, kind="code"),
    ],
}


class LibraryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.library = library.Library(DATA)
        patch = mock.patch.object(library, "library", lambda: self.library)
        patch.start()
        self.addCleanup(patch.stop)

    def test_hits_are_kept_apart_by_machine(self) -> None:
        found = json.loads(server.search_sst_library("load shedding steps"))
        self.assertEqual([h["id"] for h in found["this_sst"]["hits"]], ["design_basis 1"])
        self.assertEqual([h["id"] for h in found["spec_pack"]["hits"]], ["design_spec 8.4"])
        self.assertIn("another machine", found["spec_pack"]["what"])
        self.assertFalse(json.loads(server.search_sst_library("x", "manual"))["ok"])

    def test_code_is_read_with_its_line_numbers(self) -> None:
        for name in ("src/a.c:limit_defaults", "limit_defaults", "limit_defaults()", "a.c:1-5"):
            self.assertIn("3:     if (x > p->v_trip)", json.loads(server.read_sst_library(name))["text"], name)
        self.assertEqual(json.loads(server.read_sst_library("nothing of this"))["ok"], False)
        self.assertEqual(json.loads(server.read_sst_library("a.c:3-3"))["settings_used"], {"v_trip": "1750.0f (V), src/a.c:2"})

    def test_long_sections_come_in_parts(self) -> None:
        first, second = (json.loads(server.read_sst_library("design_spec 8.4", part)) for part in (1, 2))
        self.assertEqual((first["part"], second["part"]), ("1 of 2", "2 of 2"))
        self.assertLessEqual(len(first["text"]), library.PAGE)

    def test_a_name_is_traced(self) -> None:
        found = json.loads(server.trace_in_code("v_trip"))
        self.assertEqual(found["set_at"], ["src/a.c:2 in limit_defaults: p->v_trip = V_TRIP; // V"])
        self.assertEqual(found["count"], {"set_at": 1, "used_at": 1})
        self.assertEqual(len(found["compiler"]), 1)
        self.assertFalse(json.loads(server.trace_in_code("trip"))["ok"])

    def test_settings_have_the_value_in_use(self) -> None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
        import build_library

        source = """class AttrDict(dict):
    __getattr__, __setattr__ = dict.__getitem__, dict.__setitem__
def _build_base_params():
    P = AttrDict(
        bus=AttrDict(
            R_d=0.01,
            tau_bess=1e-3,      # answer of the battery converter (s)
        ),
        ctl=AttrDict(ctl01=AttrDict(Kp_i=97.7)),
    )
    return P
def sst_build_params(grid_class):
    P = _build_base_params()
    P.bus.R_d *= 0.5  # same droop voltage
    return P
"""
        files = {build_library.PARAMS: source.encode(), "controllers/components.py": b"class CTL01PRCurrentBlock:\n"}
        found = {e["id"]: e for e in build_library.settings(files, Path(sys.executable))}
        self.assertEqual(set(found), {"setting bus.R_d", "setting bus.tau_bess", "setting ctl.ctl01.Kp_i"})
        self.assertIn("data center: 0.005\nWritten in the file, for the 13.8 kV base: 0.01\nSet again at line 14", found["setting bus.R_d"]["text"])
        self.assertIn("answer of the battery converter", found["setting bus.tau_bess"]["text"])
        self.assertIn("PR Current loop, gain", found["setting ctl.ctl01.Kp_i"]["title"])
        shelf = library.Library({**DATA, "entries": [*DATA["entries"], *found.values()]})
        self.assertEqual(shelf.search("battery DC/DC converter droop R_d", "settings")[0]["id"], "setting bus.R_d")
        self.assertEqual(shelf.read("P.bus.R_d")["id"], "setting bus.R_d")

    def test_a_search_on_grid_strength_or_ageing_brings_the_checked_answer(self) -> None:
        for query in ("PLL gains SCR relationship", "grid impedance estimation", "ageing estimator", "CTL-27"):
            self.assertIn("| 2 or less | 8 |", json.loads(server.search_sst_library(query))["checked_answer_first"], query)
        for query in ("limit trip", "description of the package"):
            self.assertNotIn("checked_answer_first", json.loads(server.search_sst_library(query)), query)

    def test_without_the_library_the_agent_is_told(self) -> None:
        with mock.patch.object(library, "library", lambda: None):
            for reply in (server.search_sst_library("x"), server.read_sst_library("x"), server.trace_in_code("x")):
                self.assertIn("not on this machine", reply)

    def test_every_topic_of_the_handbook_is_announced(self) -> None:
        text = " ".join((server.microgrid_handbook.__doc__ or "").split())
        for topic in server.HANDBOOK:
            self.assertIn(topic, text)
            self.assertLess(len(server.HANDBOOK[topic]), 6000, topic)


if __name__ == "__main__":
    unittest.main()
