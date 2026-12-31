"""
A simulated PLC, to try the plant connection without a plant.

It runs its own copy of the mill simulation, apart from the one in the Studio, and offers its
values as an OPC UA server under the addresses in plant.example.json:

    uv --directory services/sim-bridge run python plc_sim.py

Then copy plant.example.json to data/plant.json and choose Plant in the Studio.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import uvicorn
from asyncua import Server, ua
from fastapi import FastAPI, WebSocket
from fastapi.responses import FileResponse, HTMLResponse

from plant_client import TAGS, ZONES
from twin import TWIN_DIR, HsmTwin, hmi_page

EXAMPLE = Path(__file__).with_name("plant.example.json")
NAMESPACE = "urn:forgeworld:simulated-plc"


def plc_values(snap: dict[str, Any]) -> dict[str, Any]:
    """What the sensors of this simulated mill would read. Idle sensors read 0, as real ones do."""
    zones, rougher, box = snap["furnace"]["zones"], snap["rougher"], snap["coilbox"]
    fm, runout, coiler, order = snap["finishing"], snap["runout"], snap["coiler"], snap["product"]
    values: dict[str, Any] = {
        "descaler.spray": snap["descaler"] is not None,
        "scale_breaker.spray": snap["bar_descaler"] is not None,
        "rougher.force": rougher["force_mn"] if rougher else 0,
        "rougher.speed": rougher["speed_ms"] * (1 if rougher["forward"] else -1) if rougher else 0,
        "rougher.thickness": rougher["thickness_mm"] if rougher else 0,
        "rougher.temp": rougher["temp_c"] if rougher else 0,
        "rougher.pass": rougher["pass"] if rougher else 0,
        "rougher.metal_in": bool(rougher and rougher["force_mn"]),
        "coilbox.occupied": box is not None,
        "coilbox.temp": box["temp_c"] if box else 0,
        "finishing.entry_temp": fm["entry_c"],
        "finishing.thickness": fm["stands"][6]["exit_mm"],
        "finishing.temp": fm["fdt_c"],
        "runout.temp": runout["ct_c"],
        "coiler.speed": coiler["speed_ms"],
        "coiler.tension": coiler["tension_mpa"],
        "coiler.diameter": coiler["diameter_mm"],
        "coiler.coiling": coiler["slab"] is not None,
        "order.coil": str(fm["slab"] or runout["slab"] or ""),
        "order.grade": order["grade"],
        "order.slab_thickness": order["slab_mm"],
        "order.thickness": order["thickness_mm"],
        "order.width": order["width_mm"],
        "order.fdt_target": order["fdt_target_c"],
        "order.ct_target": order["ct_target_c"],
        "line.running": snap["state"] == "running" and not snap["paused"],
    }
    for zone in ZONES:
        values[f"furnace.{zone}.temp"] = zones[zone]["actual_c"]
        values[f"furnace.{zone}.setpoint"] = zones[zone]["setpoint_c"]
    for i, stand in enumerate(fm["stands"], 1):
        values |= {f"f{i}.force": stand["force_mn"], f"f{i}.speed": stand["speed_ms"],
                   f"f{i}.power": stand["power_mw"], f"f{i}.metal_in": stand["active"]}
    for i, looper in enumerate(fm["loopers"], 1):
        values |= {f"looper{i}.angle": looper["angle_deg"], f"looper{i}.tension": looper["tension_mpa"]}
    for i, bank in enumerate(runout["banks"], 1):
        values[f"runout.bank{i}.flow"] = bank["flow_pct"]
    return {
        tag: str(value) if unit == "text" else bool(value) if unit == "bool" else float(value or 0)
        for tag, unit in TAGS.items()
        for value in (values[tag],)
    }


def with_threading_speed(snap: dict[str, Any], before: dict[str, Any] | None) -> dict[str, Any]:
    """Slow the stands down to the strip while its head is threaded through the mill.

    The simulation then moves the head slowly but already reports the stands' rolling speeds.
    In a real mill the strip moves as fast as the rolls turn.
    """
    fm, old = snap["finishing"], before["finishing"] if before else None
    rolling = [s for s in fm["stands"] if s["active"]]
    if fm["phase"] != "threading" or not rolling or not old or old["head_m"] is None:
        return snap
    elapsed = snap["time"] - before["time"]
    if elapsed <= 0 or not rolling[-1]["speed_ms"]:
        return snap
    slower = max(0.0, fm["head_m"] - old["head_m"]) / elapsed / rolling[-1]["speed_ms"]
    stands = [{**s, "speed_ms": round(s["speed_ms"] * slower, 3)} for s in fm["stands"]]
    return {**snap, "finishing": {**fm, "stands": stands}}


class Plc:
    """An OPC UA server with one variable for each address in plant.example.json."""

    def __init__(self, endpoint: str) -> None:
        self.endpoint = endpoint
        self.server = Server()
        self.nodes: dict[str, Any] = {}

    async def __aenter__(self) -> Plc:
        await self.server.init()
        self.server.set_endpoint(self.endpoint)
        self.server.set_server_name("ForgeWorld simulated PLC")
        await self.setup()
        assert await self.server.register_namespace(NAMESPACE) == 2, "plant.example.json uses ns=2"
        folder = await self.server.nodes.objects.add_folder(2, "HSM")
        for tag, entry in json.loads(EXAMPLE.read_text(encoding="utf-8"))["tags"].items():
            empty: Any = {"text": "", "bool": False}.get(TAGS[tag], 0.0)
            node = await folder.add_variable_with_id(
                ua.NodeId.from_string(entry["node"]), ua.QualifiedName(tag, 2), ua.Variant.from_python(empty)
            )
            self.nodes[tag] = node
        await self.server.start()
        return self

    async def setup(self) -> None:
        self.server.set_security_policy([ua.SecurityPolicyType.NoSecurity])

    async def __aexit__(self, *_: Any) -> None:
        await self.server.stop()

    async def publish(self, values: dict[str, Any]) -> None:
        for tag, value in values.items():
            await self.server.write_attribute_value(self.nodes[tag].nodeid, ua.DataValue(ua.Variant.from_python(value)))


def simulated_mill(port: int) -> tuple[HsmTwin, uvicorn.Server]:
    """A mill of its own. Its state and coils are not saved."""
    mill = HsmTwin()
    mill.port = port
    app = FastAPI()

    @app.get("/hmi")
    def hmi() -> HTMLResponse:
        return HTMLResponse(hmi_page())

    @app.get("/hmi/publisher.js")
    def publisher() -> FileResponse:
        return FileResponse(TWIN_DIR / "publisher.js", media_type="text/javascript")

    @app.websocket("/ws/source")
    async def source(ws: WebSocket) -> None:
        await mill.serve_source(ws)

    return mill, uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=4840, help="OPC UA port")
    parser.add_argument("--mill-port", type=int, default=4250, help="port the simulated mill uses internally")
    args = parser.parse_args()
    logging.getLogger("asyncua").setLevel(logging.ERROR)

    mill, web = simulated_mill(args.mill_port)
    serving = asyncio.create_task(web.serve())
    while not web.started:
        await asyncio.sleep(0.05)
    mill.start()
    endpoint = f"opc.tcp://127.0.0.1:{args.port}"
    try:
        async with Plc(endpoint) as plc:
            print(f"Simulated PLC on {endpoint}. Heating the first slab…", flush=True)
            before = None
            announced = False
            while not serving.done():
                await asyncio.sleep(0.1)
                snap = mill.snapshot
                if snap is None or snap is before:
                    continue
                await plc.publish(plc_values(with_threading_speed(snap, before)))
                before = snap
                # Real time while there is steel in the line, because the signals carry real speeds.
                rolling = any(snap[s] for s in ("descaler", "rougher", "bar_descaler", "coilbox")) or \
                    any(snap[s]["slab"] for s in ("finishing", "runout", "coiler"))
                wanted = 1 if rolling else 60
                if snap["speed"] != wanted:
                    mill.update_controls({"sim_speed": wanted})
                if rolling and not announced:
                    announced = True
                    print("The first slab is being rolled", flush=True)
    finally:
        if mill.background:
            mill.background.cancel()
            await asyncio.gather(mill.background, return_exceptions=True)
        web.should_exit = True
        await serving


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
