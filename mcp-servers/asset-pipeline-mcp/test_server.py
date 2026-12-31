"""Run with: uv --directory mcp-servers/asset-pipeline-mcp run python -m unittest"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server

CUBE = "v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 2 3\nf 1 2 4\nf 1 3 4\nf 2 3 4\n"
NEEDS_BLENDER = unittest.skipUnless(server._resolve_bin("blender"), "Blender is not installed")


class AssetToolsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.models = self.root / "assets" / "models"
        self.models.mkdir(parents=True)
        self.old = self.models / "coiler.glb"
        self.old.write_bytes(b"the old model")
        for name, value in {
            "MODELS_DIR": self.models,
            "PREVIEWS_DIR": self.root / "assets" / "previews",
        }.items():
            patch = mock.patch.object(server, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def files(self):
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.is_file())

    def fake_tools(self, run):
        return (
            mock.patch.object(server, "_resolve_bin", lambda name: name),
            mock.patch.object(server, "_run_cmd", run),
        )

    def test_names_cannot_leave_their_folder(self):
        run = mock.Mock(return_value={"ok": True})
        bins, cmd = self.fake_tools(run)
        source = self.root / "part.obj"
        source.write_text(CUBE)
        with bins, cmd:
            for bad in ("../../escaped", "/tmp/escaped", "a/b", "..", ".hidden", "a\\b", "x\n"):
                for call in (
                    lambda: server.generate_parametric_asset("tank", bad),
                    lambda: server.generate_parametric_asset(bad),
                    lambda: server.optimize_glb("a.glb", bad),
                    lambda: server.import_cad_to_glb(str(source), bad),
                    lambda: server.render_cycles_preview("a.glb", bad),
                    lambda: server.render_multi_angle_cycles("a.glb", bad),
                    lambda: server.render_world_cycles(bad),
                    lambda: server.render_world_cycles("es_hsm_v31", "main", bad),
                ):
                    res = json.loads(call())
                    self.assertFalse(res["ok"])
                    self.assertIn("plain file name", res["error"])
            self.assertFalse(json.loads(server.render_world_cycles("es_hsm_v31", "../x"))["ok"])
        run.assert_not_called()
        self.assertEqual(self.files(), ["assets/models/coiler.glb", "part.obj"])

    def test_a_bad_result_keeps_the_old_model(self):
        def writes_rubbish(cmd, timeout=0):
            for arg in cmd:
                if arg.endswith("coiler.glb"):
                    Path(arg).write_bytes(b"rubbish")
            return {"ok": True}

        for run in (writes_rubbish, lambda cmd, timeout=0: {"ok": True}, lambda cmd, timeout=0: {"ok": False}):
            bins, cmd = self.fake_tools(run)
            with bins, cmd:
                self.assertFalse(json.loads(server.generate_parametric_asset("coiler"))["ok"])
                self.assertFalse(json.loads(server.optimize_glb("x.glb", "coiler"))["ok"])
        self.assertEqual(self.old.read_bytes(), b"the old model")
        self.assertEqual(self.files(), ["assets/models/coiler.glb"])

    def test_a_slow_command_is_reported(self):
        res = server._run_cmd(["sleep", "5"], timeout=0.1)
        self.assertFalse(res["ok"])
        self.assertIn("without finishing", res["error"])

    @NEEDS_BLENDER
    def test_cad_import(self):
        source, empty = self.root / "part.obj", self.root / "empty.obj"
        source.write_text(CUBE)
        empty.write_text("# nothing\n")
        run = lambda *args: json.loads(server.import_cad_to_glb(*args))

        self.assertIn("not found", run(str(self.root / "missing.stl"), "coiler", True)["error"])
        self.assertIn("already exists", run(str(source), "coiler")["error"])
        self.assertFalse(run(str(empty), "coiler", True)["ok"])
        self.assertEqual(self.old.read_bytes(), b"the old model")

        self.assertTrue(run(str(source), "coiler", True)["ok"])
        self.assertIsNone(server._glb_problem(self.old))

    @NEEDS_BLENDER
    def test_generate(self):
        res = json.loads(server.generate_parametric_asset("tank"))
        self.assertTrue(res["ok"], res)
        self.assertIsNone(server._glb_problem(self.models / "tank.glb"))
        self.assertFalse(json.loads(server.generate_parametric_asset("tank", params_json="{bad"))["ok"])
        self.assertIsNone(server._glb_problem(self.models / "tank.glb"))


if __name__ == "__main__":
    unittest.main()
