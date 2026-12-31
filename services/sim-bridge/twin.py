"""
Digital twin of the hot strip mill, driven by the user's own HMI and its process models.

The HMI page (services/hsm-twin) runs either in a browser or in a background Node process.
Each copy connects to /ws/source. Exactly one copy leads: it advances the process and
publishes snapshots, which become the telemetry for the 3D factory. When the lead changes,
the full process state is handed over, so opening or closing the HMI never restarts the mill.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
import time
from pathlib import Path
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from adapter import SimulationAdapter
from coils import CoilHistory
from mill_state import MillState

logger = logging.getLogger("uvicorn.error")

TWIN_DIR = Path(__file__).resolve().parents[1] / "hsm-twin"
HMI_FILE = TWIN_DIR / "hmi" / "hot_strip_mill_sim_v3_MVP11.html"
# Copies of the HMI may only exchange their state when they run the same models.
MODEL_VERSION = hashlib.sha256(
    HMI_FILE.read_bytes() + (TWIN_DIR / "publisher.js").read_bytes()
).hexdigest()[:16]
STALE_AFTER_SEC = 3.0
HANDOVER_TIMEOUT_SEC = 2.0
RESTART_DELAY_SEC = 3.0
FIRST_STATE_TIMEOUT_SEC = 15.0
FORCE_WARN_RATIO = 0.9

# Which equipment in each world shows which part of the line.
LAYOUTS: dict[str, dict[str, Any]] = {
    "es_hsm_v31": {
        "rougher": "hsm_rougher_rm",
        "descaler": "hsm_descaler",
        "bar_descaler": "hsm_scale_breaker",
        "coilbox": "hsm_coilbox",
        "stands": 7,
        "runout": ["hsm_rot_bank_1", "hsm_rot_bank_2", "hsm_rot_bank_3"],
        "coiler": "hsm_coiler_1",
    },
    "hsm_hot_strip_mill": {
        "rougher": "hsm_rougher_r1",
        "stands": 6,
        "runout": ["hsm_laminar_1", "hsm_laminar_2"],
        "coiler": "hsm_downcoiler_1",
    },
}


def hmi_page() -> str:
    """The HMI file as provided, plus the script that connects it to this bridge."""
    html = HMI_FILE.read_text(encoding="utf-8")
    script = f'<script src="/hmi/publisher.js" data-model="{MODEL_VERSION}"></script>\n'
    head, body_end, tail = html.rpartition("</body>")
    return f"{head}{script}{body_end}{tail}" if body_end else html + script


def _alarm_equipment(alarm_id: str, layout: dict[str, Any]) -> str:
    if alarm_id.startswith("furnace"):
        return "hsm_furnace_1"
    if alarm_id.startswith("ct_"):
        return layout["coiler"]
    if alarm_id.startswith("looper_") and alarm_id[7:].isdigit():
        return f"hsm_f{min(int(alarm_id[7:]) + 2, layout['stands'])}"
    return f"hsm_f{layout['stands']}"


def _kn(force_mn: float | None) -> int | None:
    return None if force_mn is None else round(force_mn * 1000)


def build_frame(snap: dict[str, Any], world_id: str) -> dict[str, Any]:
    """Turn one snapshot of the HMI or the real plant into telemetry for the equipment of a world."""
    layout = LAYOUTS[world_id]
    product, finishing, coiler = snap["product"], snap["finishing"], snap["coiler"]
    zones, rougher, runout = snap["furnace"]["zones"], snap["rougher"], snap["runout"]
    alarms = [
        {
            "equipmentId": _alarm_equipment(a["id"], layout),
            "severity": "alarm" if a["severity"] == "alarm" else "warning",
            "message": a["message"],
        }
        for a in snap["alarms"]
        if a["id"] != "force_high"  # reported below for each stand that is overloaded
    ]
    equipment: dict[str, dict[str, Any]] = {
        "hsm_furnace_1": {"temp_c": zones["soak"]["actual_c"]},
        layout["rougher"]: snap.get("rougher_idle", {"speed_ms": 0, "force_kn": 0}),
        layout["coiler"]: {
            "temp_c": coiler["temp_c"],
            "speed_ms": coiler["speed_ms"],
            "tension_mpa": coiler["tension_mpa"],
        },
    }
    for stage in ("descaler", "bar_descaler", "coilbox"):
        if stage in layout:
            equipment[layout[stage]] = {"temp_c": snap[stage]["temp_c"] if snap[stage] else None}
    if rougher:
        equipment[layout["rougher"]] = {
            "temp_c": rougher["temp_c"],
            "force_kn": _kn(rougher["force_mn"]),
            "speed_ms": None if rougher["speed_ms"] is None
            else rougher["speed_ms"] * (1 if rougher["forward"] else -1),
            "exit_gauge_mm": rougher["thickness_mm"],
        }

    for i, stand in enumerate(finishing["stands"][: layout["stands"]]):
        equipment_id = f"hsm_f{i + 1}"
        equipment[equipment_id] = {
            "force_kn": _kn(stand["force_mn"]),
            "exit_gauge_mm": stand["exit_mm"],
            "speed_ms": stand["speed_ms"],
            "temp_c": stand["exit_c"],
            "tension_mpa": finishing["loopers"][i - 1]["tension_mpa"] if i else None,
        }
        # The HMI caps force at the stand's limit, so reaching it means overload.
        # The limits belong to the simulated mill, so the real one has none here.
        ratio = stand["force_mn"] / stand["max_force_mn"] if stand["max_force_mn"] else 0
        if ratio >= FORCE_WARN_RATIO:
            alarms.append({
                "equipmentId": equipment_id,
                "severity": "alarm" if ratio >= 0.999 else "warning",
                "message": f"F{i + 1} roll force {stand['force_mn']:.1f} MN "
                           f"(limit {stand['max_force_mn']} MN)",
            })

    banks = runout["banks"]
    per_unit = -(-len(banks) // len(layout["runout"]))
    for i, equipment_id in enumerate(layout["runout"]):
        unit = banks[i * per_unit:(i + 1) * per_unit]
        temps = [b["temp_c"] for b in unit if b["temp_c"] is not None]
        equipment[equipment_id] = {
            "temp_c": round(sum(temps) / len(temps), 1) if temps else None,
            "speed_ms": 0 if runout["speed_ms"] is not None and not any(b["strip"] for b in unit)
            else runout["speed_ms"],
        }

    # Drop what is not being measured right now, instead of showing a stale or made-up value.
    equipment = {
        equipment_id: {k: v for k, v in live.items() if v is not None}
        for equipment_id, live in equipment.items()
    }
    tags = {
        f"{equipment_id.replace('_', '.', 1)}.{name}": live[key]
        for equipment_id, live in equipment.items()
        for key, name in (("force_kn", "force"), ("temp_c", "temp"), ("speed_ms", "speed"))
        if key in live
    }
    for name, value in (("fdt", finishing["fdt_c"]), ("ct", runout["ct_c"])):
        if value is not None:
            tags[f"hsm.{name}"] = value

    last_stand = finishing["stands"][-1]
    exit_mm, target_mm = last_stand["exit_mm"], product["thickness_mm"]
    powers = [s["power_mw"] for s in finishing["stands"]]
    return {
        "time_sec": snap["time"],
        "grade": product["grade"],
        "controls": {
            "running": snap["state"] == "running" and not snap["paused"],
            "sim_speed": snap["speed"],
            "agc_enabled": snap["agc"],
        },
        "summary": {
            "entry_gauge_mm": finishing["stands"][0]["entry_mm"],
            "exit_gauge_mm": exit_mm,
            "exit_gauge_error_um": None if exit_mm is None or target_mm is None
            else round((exit_mm - target_mm) * 1000, 1),
            "line_speed_ms": last_stand["speed_ms"] or runout["speed_ms"] or coiler["speed_ms"],
            "total_power_mw": None if None in powers else round(sum(powers), 2),
            "furnace_temp_c": zones["soak"]["actual_c"],
        },
        "tags": tags,
        "equipment": equipment,
        "alarms": alarms,
        "process": {
            k: snap[k]
            for k in ("state", "product", "production", "furnace", "descaler", "rougher",
                      "bar_descaler", "coilbox", "finishing", "runout", "coiler")
        },
    }


class HsmTwin(SimulationAdapter):
    """Telemetry for the hot strip mill worlds, taken from whichever HMI copy leads."""

    name = "es_hsm_v31"
    world_ids = tuple(LAYOUTS)

    def __init__(self, history: CoilHistory | None = None, saved: MillState | None = None) -> None:
        self.history = history or CoilHistory()
        self.saved = saved or MillState()
        self.world_id = self.world_ids[0]
        self.port = 4200
        self.faults: set[str] = set()
        self.snapshot: dict[str, Any] | None = None
        self.snapshot_at = 0.0
        self._coil_added = False
        self._restoring = False  # a background copy got the saved state and has not used it yet
        self.sources: dict[WebSocket, str] = {}
        self.leader: WebSocket | None = None
        self.background: asyncio.Task[None] | None = None
        self.problem: str | None = None
        self._changed = asyncio.Event()
        self._state_received = asyncio.Event()
        self._handover = asyncio.Lock()
        self.last_frame = self.step(0)

    # ------------------------------------------------------------ SimulationAdapter

    async def wait(self) -> None:
        """Until the next snapshot, or long enough to notice that none arrive."""
        try:
            await asyncio.wait_for(self._changed.wait(), 0.5)
        except TimeoutError:
            pass
        self._changed.clear()

    def step(self, dt: float) -> dict[str, Any]:
        base = {
            "adapter": self.name,
            "world_ids": list(self.world_ids),
            "live_source": "simulation",
            "source": self.sources.get(self.leader) if self.leader else None,
            "latest_coil": self.history.latest,
        }
        if self.snapshot is None or time.monotonic() - self.snapshot_at > STALE_AFTER_SEC:
            waiting = self.problem or "Starting the mill simulation…"
            self.last_frame = {**base, "waiting": waiting}
            return self.last_frame

        frame = build_frame(self.snapshot, self.world_id)
        faults = sorted(self.faults & frame["equipment"].keys())
        frame["alarms"] += [
            {"equipmentId": f, "severity": "alarm", "message": f"Injected fault on {f}"} for f in faults
        ]
        severities = {}
        for alarm in frame["alarms"]:
            if severities.get(alarm["equipmentId"]) != "alarm":
                severities[alarm["equipmentId"]] = alarm["severity"]
        for equipment_id, live in frame["equipment"].items():
            live["status"] = severities.get(equipment_id, "nominal")
        self.last_frame = {**base, "faults": faults, **frame}
        return self.last_frame

    def update_controls(self, patch: dict[str, Any]) -> dict[str, Any]:
        unsupported = patch.keys() - {"running", "sim_speed", "agc_enabled"}
        if unsupported:
            raise ValueError(
                f"{', '.join(sorted(unsupported))}: change this in the mill HMI (Setup or Furnace tab)"
            )
        self._command({"type": "controls", "patch": patch})
        return {**self.last_frame.get("controls", {}), **patch}

    def inject_disturbance(self, delta_mm: float = 0.28, equipment_id: str | None = None) -> dict[str, Any]:
        known = self.last_frame.get("equipment", {})
        if equipment_id and equipment_id not in known:
            raise ValueError(f"Unknown equipment '{equipment_id}'. Simulated equipment: {', '.join(known)}")
        if equipment_id:
            self.faults.add(equipment_id)
        if delta_mm:
            self._command({"type": "disturbance", "delta_mm": delta_mm})
        return {"disturbance_pulse": delta_mm, "faults": sorted(self.faults)}

    def clear_faults(self) -> None:
        self.faults.clear()

    def reset(self) -> dict[str, Any]:
        self.clear_faults()
        if self.leader and self.sources.get(self.leader) == "hmi":
            raise ValueError("The mill is controlled from the HMI. Use its Reset button")
        self.saved.discard()
        self.snapshot = None
        if self.background:
            self.background.cancel()
            self.background = self.leader = None
            self.start()
        return self.step(0)

    def start(self) -> None:
        """Keep a background copy of the HMI running."""
        if self.background is None or self.background.done():
            self.background = asyncio.get_running_loop().create_task(self._keep_background_running())

    # ------------------------------------------------------------ HMI copies

    def _command(self, message: dict[str, Any]) -> None:
        if self.leader is None:
            raise ValueError("The mill simulation is not running yet")
        asyncio.get_running_loop().create_task(self._send(self.leader, message))

    async def _send(self, ws: WebSocket, message: dict[str, Any]) -> None:
        try:
            await ws.send_text(json.dumps(message))
        except Exception:  # A closed connection is handled by its own receive loop.
            logger.debug("Could not reach a mill HMI copy", exc_info=True)

    async def _give_lead(self, ws: WebSocket, own_state: dict[str, Any] | None = None) -> None:
        if self.sources.get(ws) == "hmi" and not own_state and self.background:
            # Right after a start there is no process yet. An HMI window would show an idle mill,
            # so let the background copy begin the campaign first.
            deadline = time.monotonic() + FIRST_STATE_TIMEOUT_SEC
            while self.saved.state is None and ws in self.sources and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
        async with self._handover:
            if ws not in self.sources or ws is self.leader:
                return
            previous = self.leader
            if previous:
                self._state_received.clear()
                await self._send(previous, {"type": "release"})
                try:
                    await asyncio.wait_for(self._state_received.wait(), HANDOVER_TIMEOUT_SEC)
                except TimeoutError:
                    logger.warning("The previous mill HMI did not hand over; using its last saved state")
            self.leader = ws
            if own_state:
                self.saved.update(own_state)
            state = None if own_state else self.saved.state
            self._restoring = state is not None and self.sources[ws] == "background"
            await self._send(ws, {"type": "lead", "state": state})

    async def serve_source(self, ws: WebSocket) -> None:
        """Handle one HMI copy until it disconnects."""
        await ws.accept()
        try:
            hello = json.loads(await ws.receive_text())
            kind = hello["source"]
            if hello.get("type") != "hello" or kind not in ("hmi", "background"):
                raise ValueError("Unexpected first message")
            if hello.get("model") != MODEL_VERSION:
                # This page was opened before the HMI changed; its state would bring back the old models.
                await self._send(ws, {"type": "reload"})
                await ws.close(code=1000)
                return
            self.sources[ws] = kind
            if kind == "hmi" or self.leader is None:
                # Not awaited here, because a handover needs this loop to keep receiving.
                handover = asyncio.create_task(self._give_lead(ws, hello.get("state")))
            while True:
                message = json.loads(await ws.receive_text())
                if message["type"] == "take_lead":
                    handover = asyncio.create_task(self._give_lead(ws))  # noqa: F841 (keeps it alive)
                elif ws is not self.leader:
                    continue
                elif message["type"] == "state":
                    # At once after a coil, so that a restart cannot roll and record it again.
                    self.saved.update(message["state"], now=self._coil_added)
                    self._coil_added = False
                    self._state_received.set()
                elif message["type"] == "coil":
                    self.history.add(message["data"])
                    self._coil_added = True
                elif message["type"] == "snapshot":
                    build_frame(message["data"], self.world_id)  # reject anything unusable
                    self.snapshot, self.snapshot_at = message["data"], time.monotonic()
                    self._restoring = False
                    self._changed.set()
        except WebSocketDisconnect:
            pass
        except (ValueError, KeyError, TypeError) as exc:
            logger.error("Closing a mill HMI copy that sent a bad message: %r", exc)
            if ws is self.leader:
                self._discard_unusable_state()
            await ws.close(code=1008)
        finally:
            self.sources.pop(ws, None)
            if self.leader is ws:
                self.leader = None
                # Prefer the background copy; other HMI windows stay released until used.
                for other, kind in list(self.sources.items()):
                    if kind == "background":
                        await self._give_lead(other)
                        break

    def _discard_unusable_state(self) -> None:
        """Start over if the background copy failed before it could continue the saved process."""
        if self._restoring:
            logger.error("The mill could not continue from its saved state; starting a new campaign")
            self._restoring = False
            self.saved.discard()

    async def _keep_background_running(self) -> None:
        node = shutil.which("node")
        if node is None:
            self.problem = "Node.js was not found, so the mill runs only while its HMI is open"
            logger.error(self.problem)
            return
        while True:
            process = await asyncio.create_subprocess_exec(
                node, str(TWIN_DIR / "background.mjs"), f"http://127.0.0.1:{self.port}/hmi", MODEL_VERSION
            )
            try:
                code = await process.wait()
            finally:
                if process.returncode is None:
                    process.terminate()
                    await process.wait()
            self.problem = "The background mill simulation stopped; restarting it"
            logger.error("Background mill simulation exited with code %s; restarting", code)
            # It also ends, with code 0 or by a signal, when the bridge itself is being stopped.
            if code > 0:
                self._discard_unusable_state()
            await asyncio.sleep(RESTART_DELAY_SEC)
