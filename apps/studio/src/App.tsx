import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Canvas, type RootState } from '@react-three/fiber'
import {
  Activity,
  AlertTriangle,
  Bot,
  Box,
  Camera,
  ChartLine,
  CheckCircle2,
  Download,
  Eye,
  EyeOff,
  Layers,
  MonitorCog,
  Move,
  Pause,
  Play,
  Plus,
  Sun,
  RotateCw,
  Sparkles,
  Trash2,
  Undo2,
  Upload,
  Wifi,
  WifiOff,
  X,
} from 'lucide-react'
import {
  ARCHETYPE_DEFAULT_DIMENSIONS,
  importEquipmentCsv,
  validateWorld,
  type CameraBookmark,
  type EquipmentArchetype,
  type EquipmentNode,
  type Vec3,
} from '@forgeworld/schema'
import { WorldScene, type GizmoMode } from './scene/WorldScene'
import type { StudioViewMode } from './scene/FlowEdge3D'
import { AgentPanel } from './components/AgentPanel'
import { CoilQuality } from './components/CoilQuality'
import { ScadaTelemetryBar } from './components/ScadaTelemetryBar'
import { TelemetryCard } from './components/TelemetryCard'
import { HMI_URL, useSimulation } from './live/useSimulation'
import { useIsTwin } from './live/telemetryStore'
import { useWorld } from './live/useWorld'

const VIEW_MODES: StudioViewMode[] = ['metallic', 'thermal', 'tension']

const SPAWN_ARCHETYPES: { type: EquipmentArchetype; label: string }[] = [
  { type: 'mill_stand_4hi', label: '4-Hi Mill Stand' },
  { type: 'mill_stand_6hi', label: '6-Hi Mill Stand' },
  { type: 'coiler', label: 'Coiler / Reel' },
  { type: 'furnace', label: 'Furnace' },
  { type: 'descaler', label: 'Descaler' },
  { type: 'coilbox', label: 'Coilbox' },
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

const BRIGHTNESS_KEY = 'forgeworld.brightness'

export default function App() {
  const [viewMode, setViewMode] = useState<StudioViewMode>('metallic')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [gizmoMode, setGizmoMode] = useState<GizmoMode>('translate')
  const [activeCamera, setActiveCamera] = useState<CameraBookmark | null>(null)
  const [showLabels, setShowLabels] = useState(true)
  const [showBounds, setShowBounds] = useState(false)
  const [brightness, setBrightness] = useState(
    () => Number(localStorage.getItem(BRIGHTNESS_KEY)) || 1
  )
  const [useBlenderGlbs, setUseBlenderGlbs] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const [sidePanel, setSidePanel] = useState<'hmi' | 'coils' | 'agent' | null>(null)
  // Once opened it stays mounted while hidden, so the chat is not lost.
  const [agentUsed, setAgentUsed] = useState(false)
  const isTwin = useIsTwin()
  const openPanel = isTwin || sidePanel === 'agent' ? sidePanel : null
  const glbInputRef = useRef<HTMLInputElement | null>(null)
  const csvInputRef = useRef<HTMLInputElement | null>(null)
  const canvasStateRef = useRef<RootState | null>(null)

  const handleViewerCommand = (msg: any, reply: (msg: unknown) => void) => {
    if (msg.action === 'set_camera') {
      const bookmark = world.cameras.find((c) => c.id === msg.bookmarkId)
      if (bookmark) {
        setActiveCamera({ ...bookmark })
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
      if (typeof msg.useBlenderGlbs === 'boolean') setUseBlenderGlbs(msg.useBlenderGlbs)
      if (typeof msg.selectedId === 'string') setSelectedId(msg.selectedId || null)
      if (VIEW_MODES.includes(msg.viewMode)) setViewMode(msg.viewMode)
    } else if (msg.action === 'capture_screenshot' && canvasStateRef.current) {
      // Draw right before reading, so the canvas need not keep every frame.
      const { gl, scene, camera } = canvasStateRef.current
      gl.render(scene, camera)
      reply({
        type: 'screenshot_result',
        requestId: msg.requestId,
        dataUrl: gl.domElement.toDataURL('image/png'),
      })
    }
  }

  const {
    world,
    worldIds,
    connected: hubConnected,
    editWorld: updateWorld,
    undo,
    canUndo,
    openWorld,
  } = useWorld(handleViewerCommand, setNotice)
  const {
    connected: simConnected,
    running,
    toggleRunning,
    setControls,
    send: sendToSim,
  } = useSimulation(world, setNotice)

  // Frame each world with its own first camera when switching.
  const shownWorldId = useRef(world.id)
  useEffect(() => {
    if (shownWorldId.current === world.id) return
    shownWorldId.current = world.id
    setSelectedId(null)
    if (world.cameras[0]) setActiveCamera({ ...world.cameras[0] })
  }, [world.id, world.cameras])

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'z') {
        e.preventDefault()
        undo()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [undo])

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
      let imported: EquipmentNode[]
      try {
        imported = importEquipmentCsv(await file.text())
      } catch (err) {
        setNotice((err as Error).message)
        return
      }
      if (imported.length === 0) {
        setNotice('The CSV has no equipment rows')
        return
      }
      setNotice(null)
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
    <div className={`studio-shell ${openPanel ? 'with-side-panel' : ''} ${openPanel === 'agent' ? 'with-agent' : ''}`}>
      <div className="studio-canvas">
        <Canvas
          shadows
          dpr={[1, 2]}
          onCreated={(state) => {
            canvasStateRef.current = state
          }}
          camera={{ position: [28, 22, 34], fov: 42, near: 0.2, far: 500 }}
        >
          <WorldScene
            world={world}
            localGlbs={localGlbs}
            validation={validation}
            useBlenderGlbs={useBlenderGlbs}
            viewMode={viewMode}
            selectedId={selectedId}
            gizmoMode={gizmoMode}
            activeCamera={activeCamera}
            running={running}
            showLabels={showLabels}
            showBounds={showBounds}
            brightness={brightness}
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
              {worldIds.length > 1 ? (
                <select
                  className="world-select"
                  aria-label="Open world"
                  title={world.name}
                  value={world.id}
                  onChange={(e) => openWorld(e.target.value)}
                >
                  {worldIds.map((id) => (
                    <option key={id} value={id}>
                      {id === world.id ? world.name : id}
                    </option>
                  ))}
                </select>
              ) : (
                <h1>{world.name}</h1>
              )}
              <p>
                {world.buildings.length} bays • {world.equipment.length} equipment •{' '}
                {world.flows.length} flows
              </p>
            </div>
            <span className={`sync-pill ${hubConnected ? 'online' : 'offline'}`}>
              {hubConnected ? <Wifi size={12} /> : <WifiOff size={12} />}
              {hubConnected ? 'MCP Hub Live' : 'Hub Offline — edits not saved'}
            </span>
            <span className={`sync-pill ${simConnected ? 'online' : 'offline'}`}>
              <Activity size={12} />
              {simConnected ? 'Sim Live' : 'Sim Offline'}
            </span>
          </div>

          <div className="toolbar">
            <button
              type="button"
              className="btn"
              disabled={!canUndo}
              onClick={undo}
              title="Undo your last edit (Ctrl+Z)"
            >
              <Undo2 size={14} /> Undo
            </button>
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
            <label className="btn brightness" title="Brightness of the 3D view, remembered in this browser">
              <Sun size={14} />
              <input
                type="range"
                aria-label="Brightness"
                min={0.4}
                max={2}
                step={0.1}
                value={brightness}
                onChange={(e) => {
                  setBrightness(Number(e.target.value))
                  localStorage.setItem(BRIGHTNESS_KEY, e.target.value)
                }}
              />
            </label>
            <button type="button" className="btn" onClick={toggleRunning}>
              {running ? <Pause size={14} /> : <Play size={14} />}
              {running ? 'Pause' : 'Play'}
            </button>
            {isTwin && (
              <>
                <button
                  type="button"
                  className={`btn ${openPanel === 'hmi' ? 'active' : ''}`}
                  onClick={() => setSidePanel((p) => (p === 'hmi' ? null : 'hmi'))}
                  title="Open the mill HMI beside the 3D factory. Both show the same process"
                >
                  <MonitorCog size={14} /> Mill HMI
                </button>
                <button
                  type="button"
                  className={`btn ${openPanel === 'coils' ? 'active' : ''}`}
                  onClick={() => setSidePanel((p) => (p === 'coils' ? null : 'coils'))}
                  title="Thickness and temperatures along each finished coil"
                >
                  <ChartLine size={14} /> Coil Quality
                </button>
              </>
            )}
            <button
              type="button"
              className={`btn ${openPanel === 'agent' ? 'active' : ''}`}
              onClick={() => {
                setAgentUsed(true)
                setSidePanel((p) => (p === 'agent' ? null : 'agent'))
              }}
              title="Ask questions or request changes in plain language"
            >
              <Bot size={14} /> Agent
            </button>
            <div className="segmented" role="group" aria-label="3D overlay mode">
              {VIEW_MODES.map((m) => (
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
              onClick={() => setUseBlenderGlbs((v) => !v)}
              title="Show Blender .glb models instead of the built-in shapes (this view only)"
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
          {notice && (
            <section className="card notice" role="alert">
              <span>{notice}</span>
              <button
                type="button"
                className="btn danger-icon"
                onClick={() => setNotice(null)}
                title="Dismiss"
              >
                <X size={13} />
              </button>
            </section>
          )}
          <TelemetryCard setControls={setControls} send={sendToSim} />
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
          selectedId={selectedId}
          onSelectEquipment={setSelectedId}
        />
      </div>

      {openPanel === 'hmi' && <iframe className="side-panel" src={HMI_URL} title="Hot strip mill HMI" />}
      {openPanel === 'coils' && <CoilQuality onClose={() => setSidePanel(null)} />}
      {agentUsed && <AgentPanel hidden={openPanel !== 'agent'} onClose={() => setSidePanel(null)} />}
    </div>
  )
}
