"""
ForgeWorld Simulation MCP Server.

Connects AI agents to services/sim-bridge (http://127.0.0.1:4200) to query
live telemetry, tune setpoints, inject disturbances/faults, and inspect alarms.

Run with:
    uv --directory mcp-servers/sim-mcp run server.py
"""

from __future__ import annotations

import json
import os
from urllib.parse import quote

import httpx

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:
    from mcp.server.fastmcp import FastMCP

SIM_URL = os.environ.get("FORGEWORLD_SIM_URL", "http://127.0.0.1:4200")
mcp = FastMCP("forgeworld-sim-mcp")


def _req(method: str, path: str, body: dict | None = None) -> str:
    try:
        with httpx.Client(timeout=5.0) as client:
            r = client.request(method, f"{SIM_URL}{path}", json=body)
            if r.is_error:
                return json.dumps({"ok": False, "status": r.status_code, "error": r.text}, indent=2)
            return json.dumps(r.json(), indent=2)
    except Exception as exc:
        return json.dumps(
            {
                "ok": False,
                "error": str(exc),
                "hint": f"Ensure sim-bridge is running at {SIM_URL}",
            },
            indent=2,
        )


@mcp.tool()
def get_sim_state() -> str:
    """Get the latest live telemetry snapshot, KPIs, equipment metrics, and alarms."""
    return _req("GET", "/api/state")


@mcp.tool()
def set_sim_controls(
    running: bool | None = None,
    speed_scale: float | None = None,
    target_exit_gauge_mm: float | None = None,
    agc_enabled: bool | None = None,
    furnace_setpoint_c: float | None = None,
    sim_speed: int | None = None,
) -> str:
    """Update live plant simulation setpoints and run/pause state.

    The hot strip mill runs its HMI's own models and accepts running, agc_enabled and
    sim_speed (1, 2, 5, 10, 20, 60, 100 or 200 simulated seconds per second). Its product
    and furnace setpoints are changed in the HMI. The other fields are for the TCM-5 plant."""
    patch = {
        k: v
        for k, v in {
            "running": running,
            "speed_scale": speed_scale,
            "target_exit_gauge_mm": target_exit_gauge_mm,
            "agc_enabled": agc_enabled,
            "furnace_setpoint_c": furnace_setpoint_c,
            "sim_speed": sim_speed,
        }.items()
        if v is not None
    }
    return _req("POST", "/api/controls", patch)


@mcp.tool()
def inject_disturbance(delta_mm: float = 0.28, equipment_id: str | None = None) -> str:
    """Inject an entry strip gauge disturbance (mm). With equipment_id, also raise a fault
    alarm on that equipment, which stays on until clear_faults or reset_simulation."""
    return _req(
        "POST",
        "/api/disturbance",
        {"delta_mm": delta_mm, "equipment_id": equipment_id},
    )


@mcp.tool()
def clear_faults() -> str:
    """Clear all injected equipment faults without resetting the simulation."""
    return _req("POST", "/api/faults/clear")


@mcp.tool()
def select_sim_world(world_id: str) -> str:
    """Run the simulation that matches a world, e.g. tcm5_plant or es_hsm_v31."""
    return _req("POST", f"/api/world/{quote(world_id, safe='')}")


@mcp.tool()
def reset_simulation() -> str:
    """Reset the live industrial simulation to nominal defaults and clear faults."""
    return _req("POST", "/api/reset")


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
