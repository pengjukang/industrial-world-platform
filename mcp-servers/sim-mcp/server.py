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


def _fetch(method: str, path: str, body: dict | None = None):
    """The parsed reply, or {"ok": False, ...} when the simulation refused or is not running."""
    try:
        with httpx.Client(timeout=5.0) as client:
            r = client.request(method, f"{SIM_URL}{path}", json=body)
            if r.is_error:
                return {"ok": False, "status": r.status_code, "error": r.text}
            return r.json()
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "hint": f"Ensure sim-bridge is running at {SIM_URL}",
        }


def _req(method: str, path: str, body: dict | None = None) -> str:
    return json.dumps(_fetch(method, path, body), indent=2)


def _sections(values: list[float | None], spacing_m: float, count: int) -> list[dict]:
    """Mean, min and max of up to `count` equal lengths of strip, from head to tail."""
    count = min(count, len(values))
    result = []
    for n in range(count):
        start, end = n * len(values) // count, (n + 1) * len(values) // count
        part = [v for v in values[start:end] if v is not None]
        stats = (
            {"mean": round(sum(part) / len(part), 4), "min": min(part), "max": max(part)}
            if part
            else {"mean": None, "min": None, "max": None}
        )
        result.append({"from_m": round(start * spacing_m, 1), "to_m": round(end * spacing_m, 1), **stats})
    return result


@mcp.tool()
def get_sim_state() -> str:
    """Get the latest live telemetry snapshot, KPIs, equipment metrics, and alarms.

    For the hot strip mill, live_source tells whether these are simulated values or signals
    from the real plant. Plant values that are missing are not measured; do not guess them.
    The plant can only be viewed, so controls, disturbances and resets are refused then."""
    return _req("GET", "/api/state")


@mcp.tool()
def list_coils(limit: int = 10) -> str:
    """List the latest finished coils of the hot strip mill the Studio shows, newest first.
    source tells whether a coil is from the simulation, the real plant, or a simulated_plc for
    trying out; say which when presenting results. Plant coils have null for what the plant does
    not report, and are only recorded while Plant is shown. Each has steel grade, size,
    targets, quality, and the mean, min, max and share within limits of the thickness, F7 exit
    temperature (fdt_c) and coiling temperature (ct_c). The history keeps the latest 200."""
    coils = _fetch("GET", "/api/coils")
    if isinstance(coils, dict):
        return json.dumps(coils, indent=2)
    shown = coils[: max(1, limit)]
    limits = shown[0]["limits"] if shown else None
    shown = [{k: v for k, v in c.items() if k not in ("limits", "spacing_m")} for c in shown]
    return json.dumps({"total": len(coils), "limits": limits, "coils": shown}, indent=1)


@mcp.tool()
def get_coil(key: str | None = None, sections: int = 20) -> str:
    """Get one finished coil's thickness, F7 exit temperature (fdt_c) and coiling temperature
    (ct_c) along its length. The strip is split from head to tail into equal sections (at most
    100), each with its mean, min and max. key comes from list_coils; leave it out for the
    latest coil."""
    if key is None:
        coils = _fetch("GET", "/api/coils")
        if isinstance(coils, dict):
            return json.dumps(coils, indent=2)
        if not coils:
            return json.dumps({"ok": False, "error": "No coil has been finished yet"}, indent=2)
        key = coils[0]["key"]
    coil = _fetch("GET", f"/api/coils/{quote(key, safe='')}")
    if "profile" in coil:
        count = min(max(1, sections), 100)
        coil["profile"] = {
            name: _sections(values, coil["spacing_m"], count)
            for name, values in coil["profile"].items()
        }
    return json.dumps(coil, separators=(",", ":"))


@mcp.tool()
def set_sim_controls(
    running: bool | None = None,
    speed_scale: float | None = None,
    target_exit_gauge_mm: float | None = None,
    agc_enabled: bool | None = None,
    furnace_setpoint_c: float | None = None,
    sim_speed: int | None = None,
    load_profile: str | None = None,
    rack_load_pct: float | None = None,
    battery_mw: float | None = None,
    breakers: dict[str, bool] | None = None,
) -> str:
    """Update live plant simulation setpoints and run/pause state.

    The hot strip mill runs its HMI's own models and accepts running, agc_enabled and
    sim_speed (1, 2, 5, 10, 20, 60, 100 or 200 simulated seconds per second). Its product
    and furnace setpoints are changed in the HMI.

    The AI data center accepts running, load_profile ("training" swings the racks' power,
    "steady" holds it), rack_load_pct (0-100), battery_mw (-2.5 charging to 2.5 discharging) and
    breakers, e.g. {"dc_feeder_1": false} to open one: hv_incoming, hv_sst, dc_feeder_1 to
    dc_feeder_4, dc_battery. The remaining fields are for the TCM-5 plant."""
    patch = {
        k: v
        for k, v in {
            "running": running,
            "speed_scale": speed_scale,
            "target_exit_gauge_mm": target_exit_gauge_mm,
            "agc_enabled": agc_enabled,
            "furnace_setpoint_c": furnace_setpoint_c,
            "sim_speed": sim_speed,
            "load_profile": load_profile,
            "rack_load_pct": rack_load_pct,
            "battery_mw": battery_mw,
            "breakers": breakers,
        }.items()
        if v is not None
    }
    return _req("POST", "/api/controls", patch)


@mcp.tool()
def inject_disturbance(delta_mm: float = 0.28, equipment_id: str | None = None) -> str:
    """Inject an entry strip gauge disturbance (mm). With equipment_id, also raise a fault
    alarm on that equipment, which stays on until clear_faults or reset_simulation.

    In the AI data center only equipment_id counts: a breaker (see set_sim_controls) trips and
    stays open until the fault is cleared and it is closed again; grid_line loses the 35 kV supply."""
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
    """Run the simulation that matches a world, e.g. tcm5_plant, es_hsm_v31 or ai_datacenter."""
    return _req("POST", f"/api/world/{quote(world_id, safe='')}")


@mcp.tool()
def reset_simulation() -> str:
    """Reset the live industrial simulation to nominal defaults and clear faults."""
    return _req("POST", "/api/reset")


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
