"""
ForgeWorld Simulation Bridge (FastAPI + WebSocket Telemetry Bus).

Run with:
    uv --directory services/sim-bridge run uvicorn main:app --host 127.0.0.1 --port 4200
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from adapter import ElectricalSteelHsmAdapter, SimulationAdapter, Tcm5PlantAdapter

logger = logging.getLogger("uvicorn.error")

# The hub also opens the TCM-5 world by default, so start on its simulation.
ADAPTERS = {cls.name: cls for cls in (Tcm5PlantAdapter, ElectricalSteelHsmAdapter)}
sim: SimulationAdapter = Tcm5PlantAdapter()
clients: set[WebSocket] = set()


async def _sim_loop() -> None:
    failing = False
    while True:
        try:
            frame = sim.step(0.1)
            payload = json.dumps({"type": "telemetry", "data": frame}, allow_nan=False)
            failing = False
        except Exception:
            # One bad step must not end telemetry. Log only the first of a run.
            if not failing:
                logger.exception("Simulation step failed; retrying")
            failing = True
            await asyncio.sleep(0.1)
            continue
        if clients:
            dead: list[WebSocket] = []
            for ws in list(clients):
                try:
                    await ws.send_text(payload)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                clients.discard(ws)
        await asyncio.sleep(0.1)


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(_sim_loop())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="ForgeWorld Simulation Bridge", version="0.1.0", lifespan=lifespan)
LOCAL_HOSTNAMES = {"127.0.0.1", "localhost", "::1"}


def _is_local_url(url: str) -> bool:
    try:
        return urlsplit(url).hostname in LOCAL_HOSTNAMES
    except ValueError:
        return False


def is_allowed_request(headers: dict[bytes, bytes]) -> bool:
    """Same rule as the hub: no foreign web pages (Origin) and no DNS rebinding (Host)."""
    host = headers.get(b"host", b"").decode("latin-1")
    origin = headers.get(b"origin")
    if not _is_local_url(f"http://{host}"):
        return False
    return origin is None or _is_local_url(origin.decode("latin-1"))


class LocalOnlyMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket") or is_allowed_request(dict(scope["headers"])):
            await self.app(scope, receive, send)
        elif scope["type"] == "websocket":
            await receive()
            await send({"type": "websocket.close", "code": 1008})
        else:
            await send({"type": "http.response.start", "status": 403, "headers": []})
            await send({"type": "http.response.body", "body": b"Only local clients may use the simulation"})


app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?",
    allow_methods=["*"],
    allow_headers=["*"],
)


app.add_middleware(LocalOnlyMiddleware)


class ControlsPatch(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    running: bool | None = None
    speed_scale: float | None = Field(default=None, ge=0, le=5)
    target_exit_gauge_mm: float | None = Field(default=None, gt=0, le=50)
    agc_enabled: bool | None = None
    furnace_setpoint_c: float | None = Field(default=None, ge=0, le=2000)


class DisturbanceRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    delta_mm: float = Field(default=0.28, ge=-10, le=10)
    equipment_id: str | None = None


@app.get("/api/state")
def get_state() -> dict[str, Any]:
    return sim.last_frame


@app.post("/api/controls")
def set_controls(patch: ControlsPatch) -> dict[str, Any]:
    updated = sim.update_controls(patch.model_dump(exclude_none=True))
    return {"ok": True, "controls": updated}


@app.post("/api/disturbance")
def trigger_disturbance(req: DisturbanceRequest) -> dict[str, Any]:
    try:
        res = sim.inject_disturbance(delta_mm=req.delta_mm, equipment_id=req.equipment_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, **res}


@app.post("/api/faults/clear")
def clear_faults() -> dict[str, Any]:
    sim.clear_faults()
    return {"ok": True}


@app.post("/api/reset")
def reset_sim() -> dict[str, Any]:
    return {"ok": True, "state": sim.reset()}


def _use_adapter(cls: type[SimulationAdapter]) -> None:
    """Switch simulation, keeping the state when it is already the active one."""
    global sim
    if type(sim) is not cls:
        sim = cls()


@app.post("/api/adapter/{name}")
def switch_adapter(name: str) -> dict[str, Any]:
    if name not in ADAPTERS:
        raise HTTPException(404, f"Unknown adapter '{name}'. Options: {', '.join(ADAPTERS)}")
    _use_adapter(ADAPTERS[name])
    return {"ok": True, "adapter": sim.name, "state": sim.last_frame}


@app.post("/api/world/{world_id}")
def select_world(world_id: str) -> dict[str, Any]:
    """Run the simulation that matches a world."""
    for cls in ADAPTERS.values():
        if world_id in cls.world_ids:
            _use_adapter(cls)
            return {"ok": True, "adapter": sim.name}
    known = ", ".join(w for cls in ADAPTERS.values() for w in cls.world_ids)
    raise HTTPException(404, f"No simulation for world '{world_id}'. Simulated worlds: {known}")


def handle_client_message(raw: str) -> dict[str, Any] | None:
    """Apply one WebSocket message, with the same checks as the HTTP routes.

    Returns an error to send back, or None when there is nothing to report.
    """
    try:
        msg = json.loads(raw)
        if not isinstance(msg, dict):
            raise ValueError("Message must be a JSON object")
        if msg.get("type") == "controls":
            set_controls(ControlsPatch.model_validate(msg.get("patch")))
        elif msg.get("type") == "disturbance":
            fields = {k: msg[k] for k in ("delta_mm", "equipment_id") if k in msg}
            trigger_disturbance(DisturbanceRequest.model_validate(fields))
        elif msg.get("type") == "clear_faults":
            clear_faults()
        elif msg.get("type") == "select_world":
            select_world(str(msg.get("world_id")))
    except ValidationError as exc:
        return {"type": "error", "message": "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()
        )}
    except HTTPException as exc:
        return {"type": "error", "message": exc.detail}
    except ValueError as exc:
        return {"type": "error", "message": str(exc)}
    return None


@app.websocket("/ws/telemetry")
async def ws_telemetry(ws: WebSocket) -> None:
    await ws.accept()
    clients.add(ws)
    try:
        await ws.send_text(json.dumps({"type": "telemetry", "data": sim.last_frame}))
        while True:
            error = handle_client_message(await ws.receive_text())
            if error:
                await ws.send_text(json.dumps(error))
    except WebSocketDisconnect:
        pass
    finally:
        clients.discard(ws)
