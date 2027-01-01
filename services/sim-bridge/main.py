"""
ForgeWorld Simulation Bridge (FastAPI + WebSocket Telemetry Bus).

Run with:
    uv --directory services/sim-bridge run uvicorn main:app --host 127.0.0.1 --port 4200
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from adapter import SimulationAdapter, Tcm5PlantAdapter
from coils import CoilHistory
from datacenter import AiDatacenter
from mill_state import MillState
from plant import PlantAdapter, plant_coils
from plant_client import PlantConfigError
from twin import MODEL_VERSION, TWIN_DIR, HsmTwin, hmi_page

logger = logging.getLogger("uvicorn.error")

# The hub also opens the TCM-5 world by default, so start on its simulation.
# FORGEWORLD_START_WORLD changes the first world of both.
ADAPTERS = {cls.name: cls for cls in (Tcm5PlantAdapter, HsmTwin, AiDatacenter)}
sim: SimulationAdapter = Tcm5PlantAdapter()
# One for the whole run, because the HMI copies connect to it.
DATA_DIR = Path(__file__).parent / "data"
twin = HsmTwin(CoilHistory(DATA_DIR / "coils.jsonl"), MillState(DATA_DIR / "mill_state.json", MODEL_VERSION))
coils = {"simulation": twin.history, **plant_coils(DATA_DIR)}
clients: set[WebSocket] = set()

# The hot strip mill shows either its simulation or the real plant, never a mix.
PLANT_FILE = DATA_DIR / "plant.json"
SOURCE_FILE = DATA_DIR / "live_source"
plant: PlantAdapter | None = None  # set while the real plant is shown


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
        await sim.wait()


@asynccontextmanager
async def lifespan(_: FastAPI):
    if SOURCE_FILE.exists() and SOURCE_FILE.read_text().strip() == "plant":
        try:
            _show_plant()
        except PlantConfigError as exc:
            logger.error("Showing the simulation, not the plant: %s", exc)
    if world := os.environ.get("FORGEWORLD_START_WORLD"):
        try:
            await select_world(world)
        except HTTPException as exc:
            logger.warning("%s", exc.detail)
    task = asyncio.create_task(_sim_loop())
    try:
        yield
    finally:
        tasks = [t for t in (task, twin.background) if t]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if plant:
            await plant.stop()
        twin.saved.save()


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
            if scope.get("server"):
                twin.port = scope["server"][1]  # where the background HMI should connect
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
    sim_speed: Literal[1, 2, 5, 10, 20, 60, 100, 200] | None = None  # the choices in the mill HMI
    target_exit_gauge_mm: float | None = Field(default=None, gt=0, le=50)
    agc_enabled: bool | None = None
    furnace_setpoint_c: float | None = Field(default=None, ge=0, le=2000)
    # AI data center
    load_profile: Literal["training", "steady"] | None = None
    rack_load_pct: float | None = Field(default=None, ge=0, le=100)
    battery_mw: float | None = Field(default=None, ge=-2.5, le=2.5)  # discharging is positive
    breakers: dict[str, bool] | None = None  # True is closed


class DisturbanceRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    delta_mm: float = Field(default=0.28, ge=-10, le=10)
    equipment_id: str | None = None


@app.get("/api/state")
def get_state() -> dict[str, Any]:
    return sim.last_frame


@app.post("/api/controls")
async def set_controls(patch: ControlsPatch) -> dict[str, Any]:
    try:
        updated = sim.update_controls(patch.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True, "controls": updated}


@app.post("/api/disturbance")
async def trigger_disturbance(req: DisturbanceRequest) -> dict[str, Any]:
    try:
        res = sim.inject_disturbance(delta_mm=req.delta_mm, equipment_id=req.equipment_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, **res}


@app.post("/api/faults/clear")
async def clear_faults() -> dict[str, Any]:
    try:
        sim.clear_faults()
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@app.post("/api/reset")
async def reset_sim() -> dict[str, Any]:
    try:
        return {"ok": True, "state": sim.reset()}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


def _use_adapter(cls: type[SimulationAdapter]) -> None:
    """Switch simulation, keeping the state when it is already the active one."""
    global sim
    if cls is HsmTwin:
        twin.start()  # it keeps running while the plant is shown
        sim = plant or twin
    elif type(sim) is not cls:
        sim = cls()


@app.post("/api/adapter/{name}")
async def switch_adapter(name: str) -> dict[str, Any]:
    if name not in ADAPTERS:
        raise HTTPException(404, f"Unknown adapter '{name}'. Options: {', '.join(ADAPTERS)}")
    _use_adapter(ADAPTERS[name])
    return {"ok": True, "adapter": sim.name, "state": sim.last_frame}


@app.post("/api/world/{world_id}")
async def select_world(world_id: str) -> dict[str, Any]:
    """Run the simulation that matches a world."""
    for cls in ADAPTERS.values():
        if world_id in cls.world_ids:
            _use_adapter(cls)
            if cls is HsmTwin:
                sim.world_id = twin.world_id = world_id
            return {"ok": True, "adapter": sim.name}
    known = ", ".join(w for cls in ADAPTERS.values() for w in cls.world_ids)
    raise HTTPException(404, f"No simulation for world '{world_id}'. Simulated worlds: {known}")


def _show_plant() -> None:
    global plant
    plant = PlantAdapter.from_file(PLANT_FILE, coils)
    plant.world_id = twin.world_id
    plant.start()


@app.post("/api/source/{source}")
async def select_source(source: Literal["simulation", "plant"]) -> dict[str, Any]:
    """Show the simulation or the real plant in the hot strip mill worlds."""
    global plant, sim
    previous = plant
    if source == "plant":
        try:
            _show_plant()  # reads the settings again, also when the plant is already shown
        except PlantConfigError as exc:
            raise HTTPException(409, str(exc)) from exc
    else:
        plant = None
    if sim is previous or sim is twin:
        sim = plant or twin
    if previous:
        await previous.stop()
    SOURCE_FILE.parent.mkdir(parents=True, exist_ok=True)
    SOURCE_FILE.write_text(source)
    return {"ok": True, "source": source}


async def handle_client_message(raw: str) -> dict[str, Any] | None:
    """Apply one WebSocket message, with the same checks as the HTTP routes.

    Returns an error to send back, or None when there is nothing to report.
    """
    try:
        msg = json.loads(raw)
        if not isinstance(msg, dict):
            raise ValueError("Message must be a JSON object")
        if msg.get("type") == "controls":
            await set_controls(ControlsPatch.model_validate(msg.get("patch")))
        elif msg.get("type") == "disturbance":
            fields = {k: msg[k] for k in ("delta_mm", "equipment_id") if k in msg}
            await trigger_disturbance(DisturbanceRequest.model_validate(fields))
        elif msg.get("type") == "clear_faults":
            await clear_faults()
        elif msg.get("type") == "select_world":
            await select_world(str(msg.get("world_id")))
        elif msg.get("type") == "select_source":
            if msg.get("source") not in ("simulation", "plant"):
                raise ValueError("source must be simulation or plant")
            await select_source(msg["source"])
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
            error = await handle_client_message(await ws.receive_text())
            if error:
                await ws.send_text(json.dumps(error))
    except WebSocketDisconnect:
        pass
    finally:
        clients.discard(ws)


@app.get("/api/coils")
def list_coils(source: Literal["simulation", "plant", "simulated_plc"] | None = None) -> list[dict[str, Any]]:
    """The finished coils of the hot strip mill, newest first: of the simulation, the real plant or
    a simulated PLC. Without a source, those of the mill the Studio shows."""
    return coils[source or (plant.coil_source if plant else "simulation")].summaries()


@app.get("/api/coils/{key}")
def get_coil(key: str) -> dict[str, Any]:
    """One coil with its thickness and temperatures from head to tail."""
    coil = next((h.coils[key] for h in coils.values() if key in h.coils), None)
    if coil is None:
        raise HTTPException(404, f"No coil '{key}' in the history")
    return coil


@app.get("/hmi")
def get_hmi() -> HTMLResponse:
    """The hot strip mill HMI, connected to the 3D factory."""
    return HTMLResponse(hmi_page(), headers={
        # Only local pages, such as the Studio, may embed the controls.
        "Content-Security-Policy": "frame-ancestors http://127.0.0.1:* http://localhost:*",
        "Cache-Control": "no-cache",
    })


@app.get("/hmi/publisher.js")
def get_hmi_publisher() -> FileResponse:
    return FileResponse(TWIN_DIR / "publisher.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.websocket("/ws/source")
async def ws_source(ws: WebSocket) -> None:
    await twin.serve_source(ws)
