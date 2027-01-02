#!/usr/bin/env python3
"""
Backup of the data that is not on GitHub: coil history, mill state, work orders, action log, plant settings, access list,
uploaded models and plant layouts. Needs only Python.

    scripts/backup.py status            when the last copy was made and sent
    scripts/backup.py now               make a copy and send it
    scripts/backup.py restore [FILE]    put a copy back (the newest one, unless a file is given)
    scripts/backup.py unpack DIR [FILE] put a copy into an empty folder, to look at it
    scripts/backup.py schedule [PC]     do it every day, and send each copy to a PC in Tailscale
    scripts/backup.py unschedule        stop doing it every day

Copies are kept in ~/forgeworld-backups. Passwords and keys are never included.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

PROJECT = Path(__file__).resolve().parents[1]
FOLDER = Path(os.environ.get("FORGEWORLD_BACKUPS", Path.home() / "forgeworld-backups"))
KEEP = 30
KEEP_BEFORE_RESTORE = 5
HOUR = 12  # a new copy is due every day from noon on, when a PC is most likely on
LATE_DAYS = 3
MANIFEST = "manifest.json"

# Only what is listed here is ever copied or restored. A new secret file is therefore left out.
FILES = {
    "services/sim-bridge/data/coils.jsonl",
    "services/sim-bridge/data/plant_coils.jsonl",
    "services/sim-bridge/data/simulated_plc_coils.jsonl",
    "services/sim-bridge/data/mill_state.json",
    "services/sim-bridge/data/live_source",
    "services/sim-bridge/data/work_orders.json",
    "services/sim-bridge/data/action_log.jsonl",
    "services/sim-bridge/data/plant.json",
    "services/sim-bridge/data/plant_server.der",  # the plant's public certificate
    "services/gateway/data/access.json",
}
FOLDERS = {"worlds": r".+\.world\.json", "assets/uploads": r"[^.].*", "services/sim-bridge/data/load_profiles": r"[^.].*\.txt"}
PRIVATE = {"services/sim-bridge/data/plant.json", "services/gateway/data/access.json"}


class BackupError(Exception):
    """The message is meant for the user."""


def is_ours(name: str) -> bool:
    path = PurePosixPath(name)
    if name in FILES:
        return True
    return str(path) == name and any(
        path.parent == PurePosixPath(folder) and re.fullmatch(pattern, path.name) for folder, pattern in FOLDERS.items()
    )


def read_whole(path: Path) -> tuple[bytes, str | None]:
    """The file, and what is wrong with it. The mill keeps writing, so a half-written file is read again."""
    problem = None
    for attempt in range(5):
        if attempt:
            time.sleep(0.2)
        data = path.read_bytes()
        try:
            if path.suffix == ".json":
                json.loads(data)
            elif path.suffix == ".jsonl":
                # A line that is just being added has no line end yet.
                data = data[: data.rfind(b"\n") + 1]
                for line in data.splitlines():
                    json.loads(line)
            return data, None
        except ValueError as exc:
            problem = f"{path.name} is damaged: {exc}"
    return data, problem


def collect(project: Path) -> tuple[dict[str, bytes], list[str]]:
    names = [n for n in sorted(FILES) if (project / n).is_file()]
    for folder in FOLDERS:
        names += [n for p in sorted((project / folder).glob("*")) if p.is_file() and is_ours(n := f"{folder}/{p.name}")]
    files, problems = {}, []
    for name in names:
        if (project / name).is_symlink():
            continue  # it could lead to a file that must stay out
        files[name], problem = read_whole(project / name)
        if problem:
            problems.append(problem)
    return files, problems


def read_archive(path: Path) -> dict[str, bytes]:
    """Everything in a copy, checked against its list of contents."""
    try:
        with tarfile.open(path, "r:gz") as tar:
            files = {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}
        expected = json.loads(files.pop(MANIFEST))["sha256"]
    except (OSError, EOFError, tarfile.TarError, KeyError, ValueError) as exc:
        raise BackupError(f"{path.name} is not a usable ForgeWorld copy: {exc}") from exc
    if {n: hashlib.sha256(d).hexdigest() for n, d in files.items()} != expected:
        raise BackupError(f"{path.name} is damaged")
    if strange := [n for n in files if not is_ours(n)]:
        raise BackupError(f"{path.name} has files that do not belong in a copy: {', '.join(strange)}")
    return files


def write_file(path: Path, data: bytes, private: bool) -> None:
    """Replace a file in one step, so that a crash leaves the old or the new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".backup-")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary, 0o600 if private else 0o644)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


class Backups:
    def __init__(self, project: Path = PROJECT, folder: Path = FOLDER, tailscale: str = "tailscale") -> None:
        self.project, self.folder, self.tailscale = project, folder, tailscale

    # -------------------------------------------------------------- what is known

    @property
    def state(self) -> dict:
        try:
            return json.loads((self.folder / "state.json").read_text())
        except (OSError, ValueError):
            return {}

    def remember(self, **changes) -> None:
        write_file(self.folder / "state.json", json.dumps({**self.state, **changes}, indent=1).encode(), True)

    def copies(self, kind: str = "daily") -> list[Path]:
        """Oldest first."""
        return sorted(p for p in self.folder.glob(f"forgeworld-{kind}-*.tar.gz"))

    @staticmethod
    def made_at(copy: Path) -> datetime:
        return datetime.strptime(copy.name.split("-", 2)[2], "%Y-%m-%d-%H%M%S.tar.gz")

    def is_due(self, now: datetime) -> bool:
        due = now.replace(hour=HOUR, minute=0, second=0, microsecond=0)
        if now < due:
            due -= timedelta(days=1)
        copies = self.copies()
        return not copies or self.made_at(copies[-1]) < due

    # -------------------------------------------------------------- making and sending

    def make(self, now: datetime, kind: str = "daily") -> Path:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        files, problems = collect(self.project)
        if not files:
            raise BackupError(f"There is nothing to save in {self.project}")
        manifest = {"made_at": now.isoformat(timespec="seconds"), "problems": problems,
                    "sha256": {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}}
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as tar:
            for name, data in {MANIFEST: json.dumps(manifest, indent=1).encode(), **files}.items():
                info = tarfile.TarInfo(name)
                info.size, info.mtime, info.mode = len(data), int(now.timestamp()), 0o600
                tar.addfile(info, io.BytesIO(data))
        copy = self.folder / f"forgeworld-{kind}-{now:%Y-%m-%d-%H%M%S}.tar.gz"
        write_file(copy, packed.getvalue(), True)
        try:
            if read_archive(copy) != files:
                raise BackupError(f"{copy.name} does not match the originals")
        except BackupError:
            copy.unlink()
            raise
        # Older copies only go once the new one is known to be good.
        for old in self.copies(kind)[: -(KEEP if kind == "daily" else KEEP_BEFORE_RESTORE)]:
            old.unlink()
        if kind == "daily":
            self.remember(problems=problems)
        return copy

    def send(self, now: datetime) -> str | None:
        """Send the newest copy, unless that is done. Returns why it did not work."""
        target, copies = self.state.get("send_to"), self.copies()
        if not target or not copies or self.state.get("sent") == copies[-1].name:
            return None
        try:
            done = subprocess.run(
                [self.tailscale, "file", "cp", "--update-interval=0", str(copies[-1]), f"{target}:"],
                capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL,
            )
            problem = None if done.returncode == 0 else (done.stderr.strip() or "unknown reason").splitlines()[-1]
        except (OSError, subprocess.TimeoutExpired) as exc:
            problem = str(exc)
        if problem is None:
            self.remember(sent=copies[-1].name, sent_at=now.isoformat(timespec="seconds"), send_problem=None)
        else:
            self.remember(send_problem=problem)
        return problem

    def late(self, now: datetime) -> list[str]:
        """What has not worked for days, or needs a look."""
        limit, state, copies = now - timedelta(days=LATE_DAYS), self.state, self.copies()
        found = list(state.get("problems") or [])
        if not copies or self.made_at(copies[-1]) < limit:
            found.append(f"No copy was made for {LATE_DAYS} days")
        since = state.get("sent_at") or state.get("send_since")
        if state.get("send_to") and since and datetime.fromisoformat(since) < limit:
            found.append(f"No copy reached {state['send_to']} for {LATE_DAYS} days")
        return found

    def hourly(self, now: datetime) -> None:
        """What the schedule runs: cheap when nothing is due."""
        try:
            if self.is_due(now):
                print(f"Made {self.make(now).name}")
            if problem := self.send(now):
                print(f"Not sent yet: {problem}")
        finally:
            late = self.late(now)
            if late and self.state.get("warned_on") != str(now.date()):
                self.remember(warned_on=str(now.date()))
                try:
                    subprocess.run(["notify-send", "ForgeWorld backup", ". ".join(late)], timeout=10, check=False)
                except (OSError, subprocess.TimeoutExpired):
                    pass

    # -------------------------------------------------------------- putting back

    def restore(self, copy: Path, now: datetime) -> tuple[list[str], Path | None]:
        """Put a copy back. What is there now is saved first; files the copy does not have stay."""
        files = read_archive(copy)
        saved = self.make(now, "before_restore") if collect(self.project)[0] else None
        for name, data in files.items():
            write_file(self.project / name, data, name in PRIVATE)
        return sorted(files), saved


# ------------------------------------------------------------------ command line

UNITS = Path.home() / ".config/systemd/user"
SERVICE = """[Unit]
Description=ForgeWorld backup

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 "{script}" hourly
"""
TIMER = """[Unit]
Description=Check every hour whether a ForgeWorld backup is due

[Timer]
OnCalendar=hourly
RandomizedDelaySec=120
Persistent=true

[Install]
WantedBy=timers.target
"""


def systemctl(*args: str) -> None:
    subprocess.run(["systemctl", "--user", *args], check=True)


def compose(*args: str) -> str:
    try:
        return subprocess.run(["docker", "compose", *args], cwd=PROJECT, check=True, capture_output=True, text=True).stdout
    except FileNotFoundError:
        return ""  # a machine without Docker runs no services either
    except subprocess.CalledProcessError as exc:
        raise BackupError(f"docker compose {args[0]} failed: {exc.stderr.strip()}") from exc


def show_status(backups: Backups, now: datetime) -> None:
    copies, state = backups.copies(), backups.state
    if not copies:
        print("No copy yet")
    else:
        size = sum(p.stat().st_size for p in copies) / 1e6
        print(f"Last copy:  {backups.made_at(copies[-1]):%Y-%m-%d %H:%M}, {copies[-1].stat().st_size / 1e6:.1f} MB")
        print(f"Kept here:  {len(copies)} of at most {KEEP}, {size:.1f} MB in {backups.folder}")
    if target := state.get("send_to"):
        sent = datetime.fromisoformat(state["sent_at"]).strftime("%Y-%m-%d %H:%M") if state.get("sent_at") else "never"
        waiting = copies and state.get("sent") != copies[-1].name
        print(f"Last sent:  {sent} to {target}" + (f" (the newest is waiting: {state.get('send_problem')})" if waiting else ""))
    on = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "forgeworld-backup.timer"], check=False)
    print(f"Every day:  {'on' if on.returncode == 0 else 'off'}")
    for problem in backups.late(now) if copies else []:
        print(f"Problem:    {problem}")


def restore_with_services(backups: Backups, copy: Path) -> None:
    files = read_archive(copy)
    print(f"This puts back {len(files)} files from {copy.name}:")
    print("".join(f"  {name}\n" for name in sorted(files)), end="")
    if input("The mill stops for a moment. What is there now is saved first. Go on? [y/N] ").strip().lower() != "y":
        print("Nothing was changed")
        return
    running = compose("ps", "--services", "--status", "running").split()
    if running:
        compose("stop", *running)  # they would overwrite the restored files
    try:
        _, saved = backups.restore(copy, datetime.now())
    finally:
        if running:
            compose("start", *running)
    print("Done." + (f" The state from before is in {saved}" if saved else ""))
    if not running:
        print("Start ForgeWorld with: npm start")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "now", "hourly", "unschedule"):
        commands.add_parser(name)
    commands.add_parser("restore").add_argument("file", nargs="?", type=Path)
    unpack = commands.add_parser("unpack")
    unpack.add_argument("dir", type=Path)
    unpack.add_argument("file", nargs="?", type=Path)
    commands.add_parser("schedule").add_argument("pc", nargs="?")
    args = parser.parse_args()
    backups, now = Backups(), datetime.now()

    if args.command == "status":
        return show_status(backups, now)
    if args.command == "unschedule":
        systemctl("disable", "--now", "forgeworld-backup.timer")
        print("Off. The copies stay where they are")
        return None

    FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(FOLDER / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError("Another backup is running. Try again in a moment") from None
        if args.command == "hourly":
            backups.hourly(now)
        elif args.command == "now":
            print(f"Made {backups.make(now).name}")
            if problem := backups.send(now):
                raise BackupError(f"Not sent, will be tried again if the schedule is on: {problem}")
        elif args.command == "schedule":
            if args.pc and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", args.pc):
                raise BackupError("Give the PC's name as Tailscale shows it")
            backups.remember(send_to=args.pc, send_since=now.isoformat(timespec="seconds"), sent=None, sent_at=None)
            UNITS.mkdir(parents=True, exist_ok=True)
            (UNITS / "forgeworld-backup.service").write_text(SERVICE.format(script=Path(__file__).resolve()))
            (UNITS / "forgeworld-backup.timer").write_text(TIMER)
            systemctl("daemon-reload")
            systemctl("enable", "--now", "forgeworld-backup.timer")
            print("On, every day from noon" + (f", sent to {args.pc}" if args.pc else ", kept only on this machine"))
        else:
            copies = backups.copies()
            copy = args.file or (copies[-1] if copies else None)
            if copy is None:
                raise BackupError("There is no copy yet")
            if args.command == "restore":
                restore_with_services(backups, copy)
            else:
                if args.dir.exists() and any(args.dir.iterdir()):
                    raise BackupError(f"{args.dir} is not empty")
                for name, data in read_archive(copy).items():
                    write_file(args.dir / name, data, True)
                print(f"Unpacked {copy.name} into {args.dir}")
    return None


if __name__ == "__main__":
    try:
        main()
    except (BackupError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
