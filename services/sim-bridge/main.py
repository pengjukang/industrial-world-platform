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

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from adapter import ElectricalSteelHsmAdapter, Tcm5PlantAdapter

logger = logging.getLogger("uvicorn.error")

ADAPTERS = {
    "es_hsm_v31": ElectricalSteelHsmAdapter,
    "tcm5": Tcm5PlantAdapter,
}
active_adapter_name = "es_hsm_v31"
sim = ADAPTERS[active_adapter_name]()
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
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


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
    res = sim.inject_disturbance(delta_mm=req.delta_mm, equipment_id=req.equipment_id)
    return {"ok": True, **res}


@app.post("/api/reset")
def reset_sim() -> dict[str, Any]:
    return {"ok": True, "state": sim.reset()}


@app.post("/api/adapter/{name}")
def switch_adapter(name: str) -> dict[str, Any]:
    global sim, active_adapter_name
    if name not in ADAPTERS:
        return {"ok": False, "error": f"Unknown adapter '{name}'. Options: {list(ADAPTERS.keys())}"}
    active_adapter_name = name
    sim = ADAPTERS[name]()
    return {"ok": True, "adapter": active_adapter_name, "state": sim.last_frame}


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
    except ValidationError as exc:
        return {"type": "error", "message": "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()
        )}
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
