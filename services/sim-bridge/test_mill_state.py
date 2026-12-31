import json
import tempfile
import unittest
from pathlib import Path

import test_twin
from mill_state import MillState
from twin import HsmTwin


class MillStateTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "data" / "mill_state.json"

    def test_a_restart_continues_with_the_last_saved_state(self) -> None:
        state = MillState(self.path, "v1")
        self.assertIsNone(state.state)
        state.update({"slab": 1})  # the first is written at once
        self.assertEqual(MillState(self.path, "v1").state, {"slab": 1})

        state.update({"slab": 2})  # too soon to write again
        self.assertEqual(MillState(self.path, "v1").state, {"slab": 1})
        state.save()  # an orderly stop
        self.assertEqual(MillState(self.path, "v1").state, {"slab": 2})
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["mill_state.json"])

    def test_a_changed_model_starts_over(self) -> None:
        MillState(self.path, "v1").update({"slab": 1})
        with self.assertLogs("uvicorn.error", "INFO"):
            self.assertIsNone(MillState(self.path, "v2").state)

    def test_an_unreadable_file_starts_over(self) -> None:
        self.path.parent.mkdir()
        for text in ("", "{", "[]", '{"model": "v1"}', '{"model": "v1", "state": 3}'):
            self.path.write_text(text)
            with self.assertLogs("uvicorn.error", "WARNING"):
                self.assertIsNone(MillState(self.path, "v1").state)

    def test_a_full_disk_does_not_stop_the_mill(self) -> None:
        self.path.parent.write_text("a file where the folder should be")
        with self.assertLogs("uvicorn.error", "ERROR"):
            state = MillState(self.path, "v1")
            state.update({"slab": 1})
        self.assertEqual(state.state, {"slab": 1})

    def test_discarding_sets_the_file_aside(self) -> None:
        state = MillState(self.path, "v1")
        state.update({"slab": 1})
        state.discard()
        state.save()
        self.assertIsNone(MillState(self.path, "v1").state)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["mill_state.old.json"])


class CoilAndStateTest(test_twin.HandoverTest):
    """With a file, the same handovers must work, and a coil must be saved with its state."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "mill_state.json"
        self.twin = HsmTwin(saved=MillState(self.path, "v1"))

    async def test_the_state_after_a_coil_is_saved_at_once(self) -> None:
        background = await self.join("background")
        for n in (1, 2):
            background.say({"type": "state", "state": {"coils": n}})
        await test_twin.asyncio.sleep(0.02)
        self.assertEqual(json.loads(self.path.read_text())["state"], {"coils": 1})
        background.say({"type": "coil", "data": test_twin.COIL})
        background.say({"type": "state", "state": {"coils": 3}})
        await test_twin.asyncio.sleep(0.02)
        self.assertEqual(json.loads(self.path.read_text())["state"], {"coils": 3})
        self.assertEqual(MillState(self.path, "v1").state, {"coils": 3})


if __name__ == "__main__":
    unittest.main()
