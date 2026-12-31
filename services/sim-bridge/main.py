"""
ForgeWorld Simulation Bridge (FastAPI + WebSocket Telemetry Bus).

Run with:
    uv --directory services/sim-bridge run uvicorn main:app --host 127.0.0.1 --port 4200
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from adapter import ElectricalSteelHsmAdapter, Tcm5PlantAdapter

ADAPTERS = {
    "es_hsm_v31": ElectricalSteelHsmAdapter,
    "tcm5": Tcm5PlantAdapter,
}
active_adapter_name = "es_hsm_v31"
sim = ADAPTERS[active_adapter_name]()
clients: set[WebSocket] = set()


async def _sim_loop() -> None:
    while True:
        frame = sim.step(0.1)
        if clients:
            payload = json.dumps({"type": "telemetry", "data": frame})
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
    running: bool | None = None
    speed_scale: float | None = None
    target_exit_gauge_mm: float | None = None
    agc_enabled: bool | None = None
    furnace_setpoint_c: float | None = None


class DisturbanceRequest(BaseModel):
    delta_mm: float = 0.28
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


@app.websocket("/ws/telemetry")
async def ws_telemetry(ws: WebSocket) -> None:
    await ws.accept()
    clients.add(ws)
    try:
        await ws.send_text(json.dumps({"type": "telemetry", "data": sim.last_frame}))
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
                if msg.get("type") == "controls" and isinstance(msg.get("patch"), dict):
                    sim.update_controls(msg["patch"])
                elif msg.get("type") == "disturbance":
                    sim.inject_disturbance(
                        delta_mm=float(msg.get("delta_mm", 0.28)),
                        equipment_id=msg.get("equipment_id"),
                    )
            except Exception:
                pass
    except WebSocketDisconnect:
        clients.discard(ws)
