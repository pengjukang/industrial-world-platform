import io
import json
import os
import stat
import tarfile
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta
from pathlib import Path

import backup
from backup import BackupError, Backups, read_archive

NOW = datetime(2027, 1, 5, 13, 0)
SECRETS = ("services/sim-bridge/data/plant_password", "services/sim-bridge/data/plant_client.pem",
           "services/agent/data/claude_api_key", "services/gateway/data/notes.txt", ".env", "worlds/.env",
           "assets/uploads/.hidden")


class BackupTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.project = self.root / "project"
        self.contents = {
            "services/sim-bridge/data/coils.jsonl": b'{"coil": 1}\n{"coil": 2}\n',
            "services/sim-bridge/data/mill_state.json": b'{"t": 1}',
            "services/gateway/data/access.json": b'{"operators": []}',
            "worlds/a.world.json": b"{}",
            "assets/uploads/pump 1.glb": bytes(range(256)),
        }
        for name, data in self.contents.items():
            self.put(name, data)
        for name in SECRETS:
            self.put(name, b"SECRET")
        self.log, self.reply = self.root / "sent.log", self.root / "reply"
        self.reply.write_text("0")
        fake = self.root / "tailscale"
        fake.write_text(f'#!/bin/sh\necho "$@" >> "{self.log}"\necho "PC is offline" >&2\nexit $(cat "{self.reply}")\n')
        fake.chmod(0o755)
        self.backups = Backups(self.project, self.root / "backups", str(fake))

    def put(self, name: str, data: bytes) -> None:
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def sent(self) -> int:
        return len(self.log.read_text().splitlines()) if self.log.exists() else 0

    def test_a_copy_holds_the_data_and_no_secrets(self) -> None:
        copy = self.backups.make(NOW)
        self.assertEqual(read_archive(copy), self.contents)
        self.assertEqual(stat.S_IMODE(copy.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.backups.folder.stat().st_mode), 0o700)
        with tarfile.open(copy) as tar:
            self.assertFalse([m for m in tar if m.isfile() and b"SECRET" in tar.extractfile(m).read()])

    def test_a_link_cannot_bring_a_secret_in(self) -> None:
        os.symlink(self.project / SECRETS[0], self.project / "assets/uploads/model.glb")
        self.assertNotIn("assets/uploads/model.glb", read_archive(self.backups.make(NOW)))

    def test_a_line_that_is_being_written_is_left_out(self) -> None:
        self.put("services/sim-bridge/data/coils.jsonl", b'{"coil": 1}\n{"coi')
        files = read_archive(self.backups.make(NOW))
        self.assertEqual(files["services/sim-bridge/data/coils.jsonl"], b'{"coil": 1}\n')
        self.assertEqual(self.backups.late(NOW), [])

    def test_a_damaged_original_is_kept_and_reported(self) -> None:
        self.put("services/sim-bridge/data/mill_state.json", b"{")
        self.assertIn("services/sim-bridge/data/mill_state.json", read_archive(self.backups.make(NOW)))
        self.assertIn("mill_state.json is damaged", self.backups.late(NOW)[0])

    def test_thirty_copies_are_kept(self) -> None:
        for day in range(33):
            newest = self.backups.make(NOW + timedelta(days=day))
        self.assertEqual(len(self.backups.copies()), 30)
        self.assertEqual(self.backups.copies()[-1], newest)
        self.assertEqual(self.backups.made_at(self.backups.copies()[0]), NOW + timedelta(days=3))

    def test_a_copy_is_due_once_a_day_and_made_up_for(self) -> None:
        due = self.backups.is_due
        self.assertTrue(due(NOW))
        self.backups.make(NOW)
        self.assertFalse(due(NOW + timedelta(hours=1)))
        self.assertFalse(due(NOW.replace(day=6, hour=11)))
        self.assertTrue(due(NOW.replace(day=6, hour=12)))
        self.assertTrue(due(NOW.replace(day=7, hour=8)))  # off since the day before yesterday

    def test_sending_is_repeated_until_it_works(self) -> None:
        self.backups.folder.mkdir()
        self.backups.remember(send_to="my-pc", send_since=NOW.isoformat())
        self.reply.write_text("1")
        self.backups.hourly(NOW)
        self.assertEqual(self.backups.state["send_problem"], "PC is offline")
        self.reply.write_text("0")
        self.backups.hourly(NOW + timedelta(hours=1))
        self.backups.hourly(NOW + timedelta(hours=2))
        self.assertEqual((self.sent(), len(self.backups.copies())), (2, 1))
        self.assertIn(f"{self.backups.copies()[0]} my-pc:", self.log.read_text())
        self.assertEqual(self.backups.late(NOW), [])
        self.assertIn("reached my-pc", " ".join(self.backups.late(NOW + timedelta(days=5))))

    def test_nothing_is_sent_without_a_pc(self) -> None:
        self.backups.make(NOW)
        self.assertIsNone(self.backups.send(NOW))
        self.assertEqual(self.sent(), 0)

    def test_restoring_brings_everything_back_and_saves_the_present(self) -> None:
        copy = self.backups.make(NOW)
        self.put("services/sim-bridge/data/coils.jsonl", b"")
        self.put("worlds/new.world.json", b"[1]")
        (self.project / "assets/uploads/pump 1.glb").unlink()
        _, saved = self.backups.restore(copy, NOW + timedelta(hours=1))
        for name, data in self.contents.items():
            self.assertEqual((self.project / name).read_bytes(), data)
        self.assertEqual((self.project / "worlds/new.world.json").read_bytes(), b"[1]")
        self.assertEqual((self.project / SECRETS[0]).read_bytes(), b"SECRET")
        self.assertEqual(read_archive(saved)["services/sim-bridge/data/coils.jsonl"], b"")
        self.assertEqual(self.backups.copies(), [copy])  # the saved one does not count as a daily copy
        access = self.project / "services/gateway/data/access.json"
        self.assertEqual(stat.S_IMODE(access.stat().st_mode), 0o600)

    def test_restoring_onto_an_empty_machine(self) -> None:
        copy = self.backups.make(NOW)
        empty = Backups(self.root / "new", self.root / "other")
        names, saved = empty.restore(copy, NOW)
        self.assertEqual((names, saved), (sorted(self.contents), None))

    def test_damaged_or_foreign_copies_change_nothing(self) -> None:
        copy = self.backups.make(NOW)
        broken = self.root / "broken.tar.gz"
        data = bytearray(copy.read_bytes())
        data[len(data) // 2] ^= 0xFF
        broken.write_bytes(data)
        short = self.root / "short.tar.gz"
        short.write_bytes(copy.read_bytes()[:200])
        strange = []
        for i, name in enumerate(("../evil.world.json", "worlds/../../x.world.json", "/etc/x", "scripts/start.sh",
                                  "worlds/sub/x.world.json", SECRETS[0])):
            path = self.root / f"strange{i}.tar.gz"
            manifest = {"sha256": {name: backup.hashlib.sha256(b"x").hexdigest()}}
            with tarfile.open(path, "w:gz") as tar:
                for member, content in ((backup.MANIFEST, json.dumps(manifest).encode()), (name, b"x")):
                    info = tarfile.TarInfo(member)
                    info.size = len(content)
                    tar.addfile(info, io.BytesIO(content))
            strange.append(path)
        self.put("worlds/a.world.json", b"[2]")
        for path in (broken, short, *strange, self.root / "missing.tar.gz"):
            with self.subTest(path=path.name), self.assertRaises(BackupError):
                self.backups.restore(path, NOW)
        self.assertEqual((self.project / "worlds/a.world.json").read_bytes(), b"[2]")
        self.assertEqual((self.project / SECRETS[0]).read_bytes(), b"SECRET")

    def test_a_failed_check_keeps_the_older_copies(self) -> None:
        for day in range(30):
            self.backups.make(NOW + timedelta(days=day))
        with unittest.mock.patch.object(backup, "read_archive", side_effect=BackupError("bad")):
            with self.assertRaises(BackupError):
                self.backups.make(NOW + timedelta(days=40))
        self.assertEqual(len(self.backups.copies()), 30)


if __name__ == "__main__":
    unittest.main()
