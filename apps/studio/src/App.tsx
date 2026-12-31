import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Canvas } from '@react-three/fiber'
import {
  Activity,
  AlertTriangle,
  Box,
  Camera,
  CheckCircle2,
  Download,
  Eye,
  EyeOff,
  Layers,
  Move,
  Pause,
  Play,
  Plus,
  RotateCw,
  Sparkles,
  Trash2,
  Upload,
  Wifi,
  WifiOff,
  Zap,
} from 'lucide-react'
import {
  ARCHETYPE_DEFAULT_DIMENSIONS,
  WorldDocumentSchema,
  importEquipmentCsv,
  validateWorld,
  type CameraBookmark,
  type EquipmentArchetype,
  type Vec3,
  type WorldDocument,
} from '@forgeworld/schema'
import defaultWorldJson from '../../../worlds/tcm5_plant.world.json'
import { WorldScene, type GizmoMode } from './scene/WorldScene'
import type { StudioViewMode } from './scene/FlowEdge3D'
import {
  ScadaTelemetryBar,
  type TelemetryHistoryPoint,
} from './components/ScadaTelemetryBar'
import type { TelemetryFrame } from './types/telemetry'

const HUB_WS_URL = 'ws://127.0.0.1:4100'
const SIM_WS_URL = 'ws://127.0.0.1:4200/ws/telemetry'

const SPAWN_ARCHETYPES: { type: EquipmentArchetype; label: string }[] = [
  { type: 'mill_stand_4hi', label: '4-Hi Mill Stand' },
  { type: 'mill_stand_6hi', label: '6-Hi Mill Stand' },
  { type: 'coiler', label: 'Coiler / Reel' },
  { type: 'furnace', label: 'Furnace' },
  { type: 'crop_shear', label: 'Crop Shear' },
  { type: 'laminar_cooling', label: 'Laminar Cooling' },
  { type: 'conveyor', label: 'Conveyor' },
  { type: 'tank', label: 'Process Tank' },
  { type: 'cabinet', label: 'SST / Switchgear' },
  { type: 'robot_cell', label: 'Robot Cell' },
  { type: 'pipe_rack', label: 'Pipe/Cable Rack' },
  { type: 'agv', label: 'Coil AGV' },
  { type: 'control_pulpit', label: 'Control Pulpit' },
]

export default function App() {
  const [world, setWorld] = useState<WorldDocument>(() =>
    WorldDocumentSchema.parse(defaultWorldJson)
  )
  const [hubConnected, setHubConnected] = useState(false)
  const [simConnected, setSimConnected] = useState(false)
  const [telemetry, setTelemetry] = useState<TelemetryFrame | null>(null)
  const [history, setHistory] = useState<TelemetryHistoryPoint[]>([])
  const [viewMode, setViewMode] = useState<StudioViewMode>('metallic')
  const [selectedId, setSelectedId] = useState<string | null>('stand_3')
  const [gizmoMode, setGizmoMode] = useState<GizmoMode>('translate')
  const [activeCamera, setActiveCamera] = useState<CameraBookmark | null>(null)
  const [running, setRunning] = useState(true)
  const [showLabels, setShowLabels] = useState(true)
  const [showBounds, setShowBounds] = useState(false)

  const wsRef = useRef<WebSocket | null>(null)
  const simWsRef = useRef<WebSocket | null>(null)
  const glbInputRef = useRef<HTMLInputElement | null>(null)
  const csvInputRef = useRef<HTMLInputElement | null>(null)
  const canvasHostRef = useRef<HTMLDivElement | null>(null)
  const [useBlenderGlbs, setUseBlenderGlbs] = useState(false)
  // Models picked from disk, keyed by world and equipment. Their blob: links only
  // work in this tab, so they stay out of the shared world document.
  const [localGlbs, setLocalGlbs] = useState<Record<string, string>>({})

  const validation = useMemo(() => validateWorld(world), [world])
  const selectedEquip = useMemo(
    () => world.equipment.find((e) => e.id === selectedId) ?? null,
    [world.equipment, selectedId]
  )
  const selectedGlbUrl =
    selectedEquip &&
    (localGlbs[`${world.id}/${selectedEquip.id}`] ?? selectedEquip.asset?.glbUrl)

  // Connect to live ForgeWorld Hub WebSocket (auto-falls back to standalone local mode)
  useEffect(() => {
    let closed = false
    const connect = () => {
      try {
        const ws = new WebSocket(HUB_WS_URL)
        wsRef.current = ws
        ws.onopen = () => setHubConnected(true)
        ws.onclose = () => {
          setHubConnected(false)
          if (!closed) window.setTimeout(connect, 4000)
        }
        ws.onerror = () => ws.close()
        ws.onmessage = (evt) => {
          try {
            const msg = JSON.parse(evt.data)
            if (msg.type === 'world_update' && msg.world) {
              setWorld(WorldDocumentSchema.parse(msg.world))
            } else if (msg.type === 'viewer_command') {
              if (msg.action === 'set_camera') {
                if (msg.bookmarkId) {
                  setWorld((curr) => {
                    const found = curr.cameras.find((c) => c.id === msg.bookmarkId)
                    if (found) setActiveCamera({ ...found })
                    return curr
                  })
                } else if (Array.isArray(msg.position) && Array.isArray(msg.target)) {
                  setActiveCamera({
                    id: 'custom',
                    label: 'Custom',
                    position: msg.position as Vec3,
                    target: msg.target as Vec3,
                  })
                }
              } else if (msg.action === 'set_overlays') {
                if (typeof msg.showLabels === 'boolean') setShowLabels(msg.showLabels)
                if (typeof msg.showBounds === 'boolean') setShowBounds(msg.showBounds)
                if (typeof msg.selectedId === 'string') setSelectedId(msg.selectedId)
                if (
                  msg.viewMode === 'metallic' ||
                  msg.viewMode === 'thermal' ||
                  msg.viewMode === 'tension'
                ) {
                  setViewMode(msg.viewMode)
                }
              } else if (msg.action === 'capture_screenshot' && msg.requestId) {
                const canvasEl = canvasHostRef.current?.querySelector('canvas')
                if (canvasEl) {
                  const dataUrl = canvasEl.toDataURL('image/png')
                  ws.send(
                    JSON.stringify({
                      type: 'screenshot_result',
                      requestId: msg.requestId,
                      filename: msg.filename,
                      dataUrl,
                    })
                  )
                }
              }
            }
          } catch {
            // ignore malformed hub frame
          }
        }
      } catch {
        setHubConnected(false)
      }
    }
    connect()
    return () => {
      closed = true
      wsRef.current?.close()
    }
  }, [])

  // Connect to Python FastAPI sim-bridge WebSocket (ws://127.0.0.1:4200/ws/telemetry)
  useEffect(() => {
    let closed = false
    const connectSim = () => {
      try {
        const ws = new WebSocket(SIM_WS_URL)
        simWsRef.current = ws
        ws.onopen = () => setSimConnected(true)
        ws.onclose = () => {
          setSimConnected(false)
          if (!closed) window.setTimeout(connectSim, 4000)
        }
        ws.onerror = () => ws.close()
        ws.onmessage = (evt) => {
          try {
            const msg = JSON.parse(evt.data)
            if (msg.type === 'telemetry' && msg.data) {
              const frame = msg.data as TelemetryFrame
              setTelemetry(frame)
              setHistory((prev) => [
                ...prev.slice(-79),
                {
                  t: frame.time_sec,
                  exitGaugeErrorUm: frame.summary.exit_gauge_error_um,
                  totalPowerMw: frame.summary.total_power_mw,
                },
              ])
            }
          } catch {
            // ignore malformed frame
          }
        }
      } catch {
        setSimConnected(false)
      }
    }
    connectSim()
    return () => {
      closed = true
      simWsRef.current?.close()
    }
  }, [])

  const sendSimControl = useCallback((patch: Record<string, unknown>) => {
    if (simWsRef.current && simWsRef.current.readyState === WebSocket.OPEN) {
      simWsRef.current.send(JSON.stringify({ type: 'controls', patch }))
    }
  }, [])

  const triggerSimDisturbance = useCallback(() => {
    if (simWsRef.current && simWsRef.current.readyState === WebSocket.OPEN) {
      simWsRef.current.send(JSON.stringify({ type: 'disturbance', delta_mm: 0.3 }))
    }
  }, [])

  const updateWorld = useCallback((updater: (prev: WorldDocument) => WorldDocument) => {
    setWorld((prev) => {
      const next = updater(prev)
      if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        wsRef.current.send(JSON.stringify({ type: 'set_world', world: next }))
      }
      return next
    })
  }, [])

  const handleTransformEquipment = useCallback(
    (id: string, position: Vec3, rotation: Vec3) => {
      updateWorld((prev) => ({
        ...prev,
        equipment: prev.equipment.map((e) =>
          e.id === id ? { ...e, position, rotation } : e
        ),
      }))
    },
    [updateWorld]
  )

  const handleSpawnEquipment = useCallback(
    (archetype: EquipmentArchetype) => {
      const dims = ARCHETYPE_DEFAULT_DIMENSIONS[archetype]
      const count = world.equipment.filter((e) => e.archetype === archetype).length + 1
      const id = `${archetype}_${Date.now().toString().slice(-4)}`
      updateWorld((prev) => ({
        ...prev,
        equipment: [
          ...prev.equipment,
          {
            id,
            name: `${archetype.replace(/_/g, ' ')} #${count}`,
            archetype,
            position: [0, 0, 2],
            rotation: [0, 0, 0],
            scale: [1, 1, 1],
            dimensions: [...dims] as Vec3,
            ports: [
              { id: 'in', kind: 'passline_in', localOffset: [-dims[0] / 2, 1.5, 0] },
              { id: 'out', kind: 'passline_out', localOffset: [dims[0] / 2, 1.5, 0] },
            ],
            params: {},
            metadata: { createdIn: 'studio' },
          },
        ],
      }))
      setSelectedId(id)
    },
    [updateWorld, world.equipment]
  )

  const handleDeleteSelected = useCallback(() => {
    if (!selectedId) return
    updateWorld((prev) => ({
      ...prev,
      equipment: prev.equipment.filter((e) => e.id !== selectedId),
      flows: prev.flows.filter(
        (f) => f.from.equipmentId !== selectedId && f.to.equipmentId !== selectedId
      ),
    }))
    setSelectedId(null)
  }, [selectedId, updateWorld])

  const handleToggleAllBlenderGlbs = useCallback(() => {
    setLocalGlbs({})
    setUseBlenderGlbs((prevFlag) => {
      const nextFlag = !prevFlag
      updateWorld((prev) => ({
        ...prev,
        equipment: prev.equipment.map((e) => ({
          ...e,
          asset: nextFlag
            ? { glbUrl: `/models/${e.archetype}.glb`, generator: 'generate_asset.py' }
            : undefined,
        })),
      }))
      return nextFlag
    })
  }, [updateWorld])

  const handleAssignLocalGlb = useCallback(
    (file: File) => {
      if (!selectedId) return
      const url = URL.createObjectURL(file)
      setLocalGlbs((prev) => ({ ...prev, [`${world.id}/${selectedId}`]: url }))
    },
    [selectedId, world.id]
  )

  const handleToggleSelectedGlb = useCallback(() => {
    if (!selectedId) return
    const showProcedural = Boolean(selectedGlbUrl)
    setLocalGlbs(({ [`${world.id}/${selectedId}`]: _removed, ...rest }) => rest)
    updateWorld((prev) => ({
      ...prev,
      equipment: prev.equipment.map((e) =>
        e.id === selectedId
          ? {
              ...e,
              asset: showProcedural
                ? undefined
                : { glbUrl: `/models/${e.archetype}.glb` },
            }
          : e
      ),
    }))
  }, [selectedId, selectedGlbUrl, updateWorld, world.id])

  const handleImportCsv = useCallback(
    async (file: File) => {
      const text = await file.text()
      const imported = importEquipmentCsv(text)
      if (imported.length === 0) return
      const importedIds = new Set(imported.map((e) => e.id))
      updateWorld((prev) => ({
        ...prev,
        equipment: [
          ...prev.equipment.filter((e) => !importedIds.has(e.id)),
          ...imported,
        ],
      }))
    },
    [updateWorld]
  )

  const handleExportJson = useCallback(() => {
    const blob = new Blob([JSON.stringify(world, null, 2)], {
      type: 'application/json',
    })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${world.id}.world.json`
    a.click()
    URL.revokeObjectURL(url)
  }, [world])

  return (
    <div className="studio-shell">
      <div className="studio-canvas" ref={canvasHostRef}>
        <Canvas
          shadows
          dpr={[1, 2]}
          gl={{ preserveDrawingBuffer: true }}
          camera={{ position: [28, 22, 34], fov: 42, near: 0.2, far: 240 }}
        >
          <WorldScene
            world={world}
            localGlbs={localGlbs}
            validation={validation}
            telemetry={telemetry}
            viewMode={viewMode}
            selectedId={selectedId}
            gizmoMode={gizmoMode}
            activeCamera={activeCamera}
            running={running}
            showLabels={showLabels}
            showBounds={showBounds}
            onSelect={setSelectedId}
            onTransformEquipment={handleTransformEquipment}
          />
        </Canvas>
      </div>

      <div className="studio-hud">
        {/* TOP BAR */}
        <header className="topbar">
          <div className="brand">
            <div className="brand-badge">
              <Box size={18} />
            </div>
            <div>
              <h1>{world.name}</h1>
              <p>
                {world.buildings.length} bays • {world.equipment.length} equipment •{' '}
                {world.flows.length} flows
              </p>
            </div>
            <span className={`sync-pill ${hubConnected ? 'online' : 'offline'}`}>
              {hubConnected ? <Wifi size={12} /> : <WifiOff size={12} />}
              {hubConnected ? 'MCP Hub Live' : 'Hub Offline'}
            </span>
            <span className={`sync-pill ${simConnected ? 'online' : 'offline'}`}>
              <Activity size={12} />
              {simConnected ? 'Sim Live' : 'Sim Offline'}
            </span>
          </div>

          <div className="toolbar">
            <button
              type="button"
              className={`btn ${gizmoMode === 'translate' ? 'active' : ''}`}
              onClick={() =>
                setGizmoMode((m) => (m === 'translate' ? 'off' : 'translate'))
              }
              title="Move selected equipment in 3D"
            >
              <Move size={14} /> Move
            </button>
            <button
              type="button"
              className={`btn ${gizmoMode === 'rotate' ? 'active' : ''}`}
              onClick={() => setGizmoMode((m) => (m === 'rotate' ? 'off' : 'rotate'))}
              title="Rotate selected equipment in 3D"
            >
              <RotateCw size={14} /> Rotate
            </button>
            <button
              type="button"
              className={`btn ${showBounds ? 'active' : ''}`}
              onClick={() => setShowBounds((v) => !v)}
            >
              <Layers size={14} /> Bounds
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => setShowLabels((v) => !v)}
            >
              {showLabels ? <Eye size={14} /> : <EyeOff size={14} />} Labels
            </button>
            <button type="button" className="btn" onClick={() => setRunning((r) => !r)}>
              {running ? <Pause size={14} /> : <Play size={14} />}
              {running ? 'Pause' : 'Play'}
            </button>
            <div className="segmented" role="group" aria-label="3D overlay mode">
              {(['metallic', 'thermal', 'tension'] as StudioViewMode[]).map((m) => (
                <button
                  key={m}
                  type="button"
                  className={`seg-btn ${viewMode === m ? 'active' : ''}`}
                  onClick={() => setViewMode(m)}
                >
                  {m === 'metallic' ? 'Metallic' : m === 'thermal' ? 'Thermal' : 'Tension'}
                </button>
              ))}
            </div>
            <button
              type="button"
              className={`btn ${useBlenderGlbs ? 'active' : ''}`}
              onClick={handleToggleAllBlenderGlbs}
              title="Swap all equipment between procedural meshes and Blender-generated PBR .glb models"
            >
              <Sparkles size={14} /> {useBlenderGlbs ? 'Blender GLB: ON' : 'Use Blender GLBs'}
            </button>
            <input
              ref={csvInputRef}
              type="file"
              accept=".csv"
              style={{ display: 'none' }}
              onChange={(e) => {
                const f = e.target.files?.[0]
                if (f) void handleImportCsv(f)
                e.target.value = ''
              }}
            />
            <button
              type="button"
              className="btn"
              onClick={() => csvInputRef.current?.click()}
              title="Import equipment schedule CSV into the 3D world"
            >
              <Upload size={14} /> Import CSV
            </button>
            <button type="button" className="btn primary" onClick={handleExportJson}>
              <Download size={14} /> Export World JSON
            </button>
          </div>
        </header>

        {/* LEFT PANEL: WORLD GRAPH + TELEMETRY + SPAWNER + VALIDATION */}
        <aside className="sidebar scroller">
          {telemetry && (
            <section className="card">
              <div className="card-title">
                <Activity size={14} className="ok" />
                <span>Live Plant Telemetry</span>
              </div>
              <div className="kv-grid" style={{ marginBottom: 8 }}>
                <div>
                  <span>Exit Gauge</span>
                  <strong>{telemetry.summary.exit_gauge_mm.toFixed(3)} mm</strong>
                </div>
                <div>
                  <span>Gauge Err</span>
                  <strong>
                    {telemetry.summary.exit_gauge_error_um >= 0 ? '+' : ''}
                    {telemetry.summary.exit_gauge_error_um.toFixed(1)} µm
                  </strong>
                </div>
                <div>
                  <span>Line Speed</span>
                  <strong>{telemetry.summary.line_speed_ms.toFixed(1)} m/s</strong>
                </div>
                <div>
                  <span>Total Power</span>
                  <strong>{telemetry.summary.total_power_mw.toFixed(2)} MW</strong>
                </div>
              </div>
              <div className="chip-grid">
                <button
                  type="button"
                  className={`chip ${telemetry.controls.agc_enabled ? 'active' : ''}`}
                  onClick={() =>
                    sendSimControl({ agc_enabled: !telemetry.controls.agc_enabled })
                  }
                >
                  AGC: {telemetry.controls.agc_enabled ? 'ON' : 'OFF'}
                </button>
                <button
                  type="button"
                  className="chip"
                  onClick={triggerSimDisturbance}
                >
                  <Zap size={11} style={{ marginRight: 3 }} />
                  Disturbance
                </button>
              </div>
              {telemetry.alarms.length > 0 && (
                <ul className="issue-list" style={{ marginTop: 8 }}>
                  {telemetry.alarms.map((a, idx) => (
                    <li key={idx} className="error">
                      <strong>ALARM</strong>: {a.message}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}
          <section className="card">
            <div className="card-title">
              {validation.valid ? (
                <CheckCircle2 size={14} className="ok" />
              ) : (
                <AlertTriangle size={14} className="err" />
              )}
              <span>
                Spatial Validation ({validation.errorCount} err, {validation.warningCount}{' '}
                warn)
              </span>
            </div>
            {validation.issues.length === 0 ? (
              <p className="muted">All clearances, passlines, and ports verified.</p>
            ) : (
              <ul className="issue-list">
                {validation.issues.map((issue, i) => (
                  <li key={i} className={issue.severity}>
                    <strong>{issue.code}</strong>: {issue.message}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="card">
            <div className="card-title">
              <Camera size={14} />
              <span>Camera Bookmarks</span>
            </div>
            <div className="chip-grid">
              {world.cameras.map((cam) => (
                <button
                  key={cam.id}
                  type="button"
                  className={`chip ${activeCamera?.id === cam.id ? 'active' : ''}`}
                  onClick={() => setActiveCamera({ ...cam })}
                >
                  {cam.label}
                </button>
              ))}
            </div>
          </section>

          <section className="card">
            <div className="card-title">
              <Plus size={14} />
              <span>Spawn Equipment Archetype</span>
            </div>
            <div className="chip-grid">
              {SPAWN_ARCHETYPES.map((item) => (
                <button
                  key={item.type}
                  type="button"
                  className="chip"
                  onClick={() => handleSpawnEquipment(item.type)}
                >
                  + {item.label}
                </button>
              ))}
            </div>
          </section>

          {selectedEquip && (
            <section className="card">
              <div className="card-title space-between">
                <span>Selected: {selectedEquip.name}</span>
                <button
                  type="button"
                  className="btn danger-icon"
                  onClick={handleDeleteSelected}
                  title="Delete equipment"
                >
                  <Trash2 size={13} />
                </button>
              </div>
              <div className="kv-grid">
                <div>
                  <span>ID</span>
                  <strong>{selectedEquip.id}</strong>
                </div>
                <div>
                  <span>Archetype</span>
                  <strong>{selectedEquip.archetype}</strong>
                </div>
                <div>
                  <span>Position (m)</span>
                  <strong>
                    {selectedEquip.position.map((v) => v.toFixed(1)).join(', ')}
                  </strong>
                </div>
                <div>
                  <span>Size (W×H×D)</span>
                  <strong>{selectedEquip.dimensions.join('×')} m</strong>
                </div>
              </div>
              <div className="chip-grid" style={{ marginTop: 8 }}>
                <input
                  ref={glbInputRef}
                  type="file"
                  accept=".glb,.gltf"
                  style={{ display: 'none' }}
                  onChange={(e) => {
                    const f = e.target.files?.[0]
                    if (f) handleAssignLocalGlb(f)
                    e.target.value = ''
                  }}
                />
                <button
                  type="button"
                  className={`chip ${selectedGlbUrl ? 'active' : ''}`}
                  onClick={handleToggleSelectedGlb}
                >
                  {selectedGlbUrl ? 'Use Procedural' : 'Load Catalog .glb'}
                </button>
                <button
                  type="button"
                  className="chip"
                  onClick={() => glbInputRef.current?.click()}
                  title="Preview a model from disk. It is not saved with the world; to keep it, put it in assets/models"
                >
                  <Upload size={11} style={{ marginRight: 4 }} />
                  Custom .glb
                </button>
              </div>
            </section>
          )}
        </aside>

        {/* BOTTOM LIVE SCADA TELEMETRY STRIP */}
        <ScadaTelemetryBar
          telemetry={telemetry}
          history={history}
          selectedId={selectedId}
          onSelectEquipment={setSelectedId}
        />
      </div>
    </div>
  )
}
