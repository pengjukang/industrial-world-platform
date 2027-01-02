# ForgeWorld — Agentic 3D Industrial World & Digital Twin Platform

An agent-native platform for authoring, simulating, visualizing, and rendering industrial 3D factories and multi-building plant worlds using **Blender**, **Three.js (React Three Fiber)**, **Python FastAPI**, and **Model Context Protocol (MCP)**.

## Architecture

| Component | Path | Role |
|---|---|---|
| **World Graph Schema** | `packages/world-schema` | Zod/TS schema (Campus → Bays → Equipment → Ports → Flows → Telemetry), AABB collision & passline validators, process-line auto-layout, CSV & 2D floorplan importers |
| **World MCP & Live Hub** | `packages/world-mcp` | 12-tool MCP server + live HTTP/WebSocket sync hub (`ws://127.0.0.1:4100`) |
| **Blender Asset Pipeline MCP** | `mcp-servers/asset-pipeline-mcp` | Headless Blender `bpy` parametric generators, CAD-to-GLB import, `gltf-transform` optimization, Cycles preview rendering |
| **Simulation Bridge** | `services/sim-bridge` | FastAPI + WebSocket 10 Hz physics/telemetry bus (`ws://127.0.0.1:4200/ws/telemetry`) with pluggable `SimulationAdapter` |
| **Hot Strip Mill Twin** | `services/hsm-twin` | The mill HMI and its process models, connected to the 3D factory (see below) |
| **Simulation MCP** | `mcp-servers/sim-mcp` | Agent tools to read telemetry, alarms and finished coils, tune setpoints, and inject disturbances/faults |
| **Viewer MCP (Visual QA)** | `mcp-servers/viewer-mcp` | Remote camera control, overlay toggling, and live viewport PNG screenshot capture |
| **Studio Agent** | `services/agent` | The chat in the Studio: Claude or a local LM Studio model, using the world, simulation and viewer tools (`ws://127.0.0.1:4300`) |
| **Gateway** | `services/gateway` | The only entrance for other machines: Tailscale login, with separate rights to view and to operate |
| **3D Co-Design Studio** | `apps/studio` | React Three Fiber 3D editor & live SCADA dashboard (`http://localhost:5174`) |

## Quick Start

You need [Node.js](https://nodejs.org) 22.18 or newer and [uv](https://docs.astral.sh/uv/). Making 3D models and renders also needs Blender 4 and the `gltf-transform` command line tool.

```bash
# Once, in the project folder (also builds the hub and the world MCP server)
npm install

# Terminal 1 — World State Hub (ws://127.0.0.1:4100)
npm run dev:hub

# Terminal 2 — Python Live Simulation Bridge (ws://127.0.0.1:4200)
npm run dev:sim

# Terminal 3 — 3D Co-Design Studio (http://localhost:5174)
npm run dev:studio

# Terminal 4 — Agent chat (optional)
npm run dev:agent
```

Run all tests with `npm test`.

## Run It Permanently with Docker

For everyday use on one Linux machine, [Docker](https://docs.docker.com/engine/install/) with Compose is all you need besides npm:

```bash
npm start       # build and start everything, then open http://localhost:5174
npm stop        # stop everything
docker compose logs --follow   # see what the services report
```

- The services come back by themselves after a crash or a reboot, until you run `npm stop`. Docker itself must start with the machine (`systemctl is-enabled docker`).
- Run `npm start` again after changing the code or the HMI. The mill continues where it was, unless the HMI or `publisher.js` changed.
- Worlds, 3D models, screenshots and the coil history stay in this folder, so agents and the Studio keep using the same files.
- It opens the world `es_hsm_v31`. For another one: `FORGEWORLD_START_WORLD=tcm5_plant npm start`.
- Stop the `npm run dev:...` terminals first; both use the same ports.
- It can be reached from this machine only, because the services have no login. For other machines, see below.

## Backup

GitHub holds the code. The coil history, mill state, work orders, plant settings, access list and uploaded models exist only on the machine that runs ForgeWorld. To copy them, and the plant layouts, every day:

```bash
scripts/backup.py schedule my-pc
```

`my-pc` is a computer of yours in Tailscale (`tailscale file cp --targets` lists them). It gets each copy through Tailscale's file sharing, on Windows normally in Downloads. Without a name, copies stay on this machine only, which does not help when its disk fails.

| Command | What it does |
|---|---|
| `scripts/backup.py status` | When the last copy was made and sent, and any problem |
| `scripts/backup.py now` | Make and send a copy now |
| `scripts/backup.py restore [FILE]` | Put a copy back, the newest unless you name one. The services stop for a moment, and what is there now is saved first |
| `scripts/backup.py unpack DIR [FILE]` | Unpack a copy into an empty folder, to look at it |
| `scripts/backup.py unschedule` | Stop the daily copies |

- A copy is due every day from noon. A missed one is made within the hour after the machine is on again, and sending is repeated every hour until it works. After 3 days without success a desktop notification appears.
- The last 30 copies stay in `~/forgeworld-backups`. Old ones on the other computer are yours to delete.
- The plant password, the Claude API key and the private key of the plant connection are never copied. On a new machine, set those up again. The copies do contain login names and the plant's address, so keep them out of shared folders.
- A new kind of data file is only saved once it is listed in `scripts/backup.py`.

To move to a new machine: install ForgeWorld, copy the newest file there, run `scripts/backup.py restore FILE`, then `npm start`.

## Using the Studio from other machines

[Tailscale](https://tailscale.com) provides HTTPS and the login, and `services/gateway` decides what each person may do. The other services keep accepting this machine only. Nobody gets in until you have done all of this:

1. Copy `services/gateway/access.example.json` to `services/gateway/data/access.json`. That folder is not in git, because the repository is public. `host` is this machine's full Tailscale name (`tailscale status --json | jq -r .Self.DNSName`, without the dot at the end). `operators` and `viewers` are the login names people use for Tailscale.
2. In the Tailscale admin page, under DNS, turn on MagicDNS and HTTPS certificates. This writes the name of this machine into a public list of certificates.
3. Run `npm start`, then open the entrance:

```bash
sudo tailscale serve --bg --https=443 http://127.0.0.1:4400
```

People then open `https://<host>` on a computer with Tailscale. To close the entrance again:

```bash
sudo tailscale serve --https=443 off
```

| | View | Operate |
|---|---|---|
| 3D view, live values, alarms, coil quality | yes | yes |
| Layout, model and drawing imports, exports | no | yes |
| Pause, speed, AGC, faults, mill HMI | no | yes |
| Switching the world, or between simulation and plant | no | yes |
| Agent chat | no | yes |

- Changes to `access.json` work within a few seconds, also for pages that are open. With a mistake in the file nobody gets in; `docker compose logs gateway` says why.
- Viewers can download what the 3D view shows, which includes uploaded models and floor drawings.
- An HMI opened on another machine runs the mill on that machine while it is open, as on this one.
- Never use `tailscale funnel`: it would open the page to the whole internet. The gateway refuses such visitors.

**On a phone.** A phone gets its own layout, upright or sideways, with four screens: 3D view, Live, Alarms and Coils. It is only for looking, also for operators: there are no controls, and it follows the world and source chosen on a computer. Tap a machine to see its values. When no values arrive for 6 seconds it says "Not connected" and tries again. Tablets get the normal Studio.

## Importing CAD models

**Import 3D Model** in the toolbar takes STEP (`.step`, `.stp`), IGES (`.iges`, `.igs`) and GLB files of up to 200 MB. Add the model as a new machine, or use it for the selected one. Undo takes it out of the world again.

- Units are read from the CAD file, and assemblies and colours are kept. The model is centred and put on the floor. If it lies on its side, import it again with **Y** as the up direction. GLB files are used as they are.
- A new machine gets the size of its model. An existing machine keeps its own size, which collision checks use.
- Small files take a few seconds. A 20 MB test file took about two minutes; a conversion stops after four, so simplify very detailed models in your CAD program first.
- An assembly must be one file. Native formats such as SolidWorks or Inventor need a STEP export first. STL, OBJ and FBX go through the `forgeworld-assets` agent tools.
- Models are saved in `assets/uploads`. Git ignores that folder, because CAD files may belong to a supplier; back it up yourself. Without the model, a machine shows its built-in shape. To share a model with the project, move it to `assets/models` and use `/models/<name>.glb` in the world file.

The conversion uses [occt-import-js](https://github.com/kovacsv/occt-import-js) (Open CASCADE, LGPL 2.1) and runs on this machine.

## Floor drawings

**Import DXF** in the **Floor Drawing** card shows a 2D layout drawing on the floor, so you can place machines on it. DWG files must be saved as DXF (ASCII) first.

- The size comes from the units in the file. If the size shown after the import is wrong, or the file names no units, choose them and import it again.
- The middle of the drawing starts at the middle of the plant. To line it up, click **Align**, then a point on the drawing, then the place where that point belongs. **Plan View** is the easiest view for this. You can also type the position and turn it.
- Layers that are off or frozen are not shown. To hide something, turn its layer off in your CAD program before saving. Hatches, images and external references are left out, and the card names what it could not show.
- Text uses a plain font without Chinese characters; those appear as empty boxes. A drawing with more than 3 million lines loses its text first, and is refused if that is not enough.
- The drawing's position is saved with the plant and can be undone. The lines are kept in `assets/uploads`, like CAD models. A replaced drawing keeps the position of its middle, so check it again when the outline has changed.
- The drawing is not part of **Export 3D Plant**.

## Exporting the plant

**Export 3D Plant** in the toolbar saves everything in the 3D view as one GLB file, for Blender and other programs that read glTF 2.0. It is a still copy of this moment: buildings, machines, imported models, and the steel and water in the mill. Machines keep their names, and sizes are in metres.

Labels, status lights, selection boxes, the floor grid, the floor drawing and the heat colours of the Thermal and Tension views are left out. Lights are too, so add your own. The file cannot be loaded back as a plant; **Export World JSON** saves the layout itself.

## Agent in the Studio

**Agent** in the toolbar opens a chat beside the 3D view. Ask about the plant ("How good was the thickness of the last coils?") or ask for a change ("Move the coil box 2 m downstream"). It uses the same tools as other agents, except the Blender ones.

It reads data and moves the camera by itself. Anything that changes the layout or the mill waits until you press **Allow**; the panel shows every value first. The Studio's Undo does not cover these changes, so ask the agent to put something back.

Answers can hold tables, LaTeX equations, diagrams and charts in Mermaid, and SVG drawings; ask for one when you want it. A button on each drawing shows it larger. Drawings are shown as pictures, so they can neither run scripts nor load anything.

Pick a model in the panel. Switching starts a new conversation, so what you told a local model is not sent to Claude.

**LM Studio** is free, and nothing leaves this machine. Start its server and load a model that supports tools, with a context length of at least 16384 (32768 is better):

```bash
lms server start
lms load google/gemma-4-26b-a4b --context-length 32768 --parallel 1
```

Only loaded models appear in the panel. Small local models make more mistakes than Claude, so read what you approve.

**Claude** (Opus 5.6) needs an API key from the [Claude Console](https://platform.claude.com/keys/api-keys), which is billed separately from a claude.ai subscription. This asks for the key without showing it, and saves it where only you can read it; git ignores the folder:

```bash
mkdir -p -m 700 services/agent/data && (umask 077; read -rsp 'Claude API key: ' key; printf %s "$key" > services/agent/data/claude_api_key)
```

- Your questions and the plant data and pictures needed to answer them go to Anthropic, which keeps them for 30 days.
- The service stops asking Claude after $2 a day. It checks before each step, so the last step can go slightly over. Change it with `FORGEWORLD_AGENT_DAILY_USD=5 npm start`. It counts with the price list in `services/agent/src/spend.ts`; the Console shows what you are really billed and has a limit of its own.
- If a safety check declines a request, another Claude model answers it.

## Hot Strip Mill Digital Twin

Open the world `es_hsm_v31` in the Studio. The 3D factory then follows the process models of the mill HMI, `services/hsm-twin/hmi/hot_strip_mill_sim_v3_MVP11.html`. That copy differs from the original in four places. Its roll force alarm compared MN with a limit in kN and could never go off; it now checks each rolling stand against its own limit. The strip also used to leave F7 completely before cooling began; now its head is cooled and coiled while the rest is still being rolled, at the speed F7 sets. Finally, cooling used to be calculated once, for the strip head; now every 2 m of strip is cooled by the water flowing when it passes, and the coiling temperature feedback uses gentler gains, because the original ones swing the temperature by ±50 °C once they really act on the strip. The fourth is thickness, described below. Slab positions, roughing passes, the strip through F1–F7, inter-stand sprays, laminar cooling, temperatures, forces and the coil diameter all come from those models. It is a twin of the simulation; no real plant is connected.

**Thickness.** In the original, strip thickness was the target plus random noise. Now each stand's exit thickness is its roll gap plus roll eccentricity plus rolling force divided by stand stiffness, and it travels to the next stand with the strip. Gaps are set from the schedule's forces; AGC then moves them, using the force at each stand, the thickness coming from the previous stand, and a gauge 2.5 m after F7. Hardness and temperature disturbances therefore show at F7 when AGC is off. A thickness disturbance shows mostly at F1, because each stand removes most of it. Stiffness comes from the HMI. These values are assumptions, not plant data: natural force variation (skid marks ±2 %, drift ±1 %, prediction error up to ±3 % per coil), AGC's stiffness error (3 %), gap response (0.1 s) and gauge reaction (1.5 s). They are listed at the top of `FM_GaugeModel`. Work roll eccentricity and the speed dip when strip enters a stand are left out. On strip thinner than about 1.5 mm the F7 gap can be negative: the rolls are pressed together before the strip arrives.

**Eccentricity and tension.** The backup rolls are slightly off-centre (±6 µm each), so the real gap moves as they turn. AGC cannot see that: it takes the higher force for thicker strip and makes the error about 30 % larger, as in real mills. Tension between two stands follows from the difference between the strip speed drawn in and delivered. The looper gives way (0.03 m/s per MPa), the strip slips a little in the rolls (0.05 % per MPa), and looper control trims the speed of the stands before it. Tension lowers the rolling force, by about 6 % at F7. In the original, both were random numbers without any effect on thickness. The tension setpoints are the HMI's; the other values are assumptions, also in `FM_GaugeModel`. The last loops swing for about two seconds when the thicker strip head (the HMI's Flying Gauge Change) has passed F7.

- **Mill HMI** in the toolbar opens the HMI beside the 3D factory. It takes over the running process, so both show the same slab. You can also open it on its own at `http://127.0.0.1:4200/hmi`.
- **Coil Quality** in the toolbar shows thickness, F7 exit temperature and coiling temperature from head to tail of each finished coil, and compares two coils. The limits are the ones the HMI grades coils by. The latest 200 coils are kept in `services/sim-bridge/data/coils.jsonl`, which is not in git; stop the simulation and delete the file to start over.
- The same panel exports data. **Print report** opens the print window with a one-page report of the coil shown; pick "Save as PDF" there to keep it as a file. **Readings (CSV)** holds that coil from head to tail, and **All coils (CSV)** holds one line for each coil in the history. CSV times are in UTC, and the decimal sign is a point.
- When no HMI is open, a background copy keeps the process running. It uses the HMI's default setup and starts when the first slab leaves the furnace.
- A restart continues the process, strip in the mill included. The state is saved every 10 seconds, after every coil and at an orderly stop, in `services/sim-bridge/data/mill_state.json`; time does not pass while the simulation is stopped. The state includes the models' constants, so a changed HMI or `publisher.js` starts a new campaign, and HMI windows that are still open reload themselves. To start over yourself, use Reset in the HMI, or stop the simulation and delete the file.
- To roll another product, press Reset in the HMI, then calculate and apply a schedule in its Setup tab and press Start.
- To use a newer HMI version, replace the file in `services/hsm-twin/hmi`, carry over these changes if it lacks them (`git log services/hsm-twin/hmi` shows them), and run `npm test`. `publisher.js` reads the HMI's modules by name, so renamed fields need an update there.

How the data flows: `publisher.js` runs inside the HMI page and sends a snapshot 10 times a second to `/ws/source`; `services/sim-bridge/twin.py` turns it into telemetry for each machine; `apps/studio/src/scene/MillProcess3D.tsx` draws it.

### Live plant data (OPC UA)

The Studio can show the real mill instead of the simulation. The connection only reads: it has no code to write a value or call a command, and in Plant view the controls are gone and refused. The simulation keeps running.

1. Copy `services/sim-bridge/plant.example.json` to `services/sim-bridge/data/plant.json`. That folder is not in git, because the repository is public.
2. Set `endpoint`, and for each tag the `node` (its address on your server), the `unit` the plant uses and, if needed, a `scale`. Leave `node` empty for signals the plant does not have. A value is multiplied by `scale` and then converted from `unit`; accepted are °C, K, °F; MN, kN, N, t; m/s, m/min, mm/s; mm, m, µm; MW, kW, W; MPa, N/mm2, kPa; deg, rad.
3. Correct `geometry` (slab length, distance between stands, length of the cooling line). It is only used to estimate where the strip is.
4. Choose **Plant** at the top of the Studio. After changing the file, click **Plant** again. The choice applies to every open Studio and survives a restart.

Addresses with `nsu=<namespace>;s=...` instead of `ns=2;s=...` stay right when the server renumbers its namespaces.

**Login and encryption.** Set `security` to `Basic256Sha256` and `user` to the user name, and write the password in the file `services/sim-bridge/data/plant_password`. A login is refused without encryption. The plant must trust the certificate `data/plant_client.der`, which is made at the first attempt. The server's own certificate is remembered at the first successful connection, and a different one is refused later. Use an account that can only read, and connect to a plant data server rather than to a PLC, with the agreement of whoever runs the control network.

**What is shown.** Missing or bad signals stay empty and are listed in the Studio; nothing is filled in from the simulation. After 3 seconds without data the view says so, and it reconnects by itself. Two things are not measured:

- The position of the strip and the bar is estimated from the "metal in" signals and the speeds. It can be off by some metres between two stands and on the cooling line. The size of the coil in the coilbox is a rough estimate from the slab size.
- The thickness between F1 and F6 is calculated from the thickness after F7 and the roll speeds, without forward slip.

Temperatures between the stands and cooling banks, the slabs in the furnace, coil counts and coil weights are not available for the real plant. The alarm limits in the world file are for the simulated mill, so they are not applied to it.

**Coil history.** While Plant is chosen, **Coil Quality** records each coil from the plant's signals, with the same charts, reports and CSV files as for the simulation. Nothing is recorded in Simulation view.

- It needs `f7.metal_in`, `f7.speed` and `coiler.coiling`. The other signals may be missing; their values stay empty, and a coil without all three measurements and targets is not called Good.
- A coil is recorded when its strip was followed from its head at F7 to the end of coiling. The strips in the line are lost when you switch to Plant, restart, or receive no data for 3 seconds.
- Places along the strip and the length are worked out from the speed at F7 and at the coiler. The distance from F7 to the gauge and from the pyrometer to the coiler is not taken into account, so readings can sit some metres off (4 to 8 m in a test with the simulated mill). The first and last metres are the least certain.
- Readings are averaged over 2 m or more, depending on `interval_ms` and the strip speed: 6 to 8 m at 10 m/s and 500 ms. Shorter faults can be missed. This is not a replacement for the plant's own quality system.
- Coils are graded by the mill HMI's limits until you add the plant's own to `plant.json`: `"coil_limits": {"thickness_mm": {"marginal": 0.02, "reject": 0.05}, "fdt_c": {"marginal": 15, "reject": 25}, "ct_c": {"marginal": 20, "reject": 35}}`. New limits apply to coils recorded after that.
- The latest 200 coils are kept in `data/plant_coils.jsonl`. Coils from the simulated PLC below go to `data/simulated_plc_coils.jsonl` instead and are labelled as such everywhere.

**Trying it without a plant.** `uv --directory services/sim-bridge run python plc_sim.py` starts a simulated PLC with a mill of its own, at the addresses in the example file. The first slab takes a few minutes to heat. In this simulated mill F7 reports the strip gone about 5 seconds before its tail has really passed, so the tail on the cooling line is shown too far ahead there.

The TCM-5 plant still uses demo formulas (`services/sim-bridge/adapter.py`).

## AI Data Center Power System

The world `ai_datacenter` shows the power path of a 26 MW AI data center: a 35 kV yard and switchgear, and three equal power blocks. Each block has a complete 9.72 MW solid-state transformer (SST; three-phase 35 kV input, 72 modules, 24 in series for each phase), its own 800 V DC bus and switchgear, a 2.5 MW battery (417 kWh), and a hall with 64 racks in 4 rows and 8 coolant distribution units (CDUs). Together that is 29 MW of SSTs, 7.5 MW of batteries and 192 racks. Choose it in the world menu. The simulation then switches for everyone who is connected; the mill keeps running in the background.

- **Live power flow:** marks run along every cable while power flows, and turn round when the battery charges. The side panel, the bar below and the phone show power, voltages, losses, battery charge and coolant temperatures. The lights of the racks follow their power.
- **Things to try:** training swings on or off, rack load, battery charging or discharging, opening any of the 19 breakers, *Lose the grid*, and faults to practise on. The side panel shows the whole plant or one SST. Without the grid each battery carries its 800 V bus and the racks are cut back to what it can supply, for about 4 minutes. Once the grid is back, the SSTs restart in 5 s. Losing one SST affects its own four rows only.
- **The model** (`services/sim-bridge/datacenter.py`) is a simple one, made to run live. Its losses, junction temperature, bus voltage swings and load shedding were fitted to the switched C model of the SST in PINN_SST_ISOP_improved (commit `8992de7`; checked again with `1bcdafe`, which changed only what follows a grid loss: on battery the bus now returns to 800 V); `test_datacenter.py` compares one SST with that model's results at a grid short-circuit ratio of 10. The plant runs three of them.
- **Assumed, not from a real site:** the layout and all sizes, three separate 800 V buses without a tie, 130 kW per rack, 0.5 MW for cooling and controls, the shape of the training swings, the grid strength, the coolant flow (1000 L/min per CDU) and temperatures, the 5 s restart, and the alarm limits.
- **System tests:** *System Tests* has three parts, and runs one test, one part, or all 65. Every test has limits, measured results and charts, and can be played in the 3D view.
  - *SST*: the 42 cases of the SST dashboard, below.
  - *Battery converter*: 6 electrical cases on the same SST model (`services/sst-bench/converter_cases.py`): support in load steps, turning from discharging to charging, taking over after a grid loss, the power limit, losing the converter. 4 cases of minutes on the live data center's model: a module fault, lost cooling, a weak cell, charging. The switching and the fast inner current loop of the converter are not modelled.
  - *Whole data center* (`services/sim-bridge/plant_tests.py`): cases on a copy of the live data center: training load, load steps, grid loss, an outage until the batteries are empty, losing one SST, a battery or a row, cooling faults, energy management, two faults at once. They are played at 1, 2 or 5 times real speed.
  - *Job scheduler*: 5 cases: the training swings shifted against each other, and four of the faults again with the scheduler's power budget.
  - The limits of the 800 V bus (700 to 900 V) are the dashboard's own for an opening grid breaker. The simple model falls to about 676 V when a fully loaded SST loses the grid, the switched C model to 687 V, so these cases fail for now: that is a finding, not a fault of the test.
- **SST test cases:** the part *SST* lists the 42 cases of the SST dashboard in PINN_SST_ISOP_improved (commit `1bcdafe`): load steps, sags, weak grid, islanding, earth faults, DC short circuits, module bypass, protection and more. *Run* computes a case and plays it in the 3D view at 1/50 of real speed (1/20 to 1/500 can be chosen), with sparks and a red pulse where the fault is, breakers opening, flows stopping and each of the 72 modules coloured by its link voltage. The panel shows the charts, the result of every check and a map of the modules; click a chart to go to that moment. Results and curves are kept in `services/sim-bridge/data/sst_tests`.
- **A test case is not the live data center.** It is computed by the dashboard's own averaged model of a 50 Hz, 9.3 MW transformer, while the live model is 60 Hz and 9.72 MW for each SST. A banner says so, and the live values wait for everyone. They return 15 s after the end of the case, or at once with *Back to live values*. They are played on SST 1, and the other two stand still meanwhile. One case takes half a minute to a few minutes, all of them about ten minutes with 4 at a time (`FORGEWORLD_SST_JOBS`).
- **Left out of the test cases:** the dashboard's switched model, which needs a C compiler, and its buttons for disturbing a running case. All 42 cases give the same verdicts as the dashboard's own recordings; newer NumPy rounding changes a few measured values slightly (for example 868 V instead of 863 V). See [`services/sst-bench`](./services/sst-bench/README.md).
- **Energy management:** the batteries can be set by hand, smooth the training swings, hold the grid power below a limit, or keep a reserve for an outage. Smoothing lowers the swing of the grid power at full load from about 15 MW to 4.5 MW.
- **Battery converters, BMS and CDUs** (`components.py`): each battery has a DC/DC converter with four power modules and two containers of LFP cells watched by a battery management system (BMS); each CDU has a pump that speeds up against a clogging strainer. Six faults can be caused here, and a seventh in the SSTs, whose semiconductors can be cooled badly: a converter module off, bad converter cooling, a weak cell, lost battery cooling, a stopped pump, a clogging strainer. They show in the measurements first and then cost battery power or computing. All ratings and limits are typical assumptions, and the battery does not age.
- **Work orders:** the agent, or anyone through the tools, can write maintenance work orders. They are listed in the side panel and kept in `services/sim-bridge/data/work_orders.json`.
- **Not in the live model:** differences between the modules of a phase, the temperature of the SST's transformers, harmonics, reactive power and battery wear.

### Agents for the microgrid

In the AI data center, the Studio's agent coordinates ten specialists. They share the one model and answer in turn; the chat shows which one is at work. Every change still waits for **Allow**.

The **Team** tab of the agent panel shows all of them: what each does, who is working or waiting for you, and every task and report that was passed on in this chat. Choose a specialist there to ask it directly. They talk to the main agent only, not to each other, and they do nothing between your questions.

| Specialist | For example |
|---|---|
| Condition monitoring | "Is anything abnormal?" "How are the battery cells?" "Which harmonics are in the grid current in case H03?" |
| Health and lifetime | "How do the training swings wear the SiC modules?" |
| Energy management | "Lower the grid peak with the battery." "What happens if we lose the grid now?" |
| Root cause analysis | "Run the DC short circuit at full load and explain it." |
| Service and maintenance | "What should maintenance look at? Write a work order." |
| Design and controls | "How does the SST shed load?" "Why does the code trip at 1750 V, and where is that limit set?" |
| Stability | "Sweep the frequencies at the 35 kV connection and show the margins and plots." "How weak may the grid get?" |
| Optimization | "Has anything drifted?" "Can the SST controller gains be tuned better?" |
| Fault detector and training | "What does the fault detector see now?" "Train the live fault detector again." |

What they work with, and how far it goes:

- **Signals** (`signals.py`): FFT with harmonics and THD, and wavelets that date sudden changes. Limits: 1000 Hz in the test cases, 5 Hz live. Switching at 5 and 20 kHz is not in the models.
- **Condition of converters, BMS and CDUs** (`condition.py`): finds the cause from quantities the load does not change, such as the resistance of the worst cell, kelvin per kW of loss, or the strainer's pressure drop at the same flow. It uses measured values only, not the list of faults that were caused.
- **Specifications and control code** (`mcp-servers/sim-mcp/library.py`): searches the SST's design, hardware and controls specifications and its control code in C and Python, reads sections and functions with line numbers, and traces where a signal is set and used. It reads and explains code, and proposes changes; it cannot change or run it. Most of the specifications describe a 13.8 kV delta SST, and the agent is told to keep its numbers apart from the 35 kV SST shown here.
- **Lifing** (`lifing.py`): rainflow counting of the junction temperature with the power cycling equation of Semikron Danfoss AN 21-001, and film capacitor life after Wang and Blaabjerg (2014). These are typical published curves, not those of the parts. The result compares ways of operating; it is not a failure date.
- **Parameter estimation** (`parameters.py`): loss curve, junction temperature, grid resistance and battery capacity by least squares, each with the error of the method. For a test case it shows what the SST's own controller measured online: grid strength (SCR), reactor, link capacitance, and resistance and resonance of the 72 transformers with their ageing alarms. The live model has no such estimators; its grid strength of 10 is assumed.
- **Plots** (`plots.py`): ask for any recorded data as a plot: live signals of the plant, of each SST or of a single machine, signals of one or several SST test cases, finished coils of the mill, over time or as a spectrum. The simulation draws them from the recorded values, so the model cannot change a curve; each unit gets its own panel.
- **Wideband stability** (`stability.py`, `services/sst-bench/sweep.py`): on request, recorders at the 35 kV connection and the 800 V bus of the full SST model and a frequency sweep from 2 Hz to 5 kHz. It gives the SST's admittance in the dq frame, the Middlebrook ratio, Nyquist curves, gain and phase margins, and the grid strength below which instability is expected; the chat shows the plots. A sweep takes two to three minutes and changes nothing. Checked against time simulation: sweeps at short-circuit ratios of 10 and 2.5 both put the limit at 1.7; over time the swing dies out at 1.8 and stays at 1.5 (engine `f2dd5cc`; with `1bcdafe` the sweeps give 1.8 to 1.9). The SST's damping branch at the 35 kV connection is included. It is a small-signal result of the averaged 50 Hz model, with equal SSTs and a grid without cable capacitance or other plants.
- **Control tuning** (`tuning.py`): searches five gains of the SST controller, two of its PLL, or three of the battery's DC/DC converter (droop, response time, and how fast the SST takes the load back), on the full SST model, on a strong and a weak grid, and checks the best on two plants with other tolerances. It only proposes; nothing is changed. The search runs in the background for ten minutes to half an hour; the agent says how far it is, and you ask again later. With engine `f2dd5cc` it found gains that score about 8 % better than the design; all 42 test cases pass with them, and the stability margins at short-circuit ratios of 2.5 and 10 stay about the same. They are not used in the model. It can also search the PLL, by the stability margins on a weak grid: 1.5 times the damping raises the gain margin at a short-circuit ratio of 2.5 from 2.8 to 4.3 dB with engine `1bcdafe`. All 42 cases passed with it on engine `f2dd5cc`; run them again before using it. More damping gave more margin there, but a battery short circuit then shed load. For the DC/DC converter it keeps the design: the best combination was 11 % better on the nominal plant but had more ripple on a weak grid with reactor and capacitor 15 % high.
- **Battery settings** (`ems_optimizer.py`): tries ten settings on copies of the live plant in a few seconds and ranks them by the aim.
- **Fault detector** (`services/sst-bench/detector`, `detection.py`): a neural network that names faults in the test cases from measured signals; see below.
- **Reports** (`reports.py`): "Write a report about this as Word and PDF." The agent writes the text from what it found in the chat; the plots of the chat and a page with the live values, alarms and conditions are added by the program, not by the model. The files appear in the chat for download and are kept in `services/sim-bridge/data/reports`. Check the text before you act on it or pass it on.
- The knowledge comes from `mcp-servers/sim-mcp/microgrid_handbook.md`, read one topic at a time so that it fits a small local model. There are no service records, parts lists or maker's manuals behind it.

The specifications and the C code are not public, so they are not in this repository. Collect them on your machine into `library/`, which git and the Docker images leave out, and again after a change in those projects:

```bash
python scripts/build_library.py --model ../PINN_SST_ISOP_improved --model-commit 1bcdafe --specs ../SST
```

The settings of the SST and of the battery's DC/DC converter come from `src/pinn_sst/sst_params.py`, each with the value in the file and the value in use after its scaling to 35 kV. Only committed files are read. Without the library the agent answers from its handbook and says so. With a Claude model, the passages it reads are sent to Anthropic like the rest of the chat; the local model keeps them here.

Other agents use the same tools as for the mill: `set_microgrid_controls` and `inject_disturbance` list what the data center accepts. `list_sst_tests`, `run_sst_tests`, `play_sst_test` and `stop_sst_tests` handle the test cases.

The hub accepts connections from this machine only. MCP edits always start from the latest saved or live world, so Studio and agent changes are kept together. An agent's edit to a world that is not open in the Studio is saved without switching the Studio to it; only `load_world` and importing a floorplan do that. Importing never replaces an existing world or model unless `overwrite` is true.

#### Load profiles

**Live Power Flow → Load** sets what the racks do: training swings every 2 s, constant power, or a profile from a file. A profile is a text file in `services/sim-bridge/data/load_profiles`; its name in the Studio is the name of the file. Each line holds a time in seconds and the power as a share from 0 to 1, as the TXT export of the [ETP AI Load Profile Generator](https://www.edgetunepower.com/ai-load-profile-generator) gives it. Restart the simulation service after adding one.

- The folder is not in this repository, as the profiles are not ours to publish. With a file named `DGX H100.txt` there is also a system test, *DGX H100 training load*.
- All racks follow the profile at the same moment, which is the hardest case, scaled to the 130 kW racks of the model, and it repeats without end. With the job scheduler on, the rows follow their jobs instead.
- The DGX H100 profile (213 s, steps of 0.1 s, 10 to 100 %, 68 % on average) moves the grid power between 4.0 and 26.5 MW, by up to 18 MW within 0.1 s; the 800 V buses stay between 778 and 807 V and no load is shed. Changes faster than 0.1 s are not in the file.
- The live fault detector was not trained on this profile. In tests of 7 minutes it gave no false alarm, and it found a clogged strainer, lost cooling of an SST, and, with the battery in use, both converter faults.

#### Limits and the action log

Two things do not depend on what a model says, or on what was approved in the chat:

- **Limits.** The simulation service refuses an agent's command that is outside [`limits.py`](services/sim-bridge/limits.py): for example opening the grid breaker while the batteries cannot carry the load, switching off two rows at once, or a battery reserve below 40 %. People using the Studio's own controls are not bound by them. The limits cover the AI data center only, and they guard a simulation: they do not replace the protection of a real plant.
- **The action log.** Every change an agent proposes is written to `services/sim-bridge/data/action_log.jsonl` with the question, the specialist, the decision and the result, and so is every change people make in the Studio and every refusal. When the record cannot be written, the change does not run. Each line has a checksum over the line before it, so a changed line shows. That does not protect it from someone who can rewrite the whole file. See it under **Agent → Log**, or ask the agent "what was changed today?".

#### Compute jobs and power

With the job scheduler (**Live Power Flow → Jobs**, off at the start) each rack row runs a compute job with a priority, and the **Compute Jobs** card shows what runs, how fast, and what waits:

- **Shift swings, important first**: the training swings of the jobs are shifted against each other, which lowers the grid peak from 27.1 to 23.2 MW without losing computing. In a shortage the low-priority jobs pause first.
- **Also survive a grid loss**: in addition each SST's load is held so low that its 800 V bus stays above 700 V when the grid fails at full load. About 80 % of the computing remains with training jobs and 67 % with steady ones, so it is meant for times when a loss is more likely.

Without that power budget four system tests go below the limit (663 to 676 V), and no scheduler could react in time: the capacitors of the bus bridge about 2 ms, and the racks need 3 ms to cut their power. The `JOBS_...` system tests repeat these faults with the budget, under the same limits, and stay at 726 V. What is assumed stands at the top of [`jobs.py`](services/sim-bridge/jobs.py), most of all that racks follow a power cap within milliseconds and that all training jobs keep the same rhythm.

#### Checking the agent's answers

`npm test` checks the code; this checks whether the agent answers well. It asks a fixed set of questions with known answers:

```bash
npm run eval:agent                                  # all questions, with the model loaded in LM Studio
npm run eval:agent -- --only limits,jobs-off        # some groups or questions
npm run eval:agent -- --only pll-to-ems --repeat 3  # the same question several times
npm run eval:agent -- --list                        # the questions
npm run eval:agent -- --model claude                # another model; Claude costs money, within the daily limit
```

- Run it after a change to a prompt, a tool or a specialist, and before you switch to another model. The services may keep running: it starts a hub and a simulation of its own on free ports, with data in a temporary folder, and a new simulation for every question. It shares the local model with the chat in the Studio, so both are slower meanwhile.
- The right value is read from that simulation at the moment of the question. Other checks look at which tools were used, which changes were asked for, and whether exactly the wanted settings are different afterwards.
- Questions about recorded tests, stability or the private library are skipped where these are missing. For this reason, and as it needs a model, it is not part of `npm test` or the GitHub checks.
- A model does not answer the same every time. The end of a run names the questions that came out worse than the last time with the same model; ask those again with `--repeat 3` before you look for a cause.
- The last 30 runs, with all answers and tool calls, are kept in `services/agent/data/evals`. The exit code is 1 when a question failed.
- The questions are in `services/agent/src/evals/cases.ts`. When the agent gives a wrong answer in daily use, add that question there.

### The fault detectors

There are two small neural networks: one for the SST test cases, and one that watches the live data center.

#### SST test cases

`detect_faults` and the banner of a played test case show what a small neural network makes of the last 20 ms of 27 measured signals, among them the currents that the solid-state breakers record when they cut a short circuit. Nine more inputs are calculated from them with the circuit's equations, such as the power that neither load nor capacitors explain and how the phase angle of the grid moves. That is the only physics in it: it is not a physics-informed network (PINN) that solves the equations. It knows 11 kinds of fault.

It learned from simulated runs of 126 variants of the transformer; 27 more decided when to stop. The finished detector was then tried once on 30 new variants, beside the version before it:

| 30 new plants | Before | Now |
| --- | --- | --- |
| Faults named correctly until their end | 251 of 330 | 297 of 330 |
| Runs with a false alarm | 10 of 600 | 1 of 600 |
| Short circuit on the main bus, between the breakers (the version before had not learned it) | | 30 of 30 |
| Feeder short circuit | 7 of 30 | 29 of 30 |
| Battery short circuit | 15 of 30 | 29 of 30 |
| Battery lost | 14 of 30 | 30 of 30 |
| Harmonics | 25 of 30 | 21 of 30 |
| Moving frequency | 16 of 30 | 12 of 30 |

- Most of the gain for short circuits comes from the added breaker currents, not from a cleverer network. Moving frequency stays weak: in a run of 70 ms the frequency has often hardly moved.
- Most faults are named within 3 to 6 ms. With three times the sensor noise it names 319 of 360 and gives 1 false alarm.
- Without the nine calculated inputs the network does nearly as well on other test plants (294 against 297 of 324).
- It was not trained on starting, stopping or island operation. In H01, H07, H09, H10 and PRT-12 it shows the wrong name or a fault that is not there. It names no unbalance in PRT-11 NEGSEQ and misses the weak grid of GRID_SCR3.
- It was trained on engine `f2dd5cc`. On eight of the test plants simulated again with `1bcdafe` it names the same 84 of 96 faults, without a false alarm, so it was not trained again.
- It cannot see one bypassed module of 72. That message comes from the SST's own count of modules.
- It is a second opinion on simulated test cases. It has never seen data of a real plant, and trips nothing.

All numbers are in `services/sst-bench/detector/report.json`; `services/sst-bench/README.md` says how to train it again.

#### Live data center

**Fault Detector** in the toolbar shows what the second network finds (`plant_watch.py`, `services/sim-bridge/plant_detector`). Every 5 s it looks at the last two minutes of what each SST, battery converter, battery container and coolant unit measures, and it names a fault after three looks that agree. It knows seven faults: a badly cooled SST; a stopped module or bad cooling of a battery converter; a weak cell or lost cooling of a battery; a stopped pump or clogging strainer of a coolant unit. An idle battery or converter shows no fault. Faults inside the converters' switching are not in the model, so they cannot be learned.

It learned from 200 simulated runs and was then tried on 50 new ones, each 2 minutes or more of a whole data center with other tolerances, loads, sensor noise and faults:

| 50 new runs, 600 machines | Network | Fixed rules |
| --- | --- | --- |
| Faults named correctly | 217 of 219 | 218 of 219 |
| Machines with a false alarm | 1 and 3, in two trainings | 66 |
| Machines that got a wrong name | 1, first training | 52 |

- The fixed rules are those of `condition.py`. They have hard limits and were not made for sensor noise; the live simulation has none, and there they are right.
- On the live model itself it named each of the seven faults within 35 s, and nothing in seven minutes each of training load, charging, discharging, smoothing and a grid power limit.
- If the two differ, trust the rule with its measured value first. The network has never seen data of a real plant, and it trips nothing.
- The repository has no weights for it yet: it says *not trained* until a training is done and its result is put into use.

#### Training

*Train* in the same panel, or "Train the live fault detector again" to the agent, orders a training and shows its progress. The new network is then compared with the one in use on virtual plants that neither has learned from. **It goes into use only when you press *Put the new network into use***, and *Go back* returns to the one before. The agent can order a training, but cannot put a network into use.

Training needs PyTorch, which the services do not have. A small worker on the machine itself does it, started by systemd only when a training is ordered. Install it once, with a Python that has PyTorch:

```bash
python3 scripts/trainer.py install /path/to/python
```

`python3 scripts/trainer.py uninstall` removes it. Runs, orders and networks are kept in `services/sim-bridge/data/training`. The first training also simulates the plants to learn from, which takes long; later ones use them again. Choose *Simulate all runs again* after the simulation model has changed.

## Connecting AI Agents (MCP)

**Claude Code:** start it in this folder and approve the four servers it finds in [`.mcp.json`](./.mcp.json). It also reads [`CLAUDE.md`](./CLAUDE.md) and the skills in `.claude/skills`.

**Other agents:** copy the server entries from [`mcp-config.example.json`](./mcp-config.example.json) into your MCP client configuration and adjust the paths.

The servers are:
- `forgeworld-world` (scene graph authoring, auto-layout, spatial validation, CSV/floorplan import)
- `forgeworld-assets` (Blender `.glb` generation, CAD import, `gltf-transform`, Cycles renders)
- `forgeworld-sim` (live telemetry, setpoint tuning, disturbance/fault injection)
- `forgeworld-viewer` (remote camera framing & viewport screenshot QA)
