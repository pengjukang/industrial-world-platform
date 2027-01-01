# ForgeWorld

3D twin of a hot strip mill, driven by the mill HMI's own process models, and of an AI data center's power system. The README describes the parts and how data flows.

## Commands

- `npm install` once; it also builds the hub and the world MCP server.
- `npm run dev:hub` (port 4100), `npm run dev:sim` (4200), `npm run dev:studio` (5174), `npm run dev:agent` (4300). They are often already running: check before starting another, and never stop one you did not start.
- `npm test` runs everything. One part: `npm test --workspace=@forgeworld/<schema|world-mcp|studio|hsm-twin|agent|gateway>`, `npm run test:sim`, `npm run test:sim-mcp`, `npm run test:assets`, `npm run test:backup`. GitHub runs the same tests on every push.
- After changing `packages/world-mcp` or `packages/world-schema`, run `npm run prepare`. The hub, and MCP servers already connected to Claude, use the new code only after a restart.

## Rules

- `es_hsm_v31` is the main world. `tcm5_plant` runs on demo formulas.
- `ai_datacenter` runs on `services/sim-bridge/datacenter.py`, a simple model fitted to the C model in the user's PINN_SST_ISOP_improved project. Never edit that project from here. Keep the reference values in `test_datacenter.py` as they came from the C model, and say which numbers are assumed (the README lists them) when presenting results. Its machines are found by id too (`sst_1`, `rack_12_16`, `cdu_5_a`, `dc_feeder_9`, ...; `blocks.py` says which SST each belongs to). `components.py` models battery converters, BMS and CDUs; `condition.py` must judge them from measured values only, never from `faults`.
- `services/sst-bench/engine` is an unchanged copy of the SST dashboard's engine from that project: never edit it here. After copying a newer commit, run `python worker.py --list > cases.json` and regenerate `apps/studio/src/live/sstViews.json` with `services/sst-bench/views.mjs`. Its cases are a 50 Hz, 9.3 MW model, not the live data center: say so when presenting results.
- System tests: `services/sst-bench/converter_cases.py` holds the electrical cases of the battery converter, `services/sim-bridge/plant_tests.py` those of the whole data center. Never widen a limit to make a case pass: a failing case is a finding to report.
- `services/sst-bench/sweep.py` and `services/sim-bridge/stability.py` do the wideband stability assessment by wrapping the engine from outside. Plots are SVG from `stability_plots.py`; data plots of the `plot_data` tool come from `plots.py`. A tool returns their names in a ```` ```plot ```` block; the agent service puts that block under the answer, the chat fetches the pictures, and the gateway lets them through.
- `services/sst-bench/detector` is the neural fault detector of the SST test cases, `services/sim-bridge/plant_detector` that of the live data center. `net.py` runs them with NumPy only; `train.py` needs PyTorch and is not part of the services. Retrain after the engine, the signals or `channels()` in `net.py` change, and keep `report.json` with the weights it describes. `scripts/trainer.py` trains outside the services on an order in `services/sim-bridge/data/training`; only a person puts a new network into use (Studio, Fault Detector), never an agent tool.
- `library/` holds the user's SST specifications and C control code for the agent. It is private: never commit it, quote it in this public repository, or put it into an image. Rebuild it with `scripts/build_library.py`. SST and DC/DC settings come only from the model's `src/pinn_sst/sst_params.py`, not from any spreadsheet.
- Microgrid knowledge for the agent goes into `mcp-servers/sim-mcp/microgrid_handbook.md`, in short sections: a local model with 32k tokens reads it. Every new sim tool needs an owner in `services/agent/src/specialists.ts`, otherwise the coordinator gets it. Lifing and tuning results are comparisons and proposals, never failure dates or releases.
- Someone may be editing the open world in the Studio. Change worlds with the `forgeworld-world` tools, which merge with their edits; do not edit the open world's file by hand.
- The twin finds machines by id (`hsm_f1`–`hsm_f7`, `hsm_rougher_rm`, `hsm_coiler_1`, ... in `services/sim-bridge/twin.py`). Renaming or removing one breaks its live data.
- Lengths are metres, rotations are radians, y is up. The mill runs along +x, and its strip is 1.82 m above the floor.
- The HMI in `services/hsm-twin/hmi` is the user's own model with a few recorded changes. Do not change its process behaviour unless asked.
- Strip thickness comes from roll gap, backup roll eccentricity, strip tension, force and stand stiffness (`FM_GaugeModel` in the HMI copy). Its variation, eccentricity, looper and AGC values are assumptions, not plant data; say so when presenting thickness results.
- The hub and simulation accept connections from this machine only. Keep it that way, also in Docker (`compose.yaml` uses the host's network, bound to 127.0.0.1).
- Other machines come in only through `services/gateway`, behind Tailscale Serve. It passes on nothing that is not listed in `gateway.mjs`; a new route or message that changes something needs the role `operate`. Never run `tailscale serve` or `tailscale funnel` without the user's go-ahead. `services/gateway/data/access.json` is private.
- `npm start` runs everything in Docker from a built image: code changes need another `npm start`. The mill then continues from `services/sim-bridge/data/mill_state.json`, but starts a new campaign when the HMI or `publisher.js` changed. The `dev:` scripts use the same ports.

- The connection to the real plant (`services/sim-bridge/plant_client.py`) may only read. Never add code that writes to it, and never fill its missing values from the simulation. Coils of the simulation, the real plant and the simulated PLC (`source`) are kept apart; never mix or relabel them. `plant_password`, `plant_client.pem` and `plant.json` in `services/sim-bridge/data` are private: do not print or copy them.
- The Studio's agent (`services/agent`) runs every tool that is not in `FREE_TOOLS` only after the person allows it. Add a tool there only if it changes neither a world nor the mill.
- `assets/uploads` holds the user's uploaded CAD models and floor drawings, and stays out of git: this repository is public.
- `services/agent/data/claude_api_key` holds the user's API key. Never read, print or copy it.

## Skills

`change-mill-layout`, `update-hmi` and `check-3d-view` in `.claude/skills`.
