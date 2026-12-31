# ForgeWorld — Agentic 3D Industrial World & Digital Twin Platform

An agent-native platform for authoring, simulating, visualizing, and rendering industrial 3D factories and multi-building plant worlds using **Blender**, **Three.js (React Three Fiber)**, **Python FastAPI**, and **Model Context Protocol (MCP)**.

## Architecture

| Component | Path | Role |
|---|---|---|
| **World Graph Schema** | `packages/world-schema` | Zod/TS schema (Campus → Bays → Equipment → Ports → Flows → Telemetry), AABB collision & passline validators, process-line auto-layout, CSV & 2D floorplan importers |
| **World MCP & Live Hub** | `packages/world-mcp` | 12-tool MCP server + live HTTP/WebSocket sync hub (`ws://127.0.0.1:4100`) |
| **Blender Asset Pipeline MCP** | `mcp-servers/asset-pipeline-mcp` | Headless Blender `bpy` parametric generators, CAD-to-GLB import, `gltf-transform` optimization, Cycles preview rendering |
| **Simulation Bridge** | `services/sim-bridge` | FastAPI + WebSocket 10 Hz physics/telemetry bus (`ws://127.0.0.1:4200/ws/telemetry`) with pluggable `SimulationAdapter` |
| **Simulation MCP** | `mcp-servers/sim-mcp` | Agent tools to read telemetry/alarms, tune setpoints, and inject disturbances/faults |
| **Viewer MCP (Visual QA)** | `mcp-servers/viewer-mcp` | Remote camera control, overlay toggling, and live viewport PNG screenshot capture |
| **3D Co-Design Studio** | `apps/studio` | React Three Fiber 3D editor & live SCADA dashboard (`http://localhost:5174`) |

## Quick Start

```bash
cd /home/pj/Projects/industrial-world-platform

# Terminal 1 — World State Hub (ws://127.0.0.1:4100)
npm run dev:hub

# Terminal 2 — Python Live Simulation Bridge (ws://127.0.0.1:4200)
npm run dev:sim

# Terminal 3 — 3D Co-Design Studio (http://localhost:5174)
npm run dev:studio
```

Run all tests with `npm test`.

The hub accepts connections from this machine only. MCP edits always start from the latest saved or live world, so Studio and agent changes are kept together. "Custom .glb" is a preview for the current browser tab; to keep a model with a world, put it in `assets/models` and reference it as `/models/<name>.glb`.

## Connecting AI Agents (MCP)

Copy the server entries from [`mcp-config.example.json`](./mcp-config.example.json) into your MCP client configuration to give any agent full access to:
- `forgeworld-world` (scene graph authoring, auto-layout, spatial validation, CSV/floorplan import)
- `forgeworld-assets` (Blender `.glb` generation, CAD import, `gltf-transform`, Cycles renders)
- `forgeworld-sim` (live telemetry, setpoint tuning, disturbance/fault injection)
- `forgeworld-viewer` (remote camera framing & viewport screenshot QA)
