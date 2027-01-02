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
import re
from collections.abc import Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

# Before numpy is loaded. Its OpenBLAS ends its threads at every fork of this process; a calculation that waits for them
# then never returns, and the service hangs. The live values are too small to gain from threads. For the same reason jobs
# are started with the nice command and not with preexec_fn, which forces a fork.
os.environ["OPENBLAS_NUM_THREADS"] = "1"

import numpy as np
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import analysis
import detection
import plant_watch
import ems_optimizer
import lifing
import limits
import parameters
import plots
import reports
import signals
from action_log import ActionLog
from adapter import SimulationAdapter, Tcm5PlantAdapter
from blocks import BLOCKS
from coils import CoilHistory
from datacenter import BATTERY_MW, SST_RATED_MW, AiDatacenter, junction_c
from mill_state import MillState
from plant import PlantAdapter, plant_coils
from plant_client import PlantConfigError
from plant_tests import CASES as SYSTEM_CASES, PlantTests
from sst_tests import CASES, MODEL, RECORD_SEC, Run, SstTests
from detector_training import Training
from stability import StabilityStudies, setting_of
from tuning import CONVERTERS, Tuning
from twin import MODEL_VERSION, TWIN_DIR, HsmTwin, hmi_page
from work_orders import WorkOrders

logger = logging.getLogger("uvicorn.error")

# The hub also opens the TCM-5 world by default, so start on its simulation.
# FORGEWORLD_START_WORLD changes the first world of both.
ADAPTERS = {cls.name: cls for cls in (Tcm5PlantAdapter, HsmTwin, AiDatacenter)}
sim: SimulationAdapter = Tcm5PlantAdapter()
# One for the whole run, because the HMI copies connect to it.
DATA_DIR = Path(os.environ.get("FORGEWORLD_SIM_DATA_DIR") or Path(__file__).parent / "data")
twin = HsmTwin(CoilHistory(DATA_DIR / "coils.jsonl"), MillState(DATA_DIR / "mill_state.json", MODEL_VERSION))
coils = {"simulation": twin.history, **plant_coils(DATA_DIR)}
tests = AiDatacenter.tests = SstTests(DATA_DIR / "sst_tests")
plant_tests = AiDatacenter.plant_tests = PlantTests(DATA_DIR / "system_tests")
tests.companion = detection.Companion()
tunings = {"sst": Tuning(DATA_DIR / "sst_tuning.json"), "dcdc": Tuning(DATA_DIR / "dcdc_tuning.json", converter="dcdc"),
           "pll": Tuning(DATA_DIR / "pll_tuning.json", converter="pll")}
stability = StabilityStudies(DATA_DIR / "stability")
plot_store = plots.PlotStore(DATA_DIR / "plots")
report_store = reports.Reports(DATA_DIR / "reports")
work_orders = WorkOrders(DATA_DIR / "work_orders.json")
action_log = ActionLog()  # kept in its file as soon as the service runs, see lifespan
agent_pace = limits.Pace()
history = analysis.History()  # of the live data center
watch = plant_watch.PlantWatch()
training = Training(DATA_DIR / "training", {"sst_cases": detection.FOLDER, "plant": plant_watch.FOLDER}, {
    "sst_cases": lambda: detection.load(training.in_use("sst_cases")), "plant": lambda: watch.load(training.in_use("plant"))})
for _load in training.reload.values():
    _load()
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
            if isinstance(sim, AiDatacenter) and "sst_test" not in frame and "system_test" not in frame:
                history.add(frame)
                watch.look(history.condition)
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
    action_log.open(DATA_DIR / "action_log.jsonl")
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
        tests.stop()
        plant_tests.stop()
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
    load_profile: str | None = Field(default=None, max_length=60)  # training, steady or a file in data/load_profiles
    rack_load_pct: float | None = Field(default=None, ge=0, le=100)
    battery_mw: float | None = Field(default=None, ge=-7.5, le=7.5)  # of all batteries; discharging is positive
    ems_mode: Literal["manual", "smooth", "limit_grid", "reserve"] | None = None
    grid_limit_mw: float | None = Field(default=None, ge=3, le=30)  # of the plant
    reserve_pct: float | None = Field(default=None, ge=25, le=95)
    breakers: dict[str, bool] | None = None  # True is closed
    scheduler: Literal["off", "priority", "budget"] | None = None


class JobRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    name: str = Field(min_length=1, max_length=60)
    priority: Literal["high", "normal", "low"] = "normal"
    kind: Literal["training", "steady"] = "training"
    rows: int = Field(default=1, ge=1, le=4)
    hours: float | None = Field(default=None, gt=0, le=10_000)  # at full speed; without it the job runs until it is cancelled


class DisturbanceRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    delta_mm: float = Field(default=0.28, ge=-10, le=10)
    equipment_id: str | None = None
    kind: str | None = Field(default=None, max_length=20)  # of the fault, for a CDU, battery container or its converter


class SstTestCommand(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    action: Literal["run", "play", "leave", "stop", "speed", "seek"]
    cases: list[str] | None = None  # for run; all of them when left out
    case: str | None = None  # for play
    speed: float | None = None  # simulated seconds per second
    t: float | None = None  # seconds into the played case


@app.get("/api/sst-tests")
def get_sst_tests() -> dict[str, Any]:
    """The test cases of the SST dashboard with their latest results."""
    return tests.overview()


@app.get("/api/datacenter/analysis")
def analyze_datacenter(minutes: float = Query(default=5, gt=0, le=60), sst: int = Query(default=0, ge=0, le=BLOCKS)) -> dict[str, Any]:
    """Statistics, energy and events of the live data center over the last minutes."""
    if not isinstance(sim, AiDatacenter):
        raise HTTPException(409, "The AI data center is not open, so it has no live values")
    return {"settings": _datacenter().settings_text(), **history.analyze(minutes, sst)}


@app.get("/api/datacenter/wear")
def datacenter_wear(minutes: float = Query(default=5, gt=0, le=60), sst: int = Query(default=1, ge=1, le=BLOCKS)) -> dict[str, Any]:
    """Wear of SiC modules and link capacitors if the plant went on as in the last minutes."""
    _datacenter()
    try:
        junction, power = (history.values(k, minutes, sst) for k in ("junction_c", "sst_mw"))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"of": f"SST {sst}", **lifing.estimate(junction, power, analysis.SAMPLE_SEC, junction_c, BATTERY_MW)}


def _datacenter() -> AiDatacenter:
    if not isinstance(sim, AiDatacenter):
        raise HTTPException(409, "The AI data center is not open, so it has no live values")
    return sim


@app.get("/api/datacenter/parameters")
def datacenter_parameters(minutes: float = Query(default=5, gt=0, le=60), sst: int = Query(default=1, ge=1, le=BLOCKS)) -> dict[str, Any]:
    """Plant parameters estimated from the last minutes, beside the design."""
    _datacenter()
    try:
        columns = {k: history.values(k, minutes, sst) for k in analysis.LIVE}
        found = parameters.live(columns, history.values("grid_mw", minutes))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    runs = {case: run for case in CASES if (run := tests.run_of(case)) is not None and run.status == "done"}
    return {"of": f"SST {sst}", **found, "grid_strength_in_sst_test_cases": parameters.measured_in_tests(runs)}


@app.get("/api/datacenter/condition")
def datacenter_condition(kind: str = Query(max_length=20), minutes: float = Query(default=5, gt=0, le=60)) -> dict[str, Any]:
    """Condition of the battery converters (dcdc), battery management systems (bms) or coolant units (cdu), or of one of them."""
    _datacenter()
    try:
        return history.condition.inspect(kind, minutes)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/datacenter/ems-options")
def ems_options(aim: str) -> dict[str, Any]:
    """Ways to use the battery, tried on copies of the live plant, the best for this aim first."""
    try:
        return ems_optimizer.compare(_datacenter(), aim)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class TuningCommand(BaseModel):
    gains: list[str] = []
    converter: Literal["sst", "dcdc", "pll"] = "sst"


@app.get("/api/sst-tuning")
def get_tuning(converter: Literal["sst", "dcdc", "pll"] = "sst") -> dict[str, Any]:
    return tunings[converter].progress()


@app.post("/api/sst-tuning")
def start_tuning(command: TuningCommand) -> dict[str, Any]:
    """Search better gains for the SST or the battery's DC/DC converter. Takes minutes and changes nothing in the twin."""
    busy = next((t for t in tunings.values() if t.progress()["state"] == "searching"), None)
    if busy:
        raise HTTPException(409, f"A search for the {CONVERTERS[busy.converter].name} is running; about {busy.progress()['minutes_left_about'] or 20} minutes left. One at a time.")
    try:
        tunings[command.converter].start(command.gains)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True, **tunings[command.converter].progress()}


class SweepCommand(BaseModel):
    """`load_pct` of one SST's rated power, by default as in the live twin. `battery_mw` of all batteries together."""

    scr: float = Field(default=10.0, ge=1.2, le=40)
    load_pct: float | None = Field(default=None, ge=5, le=100)
    battery_mw: float = Field(default=0.0, ge=-7.5, le=7.5)
    ssts: int = Field(default=3, ge=1, le=BLOCKS)
    gains: dict[str, Annotated[float, Field(ge=0.2, le=4)]] = {}


class TrainingCommand(BaseModel):
    action: Literal["start", "stop", "use", "back"]
    network: Literal["sst_cases", "plant"] = "plant"
    runs: Literal["existing", "new"] = "existing"
    candidate: str = Field(default="", max_length=40)


@app.get("/api/detector")
def get_detector() -> dict[str, Any]:
    """Both fault detectors: what the live one finds now, their training, and how new networks compare."""
    return {"live": watch.report(), **training.report()}


@app.post("/api/detector")
def command_detector(command: TrainingCommand) -> dict[str, Any]:
    """Order or stop a training, put a newly trained network into use, or go back to the one before."""
    try:
        if command.action == "start":
            training.order(command.network, command.runs)
        elif command.action == "stop":
            training.stop()
        elif command.action == "use":
            training.use(command.network, command.candidate)
        else:
            training.back(command.network)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True, **training.report()}


@app.get("/api/stability")
def get_stability() -> dict[str, Any]:
    return stability.status


@app.post("/api/stability")
def start_stability(command: SweepCommand) -> dict[str, Any]:
    """Frequency sweep at the 35 kV connection and the 800 V bus of the full SST model. Changes nothing in the twin."""
    load = command.load_pct
    if load is None:
        now = _datacenter().last_frame["datacenter"]["load_mw"] / command.ssts / SST_RATED_MW
        load = min(100.0, max(5.0, 5 * round(20 * now)))
    try:
        return stability.start(setting_of(command.scr, load, command.battery_mw, command.ssts, command.gains))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/stability/plots/{study}/{name}")
def stability_plot(study: str, name: str) -> Response:
    try:
        return Response(stability.plot(study, name), media_type="image/svg+xml")
    except KeyError as exc:
        raise HTTPException(404, "This plot is not kept any more") from exc


class WorkOrder(BaseModel):
    equipment_id: str = Field(min_length=1, max_length=60)
    task: str = Field(min_length=3, max_length=300)
    reason: str = Field(default="", max_length=600)
    priority: str = "this week"


@app.get("/api/work-orders")
def get_work_orders() -> dict[str, Any]:
    return {"orders": work_orders.all()}


@app.post("/api/work-orders")
def add_work_order(order: WorkOrder) -> dict[str, Any]:
    if order.equipment_id not in _datacenter().last_frame["equipment"]:
        raise HTTPException(422, f"Unknown equipment '{order.equipment_id}'")
    try:
        return {"ok": True, "order": work_orders.add(**order.model_dump())}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/work-orders/{number}/close")
def close_work_order(number: int) -> dict[str, Any]:
    try:
        return {"ok": True, "order": work_orders.close(number)}
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/api/signal")
def analyze_signal(
    signal: str, method: Literal["fft", "wavelet"] = "fft", case: str = "", t_from: float = 0.0,
    t_to: float | None = None, minutes: float = Query(default=2, gt=0, le=60), sst: int = Query(default=0, ge=0, le=BLOCKS),
) -> dict[str, Any]:
    """Spectrum or wavelets of a recorded signal of an SST test case, or of a live one when no case is named."""
    try:
        if case:
            values, start = analysis.part_of(_recorded(case), signal, t_from, t_to)
            sample = RECORD_SEC
            fundamental = MODEL["f"] if signal in analysis.AC_SIGNALS else None
        else:
            _datacenter()
            values, start, sample, fundamental = history.values(signal, minutes, sst), 0.0, analysis.SAMPLE_SEC, None
        found = signals.spectrum(values, sample, fundamental) if method == "fft" else signals.wavelet(values, sample, start)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"signal": signal, "source": case or "live", "samples": len(values), **found}


class PlotRequest(BaseModel):
    """Without cases and coil: live values of the data center. `ssts`: 0 is the whole plant."""

    signals: list[str] = Field(min_length=1, max_length=16)
    cases: list[str] = Field(default=[], max_length=4)
    coil: str = ""
    minutes: float = Field(default=5, gt=0, le=60)
    ssts: list[Annotated[int, Field(ge=0, le=BLOCKS)]] = Field(default=[0], min_length=1, max_length=4)
    t_from: float = 0.0
    t_to: float | None = None
    kind: Literal["time", "spectrum"] = "time"
    title: str = Field(default="", max_length=90)


def _plot_lines(request: PlotRequest) -> tuple[str, str, list[plots.Line], float]:
    """Title, name of the axis, lines, and seconds between two values."""
    if request.coil:
        known = [c for h in coils.values() for c in h.coils.values()]
        coil = next((c for c in known if c["key"] == request.coil), None)
        if request.coil == "latest":
            shown = coils[plant.coil_source if plant else "simulation"]
            coil = shown.coils[shown.latest] if shown.latest else None
        if coil is None:
            raise ValueError("There is no such coil in the history")
        lines = []
        for key in request.signals:
            if key not in plots.COIL_SIGNALS:
                raise ValueError(f"Unknown coil signal {key}. Signals: {', '.join(plots.COIL_SIGNALS)}")
            values = np.array([np.nan if v is None else v for v in coil["profile"][key]], dtype=float)
            if len(values) < 2:
                raise ValueError(f"Coil {coil['coil']} has no record of {key}")
            target, off = coil["targets"][key], coil["limits"][key]["marginal"]
            lines.append(plots.Line(*plots.COIL_SIGNALS[key], np.arange(len(values)) * coil["spacing_m"], values,
                                    () if target is None else (target - off, target, target + off)))
        return f"Coil {coil['coil']} ({coil['source'].replace('_', ' ')}), dashed: target and limits", "Metres from the head", lines, 0.0
    if request.cases:
        lines = []
        for case in request.cases:
            for key in request.signals:
                values, start = analysis.part_of(_recorded(case), key, request.t_from, request.t_to)
                name, unit = plots.named(key)
                label = name if len(request.cases) == 1 else case if len(request.signals) == 1 else f"{case}: {name}"
                lines.append(plots.Line(label, unit, 1000 * (start + np.arange(len(values)) * RECORD_SEC), values))
        if len(request.cases) == 1:
            title = f"{request.cases[0]}: {CASES[request.cases[0]]['title']}"
        else:
            title = f"{plots.named(request.signals[0])[0] if len(request.signals) == 1 else 'Signals'} in {len(request.cases)} cases"
        return title, "Milliseconds", lines, RECORD_SEC
    _datacenter()
    lines, samples = [], set()
    for key in request.signals:
        machine, _, field = key.partition(".")
        ssts = request.ssts
        if field in analysis.LIVE and (one := re.fullmatch(r"ssts\[([0-9])\]|sst_([1-9])", machine)):
            # As the live data names them: ssts[0] is the first, which is sst_1
            number = int(one[1]) + 1 if one[1] else int(one[2])
            if number > BLOCKS:
                raise ValueError(f"There are only {BLOCKS} SSTs")
            key, field, ssts = field, "", [number]
        if field:
            found = [(f"{machine} {field}", plots.unit_of(field), history.condition.series(machine, field, request.minutes), 1.0)]
        else:
            found = [(analysis.LIVE.get(key, (key, ""))[0] + ("" if ssts == [0] else f", {f'SST {sst}' if sst else 'whole plant'}"),
                      analysis.LIVE.get(key, ("", ""))[1], history.values(key, request.minutes, sst), analysis.SAMPLE_SEC) for sst in ssts]
        for name, unit, values, sample in found:
            samples.add(sample)
            lines.append(plots.Line(name, unit, (np.arange(len(values)) - len(values) + 1) * sample / 60, values))
    if request.kind == "spectrum" and len(samples) > 1:
        raise ValueError("Values of single machines come once a second and plant signals ten times: plot their spectra separately")
    span = -min(float(line.x[0]) for line in lines)
    return f"Live data center, last {span:.3g} min", "Minutes, 0 is now", lines, samples.pop()


@app.post("/api/plots")
def make_plot(request: PlotRequest) -> dict[str, Any]:
    """Draws recorded values. The answer names the plot for the chat and sums up its lines."""
    try:
        title, axis, lines, sample = _plot_lines(request)
        about = plots.describe(lines)
        if request.kind == "spectrum":
            if not sample:
                raise ValueError("A coil has no spectrum here")
            for entry, line in zip(about, lines, strict=True):
                entry["strongest_frequencies"] = signals.spectrum(line.y, sample, count=3)["peaks"]
            lines, axis, title = [plots.amplitudes(line, sample) for line in lines], "Frequency (Hz)", f"Spectrum. {title}"
        svg = plots.draw(request.title or title, lines, axis)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"ok": True, "plots": [f"data/{plot_store.add(svg)}"], "title": request.title or title, "lines": about}


@app.get("/api/plots/{name}")
def get_plot(name: str) -> Response:
    try:
        return Response(plot_store.get(name), media_type="image/svg+xml")
    except KeyError as exc:
        raise HTTPException(404, "This plot is not kept any more") from exc


class ReportRequest(BaseModel):
    """`text` is Markdown. `plots` are added at the end when the text does not place them itself."""

    title: str = Field(min_length=3, max_length=120)
    text: str = Field(min_length=10, max_length=60_000)
    formats: list[Literal["docx", "pdf"]] = Field(default=["docx", "pdf"], min_length=1, max_length=2)
    plots: list[Annotated[str, Field(pattern=r"^(stability/[\d-]+/[a-z_]+|data/[\d-]+)$")]] = Field(default=[], max_length=12)
    live_values: bool = True


def _plot_svg(name: str) -> str:
    kind, _, rest = name.partition("/")
    return stability.plot(*rest.split("/", 1)) if kind == "stability" else plot_store.get(rest)


@app.post("/api/reports")
def write_report(request: ReportRequest) -> dict[str, Any]:
    """Write a report as Word and PDF files."""
    text = request.text
    if missing := [name for name in dict.fromkeys(request.plots) if name not in text]:
        text += "\n\n## Plots\n\n```plot\n" + "\n".join(missing) + "\n```"
    live: list[Any] = []
    if request.live_values and isinstance(sim, AiDatacenter) and "datacenter" in sim.last_frame and not sim.last_frame.get("sst_test") and not sim.last_frame.get("system_test"):
        live = reports.live_part(sim.last_frame, history.condition.overview(), sim.settings_text())
    try:
        files = report_store.write(request.title, text, request.formats, _plot_svg, live)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "plots": [f"report/{name}" for name in files]}


@app.get("/api/reports/{name}")
def get_report(name: str) -> FileResponse:
    try:
        return FileResponse(report_store.get(name), filename=name)
    except KeyError as exc:
        raise HTTPException(404, "This report is not kept any more") from exc


@app.get("/api/sst-tests-compare")
def compare_sst_tests(signal: str = "vbus") -> dict[str, Any]:
    """Lowest, highest and last value of one signal in every case that has been run."""
    found = {}
    try:
        for case in tests.results:
            if run := tests.run_of(case):
                found[case] = {"title": CASES[case]["title"], **analysis.extremes(run, signal)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"signal": signal, "cases": found}


def _recorded(case: str) -> Run:
    if case not in CASES:
        raise HTTPException(404, f"Unknown SST test '{case}'")
    run = tests.run_of(case)
    if run is None or run.status != "done":
        raise HTTPException(409, f"The SST test '{case}' has not been run, or is still being computed")
    return run


@app.get("/api/sst-tests/{case}/parameters")
def sst_test_parameters(case: str) -> dict[str, Any]:
    return parameters.of_test(_recorded(case))


@app.get("/api/sst-tests/{case}/detection")
def sst_test_detection(case: str) -> dict[str, Any]:
    """What the neural fault detector says about a recorded case."""
    try:
        return detection.of_run(_recorded(case))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/sst-tests/{case}/analysis")
def analyze_sst_test(case: str, keys: str = "", t_from: float = 0.0, t_to: float | None = None) -> dict[str, Any]:
    """What happened in a case, in order, and the extremes of its signals."""
    run = _recorded(case)
    try:
        found = analysis.analyze_test(run, MODEL["modes"], [k.strip() for k in keys.split(",") if k.strip()], t_from, t_to)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"case": case, "title": CASES[case]["title"], "note": CASES[case]["note"], **found, "check": run.check}


@app.get("/api/sst-tests/{case}")
def get_sst_test(case: str, keys: str = "", since: int = Query(default=0, ge=0)) -> dict[str, Any]:
    """Recorded signals of a case, from record number `since`, as far as it has been computed."""
    if case not in CASES:
        raise HTTPException(404, f"Unknown SST test '{case}'")
    found = tests.columns(case, [k for k in keys.split(",") if k], since)
    if found is None:
        raise HTTPException(404, f"The SST test '{case}' has not been run yet")
    return found


@app.post("/api/sst-tests")
async def command_sst_tests(command: SstTestCommand) -> dict[str, Any]:
    """Run test cases, or play a recorded one through the AI data center twin."""
    if command.action in ("run", "play") and not isinstance(sim, AiDatacenter):
        raise HTTPException(409, "Open the AI data center first: the SST tests are shown there")
    try:
        if command.action == "run":
            tests.start(command.cases if command.cases is not None else list(CASES))
            plant_tests.leave()
        elif command.action == "play":
            tests.play(command.case or "")
            plant_tests.leave()
        elif command.action == "speed":
            tests.set_speed(command.speed or 0)
        elif command.action == "seek":
            tests.seek(command.t if command.t is not None else 0.0)
        elif command.action == "leave":
            tests.leave()
        else:
            tests.stop()
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True, "playing": tests.current, **tests.progress()}


class SystemTestCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["run", "play", "speed", "leave", "stop"]
    cases: list[str] | None = None  # for run; all when left out
    case: str | None = None  # for play
    speed: float | None = None  # times real speed


@app.get("/api/system-tests")
def get_system_tests() -> dict[str, Any]:
    """The test cases of the whole data center with their latest results."""
    return plant_tests.overview()


@app.get("/api/system-tests/{case}")
def get_system_test(case: str) -> dict[str, Any]:
    """The recorded curves, alarms and checks of one case."""
    if not (found := plant_tests.result(case)):
        raise HTTPException(404, f"There is no result of '{case}'")
    return found


@app.post("/api/system-tests")
async def command_system_tests(command: SystemTestCommand) -> dict[str, Any]:
    """Compute cases in the background, or play one in place of the live data center."""
    if command.action == "play" and not isinstance(sim, AiDatacenter):
        raise HTTPException(409, "Open the AI data center first: the system tests are shown there")
    try:
        if command.action == "run":
            plant_tests.start(command.cases if command.cases is not None else list(SYSTEM_CASES))
        elif command.action == "play":
            plant_tests.play(command.case or "")
            tests.leave()
        elif command.action == "speed":
            plant_tests.set_speed(command.speed or 0)
        elif command.action == "leave":
            plant_tests.leave()
        else:
            plant_tests.stop()
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True, "playing": plant_tests.played, **plant_tests.progress()}


@app.get("/api/state")
def get_state() -> dict[str, Any]:
    return sim.last_frame


AGENT_HEADER = "x-forgeworld-actor"  # set to "agent" by the tool server, which a model cannot change


@contextmanager
def _recorded_action(request: Request | None, action: str, asked: dict[str, Any] | None = None) -> Iterator[str]:
    """Keeps a command and how it ended in the action log. Gives who it came from: an agent, or a person, whose Studio
    sends its commands without a request of their own, over the telemetry connection."""
    by = "agent" if request and request.headers.get(AGENT_HEADER) == "agent" else "person"
    try:
        yield by
    except limits.Refused as exc:
        action_log.add("refused", by, action, asked=asked, detail=str(exc), world=sim.name)
        raise HTTPException(403, str(exc)) from exc
    except HTTPException as exc:
        action_log.add("failed", by, action, asked=asked, detail=str(exc.detail), world=sim.name)
        raise
    except ValueError as exc:
        action_log.add("failed", by, action, asked=asked, detail=str(exc), world=sim.name)
        raise HTTPException(409, str(exc)) from exc
    action_log.add("command", by, action, asked=asked, world=sim.name)


@app.post("/api/controls")
async def set_controls(patch: ControlsPatch, request: Request = None) -> dict[str, Any]:
    asked = patch.model_dump(exclude_none=True)
    with _recorded_action(request, "controls", asked) as by:
        bound = by == "agent" and isinstance(sim, AiDatacenter)
        if bound:
            agent_pace.check()
            limits.check(sim, asked)
        updated = sim.update_controls(asked)
        if bound:
            agent_pace.count()
    return {"ok": True, "controls": updated}


@app.get("/api/jobs")
def get_jobs() -> dict[str, Any]:
    """The compute jobs, also while the scheduler is off and they stand still."""
    plant = _datacenter()
    mode, report = plant.controls["scheduler"], plant.jobs.report()
    if mode != "off":
        return {"scheduler": mode, **report}
    # They have rows but do not run, so a speed would mislead.
    placed = [{k: v for k, v in j.items() if k != "speed_pct"} | {"state": "not running"} for j in report["running"]]
    return {"scheduler": "off", "note": "No job runs, as the scheduler is off: all rows follow the load profile. Jobs start with the modes priority or budget.",
            "jobs_on_rows": placed, "waiting": report["waiting"], "ended": report["ended"]}


@app.post("/api/jobs")
async def submit_job(job: JobRequest, request: Request = None) -> dict[str, Any]:
    asked = job.model_dump()
    with _recorded_action(request, "submit_job", asked) as by:
        if by == "agent":
            agent_pace.check()
        added = _datacenter().submit_job(**asked)
        if by == "agent":
            agent_pace.count()
    free = [len(w.free_rows()) for w in _datacenter().jobs.works]
    return {"ok": True, "job": added, "scheduler": _datacenter().controls["scheduler"], "free_rows_on_sst_1_to_3": free,
            "starts": "within seconds" if max(free) >= job.rows else f"when {job.rows} rows of one SST are free: a job there has to finish or be cancelled"}


@app.post("/api/jobs/{number}/cancel")
async def cancel_job(number: int, request: Request = None) -> dict[str, Any]:
    with _recorded_action(request, "cancel_job", {"job": number}) as by:
        plant = _datacenter()
        if by == "agent":
            agent_pace.check()
            limits.check_cancel(plant.jobs.find(number))
        gone = plant.cancel_job(number)
        if by == "agent":
            agent_pace.count()
    return {"ok": True, "job": gone}


@app.get("/api/agent-limits")
def get_agent_limits() -> dict[str, Any]:
    """What an agent may never do, whoever approves it."""
    return {"limits": limits.TEXT, "about": "Checked where the command arrives, for agents only. They cannot be changed from the chat or the Studio."}


class ActionEntry(BaseModel):
    """A line from the agent service: what a model proposed, what the person decided, how it ended."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["proposed", "approved", "declined", "stopped", "done", "failed"]
    action: str = Field(min_length=1, max_length=80)
    id: str | None = Field(default=None, pattern="^[0-9a-f]{12}$")
    asked: dict[str, Any] | None = None
    specialist: str | None = Field(default=None, max_length=60)
    model: str | None = Field(default=None, max_length=120)
    question: str | None = Field(default=None, max_length=8000)
    detail: str | None = Field(default=None, max_length=8000)


@app.post("/api/action-log")
def add_to_action_log(entry: ActionEntry) -> dict[str, Any]:
    return {"ok": True, "id": action_log.add(by="agent", **entry.model_dump())}


@app.get("/api/action-log")
def get_action_log(count: int = Query(default=50, ge=1, le=500), by: Literal["agent", "person"] | None = None) -> dict[str, Any]:
    """The last actions of agents and people, newest first."""
    return {"actions": action_log.latest(count, by), "intact": action_log.intact()}


@app.post("/api/disturbance")
async def trigger_disturbance(req: DisturbanceRequest, request: Request = None) -> dict[str, Any]:
    with _recorded_action(request, "disturbance", req.model_dump(exclude_none=True)):
        try:
            res = sim.inject_disturbance(delta_mm=req.delta_mm, equipment_id=req.equipment_id, **({"kind": req.kind} if req.kind else {}))
        except (ValueError, TypeError) as exc:
            raise HTTPException(404, str(exc)) from exc
    return {"ok": True, **res}


@app.post("/api/faults/clear")
async def clear_faults(request: Request = None) -> dict[str, Any]:
    with _recorded_action(request, "clear_faults"):
        sim.clear_faults()
    return {"ok": True}


@app.post("/api/reset")
async def reset_sim(request: Request = None) -> dict[str, Any]:
    with _recorded_action(request, "reset"):
        return {"ok": True, "state": sim.reset()}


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
            fields = {k: msg[k] for k in ("delta_mm", "equipment_id", "kind") if k in msg}
            await trigger_disturbance(DisturbanceRequest.model_validate(fields))
        elif msg.get("type") == "submit_job":
            await submit_job(JobRequest.model_validate({k: v for k, v in msg.items() if k != "type"}))
        elif msg.get("type") == "cancel_job":
            await cancel_job(int(msg.get("id", 0)))
        elif msg.get("type") == "clear_faults":
            await clear_faults()
        elif msg.get("type") == "select_world":
            await select_world(str(msg.get("world_id")))
        elif msg.get("type") == "sst_test":
            await command_sst_tests(SstTestCommand.model_validate({k: v for k, v in msg.items() if k != "type"}))
        elif msg.get("type") == "system_test":
            await command_system_tests(SystemTestCommand.model_validate({k: v for k, v in msg.items() if k != "type"}))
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
