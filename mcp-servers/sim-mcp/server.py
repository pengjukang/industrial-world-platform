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
import re
import time
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlencode

import httpx
import library

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:
    from mcp.server.fastmcp import FastMCP

SIM_URL = os.environ.get("FORGEWORLD_SIM_URL", "http://127.0.0.1:4200")
mcp = FastMCP("forgeworld-sim-mcp")


def _fetch(method: str, path: str, body: dict | None = None):
    """The parsed reply, or {"ok": False, ...} when the simulation refused or is not running."""
    try:
        with httpx.Client(timeout=httpx.Timeout(90.0, connect=5.0)) as client:
            # The simulation holds commands of an agent to its fixed limits (services/sim-bridge/limits.py)
            r = client.request(method, f"{SIM_URL}{path}", json=body, headers={"x-forgeworld-actor": "agent"})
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


def _compact_datacenter(state: dict) -> dict:
    """64 racks, and 72 module voltages of a test case, as ranges: small models have little room."""
    racks: dict[str, list[dict]] = {}
    equipment = {}
    for key, values in state["equipment"].items():
        if match := re.fullmatch(r"rack_(\d+)_\d\d", key):
            racks.setdefault(f"row_{match[1]}", []).append(values)
        else:
            equipment[key] = {k: v for k, v in values.items() if k != "status" or v != "nominal"}
    ranges = {
        row: {"racks": len(found), **{k: [min(r[k] for r in found), max(r[k] for r in found)]
                                      for k in ("power_kw", "voltage_v", "temp_c") if k in found[0]}}
        for row, found in racks.items()
    }
    hidden = ("tags", "equipment", "world_ids", "summary", "adapter", "sst_tests", "system_tests")
    small = {k: v for k, v in state.items() if k not in hidden}
    if test := small.get("sst_test"):
        links = test.get("link") or []
        phases = {p: [min(links[i : i + 24]), max(links[i : i + 24])] for p, i in zip("ABC", (0, 24, 48)) if links}
        small["sst_test"] = {k: v for k, v in test.items() if k not in ("link", "bypass", "check", "note")}
        small["sst_test"]["link_v_range_by_phase"] = phases
    # A limit that is not in use would be taken for one that holds.
    unused = {"manual": ("grid_limit_mw", "reserve_pct"), "smooth": ("battery_mw", "grid_limit_mw"), "limit_grid": ("battery_mw",),
              "reserve": ("battery_mw", "grid_limit_mw")}.get(small["controls"].get("ems_mode"), ())
    small["controls"] = {k: v for k, v in small["controls"].items() if k not in unused}
    if small.get("alarms") and "sst_test" not in small and "system_test" not in small:
        small["about_alarms"] = ("These are symptoms. Cause and next step of an alarm at a battery converter, BMS or coolant unit come from "
                                 "inspect_components, which the monitoring specialist has; do not answer what is wrong without it")
    return {**small, "equipment": equipment, "racks_min_max": ranges}


@mcp.tool()
def get_sim_state() -> str:
    """Get the latest live telemetry snapshot, KPIs, equipment metrics, and alarms.

    For the hot strip mill, live_source tells whether these are simulated values or signals
    from the real plant. Plant values that are missing are not measured; do not guess them.
    The plant can only be viewed, so controls, disturbances and resets are refused then.

    For the AI data center, racks are given as [lowest, highest] of each row. When sst_test is
    there, a test case is being played and the values are its own, not the live ones.
    neural_fault_detector is what the neural network sees now; faults are those caused for practice."""
    state = _fetch("GET", "/api/state")
    if "datacenter" in state:
        shown = _compact_datacenter(state)
        if "sst_test" not in state and "system_test" not in state and "live" in (found := _fetch("GET", "/api/detector")):
            shown["neural_fault_detector"] = {"state": found["live"]["state"], "sees": [f"{f['id']}: {f['name']}" for f in found["live"]["found"]] or "no fault"}
        return json.dumps(shown, ensure_ascii=False)
    return json.dumps(state, indent=2)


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
) -> str:
    """For the steel mills only: change simulation setpoints and run or pause. Never for the AI data center, its jobs or its breakers.

    The hot strip mill runs its HMI's own models and accepts running, agc_enabled and
    sim_speed (1, 2, 5, 10, 20, 60, 100 or 200 simulated seconds per second). Its product
    and furnace setpoints are changed in the HMI.

    The remaining fields are for the TCM-5 plant."""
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
def set_microgrid_controls(
    ems_mode: str | None = None,
    grid_limit_mw: float | None = None,
    reserve_pct: float | None = None,
    battery_mw: float | None = None,
    load_profile: str | None = None,
    rack_load_pct: float | None = None,
    breakers: dict[str, bool] | None = None,
    running: bool | None = None,
    scheduler: str | None = None,
) -> str:
    """Operate the live AI data center. Give only what changes.

    ems_mode: what the battery does. "manual" gives battery_mw (-7.5 charging to 7.5 discharging, for the three batteries together);
    "smooth" evens out the grid power; "limit_grid" keeps it below grid_limit_mw (3-30, whole plant); "reserve"
    charges to reserve_pct (25-95) for an outage. battery_mw works in "manual" only.
    load_profile: "training" swings the racks' power, "steady" holds it, and a profile from a file, such as "DGX H100", is followed by all
    racks; load_profiles in get_sim_state lists the names. rack_load_pct: 0-100.
    breakers: e.g. {"dc_feeder_1": false} opens one: hv_incoming, hv_sst_1 to _3, dc_feeder_1 to
    dc_feeder_12 (the number is that of the row: row 7 is dc_feeder_7; four rows for each SST), dc_battery_1 to _3. running: false pauses the simulation.
    scheduler: plans compute jobs with the power. "off" all rows follow load_profile; "priority" staggers the training swings and pauses
    low-priority jobs first in a shortage; "budget" also holds the load so low that the buses survive the moment a grid loss begins; 67 to 80 % of the computing then remains.
    Fixed limits hold for agents, see get_agent_limits: a change outside them is refused, also when it was approved."""
    given = {"ems_mode": ems_mode, "grid_limit_mw": grid_limit_mw, "reserve_pct": reserve_pct, "battery_mw": battery_mw,
             "load_profile": load_profile, "rack_load_pct": rack_load_pct, "breakers": breakers, "running": running, "scheduler": scheduler}
    return _req("POST", "/api/controls", {k: v for k, v in given.items() if v is not None})


@mcp.tool()
def inject_disturbance(delta_mm: float = 0.28, equipment_id: str | None = None, kind: str | None = None) -> str:
    """Inject an entry strip gauge disturbance (mm). With equipment_id, also raise a fault
    alarm on that equipment, which stays on until clear_faults or reset_simulation.

    It acts on the live plant. To show or explain a fault use run_sst_tests instead.

    In the AI data center only equipment_id counts: a breaker (hv_incoming, hv_sst_1 to _3, dc_battery_1 to _3, or
    dc_feeder_1 to dc_feeder_12 for the rows) trips and stays open until the fault is cleared and it is closed again;
    grid_line loses the 35 kV supply. Three families have two kinds of fault each, the first when kind is left out:
    cdu_1_a to cdu_12_b: "pump" stops it, its 8 racks slow down at 60 C and switch off at 66 C; "strainer" clogs in 3 minutes.
    sst_1 to sst_3: "cooling", its junctions run hotter than usual and nothing trips.
    ess_dcdc_1 to _3: "module", one of four power modules stops; "cooling", its heat sinks no longer cool well.
    ess_1 to ess_6 (battery containers): "cell", one cell gets a high resistance; "cooling", the cooling nearly stops."""
    return _req(
        "POST",
        "/api/disturbance",
        {"delta_mm": delta_mm, "equipment_id": equipment_id, "kind": kind},
    )


@mcp.tool()
def get_jobs() -> str:
    """The compute jobs of the live data center: on which rows and SST each runs, its priority, its speed now in percent (slowed by the
    power budget, paused or off when the supply is short), hours done, what waits, and what ended. compute_pct is the computing done
    of all rows at full speed. Jobs run only while the scheduler is not "off"."""
    return json.dumps(_fetch("GET", "/api/jobs"), ensure_ascii=False)


@mcp.tool()
def submit_job(name: str, priority: str = "normal", kind: str = "training", rows: int = 1, hours: float | None = None) -> str:
    """Put a compute job in the queue of the live data center. priority: high, normal or low. kind: "training" has power swings, "steady"
    has none. rows: 1 to 4, all on one SST. hours at full speed; left out it runs until it is cancelled. It starts when rows are free."""
    return _req("POST", "/api/jobs", {"name": name, "priority": priority, "kind": kind, "rows": rows, "hours": hours})


@mcp.tool()
def cancel_job(job_id: int) -> str:
    """Cancel a waiting or running compute job, by its id from get_jobs. Its work is lost. Jobs of high priority are for a person to cancel."""
    return _req("POST", f"/api/jobs/{job_id}/cancel")


@mcp.tool()
def get_agent_limits() -> str:
    """The fixed limits for what you may change in the live data center. They hold whatever a person approves in the chat."""
    return _req("GET", "/api/agent-limits")


@mcp.tool()
def get_action_log(count: int = 15, by: str | None = None) -> str:
    """Permanent record of actions, newest first: what an agent proposed and why, who approved or declined it, how it ended, what
    the limits refused, and what people changed in the Studio. by: "agent" or "person"; both when left out. Nobody can edit it."""
    return json.dumps(_fetch("GET", f"/api/action-log?{urlencode({'count': max(1, min(40, count)), **({'by': by} if by else {})})}"), ensure_ascii=False)


@mcp.tool()
def clear_faults() -> str:
    """Clear all injected equipment faults without resetting the simulation."""
    return _req("POST", "/api/faults/clear")


SYSTEM_TESTS = ("PLANT_", "BATTERY_", "JOBS_")


def _nearest(wanted: str, cases: list[dict]) -> list[str]:
    """The cases that share most words with a made-up id."""
    def words(text: str) -> set[str]:
        return set(re.findall(r"[a-z]+|\d+", text.lower())) - {"test", "sst", "case", "the", "of", "at", "and", "to"}

    shared = [(len(words(wanted) & words(f"{c['id']} {c['title']}")), c) for c in cases]
    most = max(n for n, _ in shared)
    return [f"{c['id']} ({c['title']})" for n, c in shared if n and n >= most - 1][:6] if most else []


@mcp.tool()
def list_sst_tests(case: str | None = None) -> str:
    """List the 42 test cases of the SST dashboard (35 kV solid-state transformer) and 6 electrical cases of the
    battery's DC/DC converter (area dcdc, ids DCDC_...) with their latest
    results: normal operation, load changes, grid faults, protection, DC short circuits and so on.
    With case, the measured result of every check of that one. passed is null for a case that has
    not been run. They are computed by the dashboard's own model of a 50 Hz, 9.3 MW transformer,
    not by the 60 Hz model of the live data center; say so when presenting results.
    Not for a frequency sweep, stability margins or a grid of a given short-circuit ratio: that is run_stability_sweep,
    which the specialist stability has. Tests of the whole data center, and of battery cells, BMS and cooling: list_system_tests."""
    found = _fetch("GET", "/api/sst-tests")
    if "cases" not in found:
        return json.dumps(found, indent=2)
    if case:
        match = next((c for c in found["cases"] if c["id"] == case), None)
        if match:
            return json.dumps(match, indent=1)
        near = _nearest(case, found["cases"])
        return json.dumps({"ok": False, "error": f"Unknown SST test '{case}'. " + (f"Did you mean: {', '.join(near)}" if near else "Leave case out for the list")})
    keys = ("id", "title", "group", "area", "status", "passed", "finished_at")
    return json.dumps({"model": found["model"], "cases": [{k: c[k] for k in keys} for c in found["cases"]]}, indent=1)


@mcp.tool()
def run_sst_tests(cases: list[str] | None = None) -> str:
    """Not for a sweep or for stability margins. Compute SST test cases again (ids from list_sst_tests, or all 48 when left out) and play them in
    slow motion through the AI data center in the 3D view, which must be the selected world. The live
    values wait meanwhile, for everyone. This waits up to 45 seconds for the result; one case takes half a
    minute to a few minutes. When finished is false, call wait_for_sst_tests, never this again. Then
    analyze_sst_test."""
    found = _fetch("GET", "/api/sst-tests")
    if "cases" not in found:
        return json.dumps(found)
    known = {c["id"]: c for c in found["cases"]}
    if unknown := [c for c in cases or [] if c not in known]:
        near = _nearest(unknown[0], found["cases"])
        return json.dumps({"ok": False, "error": f"Unknown SST test '{unknown[0]}'. " + (f"Did you mean: {', '.join(near)}" if near else "See list_sst_tests")})
    if not cases or any(known[c]["status"] not in ("queued", "computing") for c in cases):
        started = _fetch("POST", "/api/sst-tests", {"action": "run", "cases": cases})
        if not started.get("ok"):
            return json.dumps(started)
    return wait_for_sst_tests()


@mcp.tool()
def wait_for_sst_tests(max_seconds: int = 45) -> str:
    """Wait until the started SST test cases are computed, at most 45 seconds per call, and get the
    progress. Call it again while finished is false; then use analyze_sst_test for the findings."""
    deadline = time.monotonic() + min(max(1, max_seconds), 45)
    while True:
        found = _fetch("GET", "/api/sst-tests")
        if "cases" not in found:
            return json.dumps(found, indent=2)
        open_cases = [c["id"] for c in found["cases"] if c["status"] in ("queued", "computing")]
        if not open_cases or time.monotonic() > deadline:
            failed = [c["id"] for c in found["cases"] if c["status"] == "failed" or c["passed"] is False]
            return json.dumps({"finished": not open_cases, "still_open": len(open_cases), "next": open_cases[:4],
                               "not_passed": failed})
        time.sleep(1)


@mcp.tool()
def list_system_tests(case: str | None = None) -> str:
    """List the system tests: cases of the whole data center (ids PLANT_...: grid loss, an SST lost, a battery or row lost, cooling
    faults, long outage, energy management) 4 of a battery with its converter, BMS and cells over minutes (ids BATTERY_...), and 5 of the job scheduler (ids JOBS_...), with
    their latest results. With case: its checks with measured values and limits, and its alarms in order with their times in seconds.
    They use the model of the live data center, on a copy. passed is null for a case that has not been run."""
    found = _fetch("GET", "/api/system-tests")
    if "cases" not in found:
        return json.dumps(found, indent=2)
    if case:
        match = next((c for c in found["cases"] if c["id"] == case), None)
        if not match and any(c["id"].startswith(case.rstrip(".*")) for c in found["cases"]):  # "PLANT_..." means all of these
            found["cases"] = [c for c in found["cases"] if c["id"].startswith(case.rstrip(".*"))]
            case = None
        elif not match:
            near = _nearest(case, found["cases"])
            return json.dumps({"ok": False, "error": f"Unknown system test '{case}'. " + (f"Did you mean: {', '.join(near)}" if near else "Leave case out for the list")})
    if case:
        match.pop("panels")
        if match["passed"] is not None:
            match["alarms"] = [f"{t} s, {where}: {text}" for t, where, _, text in _fetch("GET", f"/api/system-tests/{quote(case, safe='')}").get("alarms", [])][:30]
        return json.dumps(match, indent=1, ensure_ascii=False)
    return json.dumps([{k: c[k] for k in ("id", "title", "group", "status", "passed")} for c in found["cases"]], indent=1)


@mcp.tool()
def run_system_tests(cases: list[str] | None = None) -> str:
    """Compute system tests again (ids from list_system_tests, or all when left out) and give the results. The live data
    center goes on meanwhile. Waits up to 45 seconds; all take about two minutes. When finished is false, read list_system_tests later,
    never start them again."""
    started = _fetch("POST", "/api/system-tests", {"action": "run", "cases": cases or None})
    if not started.get("ok"):
        return json.dumps(started)
    deadline = time.monotonic() + 45
    while True:
        found = _fetch("GET", "/api/system-tests")
        if "cases" not in found:
            return json.dumps(found)
        asked = [c for c in found["cases"] if not cases or c["id"] in cases]
        waiting = [c["id"] for c in asked if c["status"] in ("queued", "computing")]
        if not waiting or time.monotonic() > deadline:
            ready = [c for c in asked if c["id"] not in waiting]
            return json.dumps({"finished": not waiting, "still_open": waiting, "passed": [c["id"] for c in ready if c["passed"]],
                               "not_passed": {c["id"]: [text for ok, text in c["check"] or [] if not ok] or "could not be computed" for c in ready if not c["passed"]}},
                              ensure_ascii=False)
        time.sleep(1)


@mcp.tool()
def play_system_test(case: str) -> str:
    """Show a system test in the 3D view in place of the live data center, which waits meanwhile. It plays on by itself and the
    live values return after its end."""
    return _req("POST", "/api/system-tests", {"action": "play", "case": case})


@mcp.tool()
def analyze_sst_test(case: str, signals: str = "", from_ms: float = 0, to_ms: float | None = None) -> str:
    """Analyse a recorded SST test case: every disturbance, trip, switching and change of mode in
    order with its time, the lowest and highest value of the main signals and when, and the result
    of each check. Use this for "what happened", "why" and "how long" questions. signals: other
    keys, comma separated, such as "vpos,vneg,spread,soc"; an unknown key returns the list.
    from_ms and to_ms look at a part of the case only. For a system test (PLANT_..., BATTERY_..., JOBS_...) it gives its checks and alarms."""
    if case.startswith(SYSTEM_TESTS):
        return list_system_tests(case)
    query = {"keys": signals, "t_from": from_ms / 1000, **({} if to_ms is None else {"t_to": to_ms / 1000})}
    return json.dumps(_fetch("GET", f"/api/sst-tests/{quote(case, safe='')}/analysis?{urlencode(query)}"), ensure_ascii=False)


@mcp.tool()
def detect_faults(case: str) -> str:
    """Let the neural network fault detector look at a recorded SST test case: which fault it names, from
    when to when, how sure it is, and what was really simulated. A second opinion beside the rules."""
    return json.dumps(_fetch("GET", f"/api/sst-tests/{quote(case, safe='')}/detection"), ensure_ascii=False)


@mcp.tool()
def get_fault_detector() -> str:
    """Both neural fault detectors: "live" says what the one of the live data center finds now in SSTs, battery converters, batteries
    and coolant units; "training" how far a training is; "networks" the last newly trained network beside the one in use, and
    beside the fixed rules. Read it once while a training runs; it does not wait."""
    return json.dumps(_fetch("GET", "/api/detector"), ensure_ascii=False)


@mcp.tool()
def train_fault_detector(network: Literal["plant", "sst_cases"], runs: Literal["existing", "new"] = "existing") -> str:
    """Train a fault detector again, on this machine, in the background. network: "plant" watches the live data center (SSTs, battery
    converters, batteries, coolant units; minutes), "sst_cases" names faults in the SST test cases (10 to 30 minutes). runs: "existing" learns
    from the simulated runs there are; "new" simulates all of them again first, which takes much longer and is needed only after the
    simulation model has changed. The result is compared with the network in use and is NOT used until the person puts it into use in the
    Studio under Fault Detector. Do not wait for it: say that it runs and where its progress shows."""
    return json.dumps(_fetch("POST", "/api/detector", {"action": "start", "network": network, "runs": runs})["training"], ensure_ascii=False)


@mcp.tool()
def compare_sst_tests(signal: str = "vbus") -> str:
    """Lowest, highest and mean value of one signal in all recorded SST test cases, to find the worst
    case. Useful signals: vbus (800 V bus), ipk (grid current, pu), lmax and lmin (module link
    voltages), tj (junction), served (load, %), i_flt (fault current, kA)."""
    found = _fetch("GET", f"/api/sst-tests-compare?{urlencode({'signal': signal})}")
    if "cases" not in found:
        return json.dumps(found, indent=2)
    rows = [f"{k}: min {v.get('min')}, mean {v.get('mean')}, max {v.get('max')} ({v['title']})" for k, v in found["cases"].items()]
    return "\n".join([f"{signal}, {len(rows)} recorded cases", *rows])


@mcp.tool()
def analyze_microgrid(minutes: float = 5, sst: int = 0) -> str:
    """Monitor and analyse the live AI data center over the last minutes (up to 60): checks against
    limits, statistics of every main signal, energy, SST efficiency, the rhythm of the load swings,
    alarms that came and went with their times, and an outlook: battery time left, spare SST power,
    temperature trends, and what would be served if the grid were lost now. components names battery converters,
    BMS and coolant units that are not normal; inspect_components tells more. sst: 0 the whole plant, or 1, 2, 3
    for one SST with its bus, battery and four rows."""
    return json.dumps(_fetch("GET", f"/api/datacenter/analysis?{urlencode({'minutes': minutes, 'sst': sst})}"), ensure_ascii=False)


@mcp.tool()
def inspect_components(kind: str, minutes: float = 5) -> str:
    """Condition of the battery's DC/DC converters (kind "dcdc"), the SSTs ("sst": junctions against power), battery containers with their BMS ("bms": cell
    voltages, temperatures, weakest cell) or coolant units ("cdu": flow, pump, strainer), or of one machine by its id
    (ess_dcdc_1, ess_4, cdu_7_b). For each: state normal, watch or act, findings with the measured and the normal value,
    likely cause and next step, and the values now. The state comes from the last minute."""
    return json.dumps(_fetch("GET", f"/api/datacenter/condition?{urlencode({'kind': kind.strip().lower(), 'minutes': minutes})}"), ensure_ascii=False)


@mcp.tool()
def analyze_signal(signal: str, method: str = "fft", case: str = "", from_ms: float = 0, to_ms: float | None = None,
                   minutes: float = 2, sst: int = 0) -> str:
    """Signal processing. method "fft" gives the strongest frequencies with amplitudes, and for grid
    voltages and currents (va, vb, vc, ia, ib, ic) also harmonics and THD. method "wavelet" gives when
    each frequency band is strongest and the moments of sudden change. With case: a signal of that SST
    test (vbus, ia, lmax, P, ...), 2000 values a second, up to 1000 Hz; from_ms and to_ms choose a part,
    for a steady THD one without a disturbance. Without case: a live signal (grid_mw, load_mw, bus_v,
    junction_c, ...) of the last minutes, 10 values a second, up to 5 Hz; sst 1, 2 or 3 for one SST, 0 for the whole plant."""
    query = {"signal": signal, "method": method, "case": case, "t_from": from_ms / 1000, "minutes": minutes, "sst": sst}
    if to_ms is not None:
        query["t_to"] = to_ms / 1000
    return json.dumps(_fetch("GET", f"/api/signal?{urlencode(query)}"), ensure_ascii=False)


@mcp.tool()
def estimate_wear(minutes: float = 5, sst: int = 1) -> str:
    """Lifing of one SST (1, 2 or 3): wear of its SiC modules (junction temperature swings) and link capacitors (hot spot
    and voltage) if the live plant went on as in the last minutes, and what smoothing by the battery would
    change. For comparing ways of operating, never a failure date: always tell the basis it gives."""
    return json.dumps(_fetch("GET", f"/api/datacenter/wear?{urlencode({'minutes': minutes, 'sst': sst})}"), ensure_ascii=False)


@mcp.tool()
def measure_microgrid(seconds: int = 30, sst: int = 0) -> str:
    """Wait 10 to 45 seconds and analyse only that time. Use it after a change to measure its effect."""
    seconds = min(45, max(10, seconds))
    # By the simulation's own clock, which runs a little slower than ours: otherwise the values would reach back before the change.
    def clock() -> float | None:
        return _fetch("GET", "/api/state").get("time_sec")

    start, give_up = clock(), time.monotonic() + 1.5 * seconds + 5
    time.sleep(seconds + 1)
    while start is not None and (now := clock()) is not None and now < start + seconds + 1 and time.monotonic() < give_up:
        time.sleep(0.5)
    return analyze_microgrid(seconds / 60, sst)


@mcp.tool()
def compare_ems_options(aim: str) -> str:
    """Optimize the use of the battery: try ten settings on copies of the live data center, 60 seconds each,
    and rank them for one aim. Nothing is changed. aim: smooth_grid (small swings), low_peak (lowest grid
    peak), low_wear (small temperature swings of the SST), outage_ready (battery full for a grid loss)."""
    return json.dumps(_fetch("GET", f"/api/datacenter/ems-options?{urlencode({'aim': aim})}"), ensure_ascii=False)


@mcp.tool()
def estimate_parameters(case: str = "", minutes: float = 5, sst: int = 1) -> str:
    """Estimate plant parameters from measured values, beside the design. Without case, of one SST (1, 2 or 3) of the live data
    center: SST loss curve, junction temperature, grid resistance, battery capacity; and, for how the SCR estimation is doing, every
    recorded test case in which the SST's controller measured the grid. With case, of an SST
    test: what the SST controller's own online estimators found (grid strength SCR, reactor, link capacitor, resistance and
    resonance of the 72 transformers with their ageing alarms), the gains they set, and losses."""
    path = f"/api/sst-tests/{quote(case, safe='')}/parameters" if case else f"/api/datacenter/parameters?{urlencode({'minutes': minutes, 'sst': sst})}"
    return json.dumps(_fetch("GET", path), ensure_ascii=False)


def _tuning_report(found: dict) -> str:
    """The verdict first; a result that is no better is not laid out like a proposal."""
    if found.get("state") == "searching":
        found["next"] = ("The search goes on by itself, also when this chat is closed. Do not read it again now. Tell the person how far it is, about how "
                         "many minutes are left, and to ask later for the tuning result: nobody is told by itself when it is done.")
    if found.get("state") != "done" or "design" not in found:
        return json.dumps(found, ensure_ascii=False)
    better, best = found["better_than_design"], found["gains_as_multiples_of_design"]
    units = ("dip_v, overshoot_v, ripple_v: volts on the 800 V bus, smaller is better. sag_dip_v: in a grid voltage sag. link_max_v: highest link voltage in volts. "
             "grid_loss_dip_v, grid_loss_error_v: dip and remaining error when the battery holds the bus alone. battery_overshoot_mw: peak above its final power. PLL: distance is the closest approach of the Nyquist curves to -1, larger is better, "
             "as are gain_margin_db and phase_margin_deg")
    return json.dumps({
        "verdict": found.get("verdict") or ("Worth trying" if better else "Keep the design: nothing found that is clearly better"),
        "gains_to_use": best if better else "the design, all 1.0",
        **({"best_found_as_multiples_of_design": best} if better else {}), "score_design_is_1": found["score"],
        "score_on_other_plants": found["score_other_plants"], "design": found["design"], "best_found" if better else "rejected": found["proposed"], "units": units, "finished_at": found["finished_at"],
        **{k: found[k] for k in ("settings", "at_the_edge_of_the_range", "limits_of_the_model") if k in found and (better or k == "limits_of_the_model")}, "about": found["about"],
    }, ensure_ascii=False)


@mcp.tool()
def search_sst_tuning(converter: Literal["sst", "dcdc", "pll"], gains: list[str] | None = None, again: bool = False) -> str:
    """Start a search for better controller gains on the full SST model, on a strong and a weak grid.
    converter: "dcdc" when the DC/DC converter of the battery (DAB, BESS converter) is asked about, "pll" for the PLL (grid
    synchronisation) and for margins on weak grids, "sst" for the SST controller otherwise.
    gains: sst: energy_p, energy_i, feedforward, bus_trim, current_p; dcdc: droop, response_time, restoration; pll: pll_speed, pll_damping; all when left
    out. It computes for ten minutes to half an hour in the background and changes nothing. Do not wait for it: say that it runs. When there is
    a result already it is returned instead, unless again is true."""
    latest = _fetch("GET", f"/api/sst-tuning?converter={converter}")
    if latest.get("state") == "searching" or (latest.get("state") == "done" and not again):
        return _tuning_report(latest)
    return _tuning_report(_fetch("POST", "/api/sst-tuning", {"gains": gains or [], "converter": converter}))


@mcp.tool()
def get_sst_tuning(converter: Literal["sst", "dcdc", "pll"]) -> str:
    """The latest search for controller gains of the SST ("sst") or of the battery's DC/DC converter ("dcdc") or of the PLL ("pll"): how far it is, or the proposed gains as multiples of the
    design with bus dip, overshoot, ripple and current before and after. Read it once; it does not wait."""
    return _tuning_report(_fetch("GET", f"/api/sst-tuning?converter={converter}"))


def _with_plots(found: dict) -> str:
    """The Studio's agent finds the block and puts the plots under the answer, whatever the model writes."""
    plots = found.pop("plots", [])
    if plots:
        found["plots_shown"] = "The chat shows these plots under your answer by itself, so do not draw them again:\n```plot\n" + "\n".join(plots) + "\n```"
    return json.dumps(found, ensure_ascii=False)


@mcp.tool()
def write_report(title: str, text: str, formats: list[Literal["docx", "pdf"]] | None = None, plots: list[str] | None = None) -> str:
    """Not for a work order, which the service specialist writes into the plant's list. Write a report as a Word (docx) and a PDF file for the person to download from the chat; both when formats is left out.
    text: the whole report in Markdown: headings with ##, short paragraphs, lists, tables with |, formulas in LaTeX. Begin with a
    summary, then findings with their numbers, units and times, then what to do. Use only facts from tools or this chat, and name no cause that no tool gave. Plots of this
    chat, the live values, alarms and conditions of the data center are added by themselves. No mermaid."""
    if re.match(r"\W*(maintenance )?work order\b", title, re.IGNORECASE):
        return json.dumps({"ok": False, "error": "A work order is an entry in the plant's list, not a file, and none was written. Give the person's order to the service specialist with ask_specialist."})
    found = _fetch("POST", "/api/reports", {"title": title, "text": text, "plots": plots or [], **({"formats": formats} if formats else {})})
    if not found.get("ok"):
        return json.dumps(found, ensure_ascii=False)
    return json.dumps({"ok": True, "files_shown": "The chat shows the files for download by itself:\n```plot\n" + "\n".join(found["plots"]) + "\n```"})


@mcp.tool()
def plot_data(signals: list[str], cases: list[str] | None = None, coil: str = "", minutes: float = 5, ssts: list[int] | None = None,
              from_ms: float = 0, to_ms: float | None = None, spectrum: bool = False, title: str = "") -> str:
    """Plot recorded data in the chat, whenever a plot, curve, trend or graph is asked for. Up to 4 lines of the same unit;
    each other unit gets its own panel. Plots over time; spectrum=true only when a spectrum, frequencies or FFT are asked for.
    Live data center (no cases, no coil), the last minutes, up to 60: grid_mw, sst_mw, battery_mw, load_mw, loss_kw, grid_kv,
    bus_v, junction_c, soc_pct, served_pct, coolant_c; ssts [0] is the whole plant; for each SST signals ["sst_mw"] with ssts [1,2,3]. Also single
    machines as id.value: ess_3.cell_min_mv, cdu_7_a.strainer_kpa, ess_dcdc_1.temp_c.
    SST test cases: cases by id, such as ["SAG_60"], several to compare; signals vbus, P, Pload, Pbat, ipk, ia, ib, ic, va,
    vb, vc, vp, lmax, lmin, tj, f, served, i_flt and others; from_ms and to_ms choose a part.
    Hot strip mill: coil "latest" or a key from list_coils; signals thickness_mm, fdt_c, ct_c."""
    body = {"signals": signals, "cases": cases or [], "coil": coil, "minutes": minutes, "ssts": ssts or [0], "t_from": from_ms / 1000,
            "t_to": None if to_ms is None else to_ms / 1000, "kind": "spectrum" if spectrum else "time", "title": title}
    return _with_plots(_fetch("POST", "/api/plots", body))


@mcp.tool()
def run_stability_sweep(scr: float = 10, load_pct: float | None = None, battery_mw: float = 0, ssts: int = 3,
                        gains: dict[str, float] | None = None) -> str:
    """Wideband stability assessment of the data center: puts recorders at the 35 kV connection (POC) and the 800 V bus of the
    full SST model, sweeps 2 Hz to 5 kHz with small injections, and works out impedances, Middlebrook ratio, Nyquist curves,
    gain and phase margins. scr: short-circuit ratio of the grid for the whole plant, 1.2 to 40. load_pct: load of each SST,
    as now in the live twin when left out. battery_mw: of the whole plant, discharging positive. ssts: how many are connected.
    gains: multiples of the design gains to try (energy_p, energy_i, feedforward, bus_trim, current_p; pll_speed, pll_damping;
    of the battery's DC/DC converter: droop, response_time, restoration). Takes some minutes
    and changes nothing in the live twin; the same setting is not computed twice. Then get_stability_result.
    Not for a short circuit, sag or any other event or test case: this shows none of them. The short-circuit ratio is only
    the strength of the grid."""
    body = {"scr": scr, "battery_mw": battery_mw, "ssts": ssts, "gains": gains or {}} | ({"load_pct": load_pct} if load_pct else {})
    return _with_plots(_fetch("POST", "/api/stability", body))


@mcp.tool()
def get_stability_result(max_seconds: int = 45) -> str:
    """The latest stability sweep: progress, or verdict, margins with their frequencies, Middlebrook ratio, and the plots to
    show in the chat (impedances, ratio, Nyquist). Waits up to 45 seconds; call it again while the state is sweeping."""
    deadline = time.monotonic() + min(45, max(0, max_seconds))
    while True:
        found = _fetch("GET", "/api/stability")
        if found.get("state") != "sweeping" or time.monotonic() > deadline:
            return _with_plots(found)
        time.sleep(1)


@mcp.tool()
def list_work_orders(only_open: bool = True) -> str:
    """Maintenance work orders of the data center: the only place that says which are open. The action log does not."""
    found = _fetch("GET", "/api/work-orders")
    if "orders" not in found:
        return json.dumps(found)
    return json.dumps([o for o in found["orders"] if o["open"] or not only_open][-30:], ensure_ascii=False)


@mcp.tool()
def create_work_order(equipment_id: str, task: str, reason: str, priority: str = "this week") -> str:
    """Write a maintenance work order. equipment_id as in get_sim_state (sst_a, cdu_1_b, dc_battery, ...).
    reason: the measured evidence. priority: "now", "this week" or "next stop"."""
    return _req("POST", "/api/work-orders", {"equipment_id": equipment_id, "task": task, "reason": reason, "priority": priority})


@mcp.tool()
def close_work_order(number: int) -> str:
    """Mark a work order as done."""
    return _req("POST", f"/api/work-orders/{number}/close")


ONLINE_ESTIMATION = re.compile(
    r"\bscr\b|short.circuit ratio|grid (impedance|strength)|weak.grid|ctl-?27|doublet|\bage?ing\b|param_est|online (parameter )?estimat", re.I)
HANDBOOK = dict(
    re.findall(r"^## (\w+)\n(.*?)(?=^## |\Z)", (Path(__file__).parent / "microgrid_handbook.md").read_text("utf-8"), re.M | re.S)
)


@mcp.tool()
def microgrid_handbook(topic: str) -> str:
    """Read the engineering handbook of the AI data center microgrid before explaining equipment,
    operation, protection or a fault. Topics: overview, equipment_35kv, sst, dc_800v, battery,
    converter, bms, racks_cooling, cdu, operation, ems, jobs (compute job scheduler), protection, diagnosis, fault_detectors, prognosis, signal_processing, tuning,
    maintenance, test_cases, control_code, control_theory, online_estimation (grid impedance and SCR, ageing of parts), stability,
    limits_of_model."""
    text = HANDBOOK.get(topic.strip().lower())
    return text.strip() if text else f"No topic '{topic}'. Topics: {', '.join(HANDBOOK)}"


@mcp.tool()
def search_sst_library(query: str, source: str = "") -> str:
    """Search the SST's specifications and control code: ratings, requirements, how it works, control algorithms, gains,
    limits, protection, known open points. Use technical English words, or names such as CTL-04, PRT-03, v_link_ov_trip.
    source: "this_sst" (design basis and review of the 35 kV SST of this data center), "code" (its control code),
    "spec_pack" (full design, hardware, controls and test specifications, but of a 13.8 kV delta SST, another machine);
    "settings" (src/pinn_sst/sst_params.py: every setting of the SST, its controllers and the battery's DC/DC converter, with the value
    in use; ask here first for any gain, limit, delay or rating); empty searches all. Read a hit with read_sst_library before you answer from it."""
    found = library.library()
    if found is None:
        return library.MISSING
    if source and source not in library.SOURCES:
        return json.dumps({"ok": False, "error": f"Unknown source '{source}'. Sources: {', '.join(library.SOURCES)}"})
    wanted = [source] if source else list(library.SOURCES)
    # A table of gains over the grid strength is easily misread in the code, so the checked explanation comes along
    known = {"checked_answer_first": HANDBOOK["online_estimation"].strip()} if ONLINE_ESTIMATION.search(query) else {}
    return json.dumps({"version": found.version, **known, **{s: {"what": library.SOURCES[s], "hits": found.search(query, s, 7 if source else 4)} for s in wanted}},
                      ensure_ascii=False)


@mcp.tool()
def read_sst_library(name: str, part: int = 1) -> str:
    """Read a section or a piece of control code by the id that search_sst_library gave, a function by its name
    (sst_load_shed_step), or lines of a file (sst_controller.c:480-560). Code comes with its line numbers. Long ones come
    in parts."""
    found = library.library()
    return json.dumps(found.read(name, part), ensure_ascii=False) if found else library.MISSING


@mcp.tool()
def trace_in_code(name: str) -> str:
    """Where a variable, parameter, constant or function of the SST's control code is set and where it is used, with
    file and line, and what the C compiler's analysis says about it. The way to follow a signal or find who changes a
    value. name is case sensitive. "compiler" gives the compiler's own list of findings."""
    found = library.library()
    if found is None:
        return library.MISSING
    if name.strip().lower() == "compiler":
        serious = [x for x in found.compiler if "-Wdouble-promotion" not in x and "-Wfloat-conversion" not in x and "-Wunknown-pragmas" not in x]
        return json.dumps({"findings": serious[:40] or "none beyond the following", "only_rounding_or_pragma_remarks": len(found.compiler) - len(serious),
                           "version": found.version}, ensure_ascii=False)
    return json.dumps(found.trace(name), ensure_ascii=False)


@mcp.tool()
def play_sst_test(case: str) -> str:
    """Show a recorded SST test case in the 3D view, in slow motion, without computing it again. It plays on
    by itself; nothing needs to be stopped or waited for."""
    return _req("POST", "/api/sst-tests", {"action": "play", "case": case})


@mcp.tool()
def stop_sst_tests() -> str:
    """Break off the SST and system tests and go back to the live data center. Only when the person asks for it: they can
    watch a case to its end and go back themselves."""
    _req("POST", "/api/sst-tests", {"action": "stop"})
    for action in ("stop", "leave"):
        _req("POST", "/api/system-tests", {"action": action})
    return _req("POST", "/api/sst-tests", {"action": "leave"})


@mcp.tool()
def select_sim_world(world_id: str) -> str:
    """Run the simulation that matches a world, e.g. tcm5_plant, es_hsm_v31 or ai_datacenter."""
    return _req("POST", f"/api/world/{quote(world_id, safe='')}")


@mcp.tool()
def reset_simulation() -> str:
    """Reset the live plant to its defaults and clear faults: its history is lost for everyone. Only when the
    person asks for a reset. Never needed before an SST test case."""
    return _req("POST", "/api/reset")


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
