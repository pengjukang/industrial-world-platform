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
  BrainCircuit,
  FlaskConical,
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
import { PLANT, plantToGlb } from './scene/plantExport'
import { VIEW_NAMES, type StudioViewMode } from './scene/viewColors'
import { ViewLegend } from './components/ViewLegend'
import { MODEL_FILES, ModelImport, type ImportedModel } from './components/ModelImport'
import { FloorDrawingCard, type PickFloor } from './components/FloorDrawingCard'
import { AgentPanel } from './components/AgentPanel'
import { CoilQuality } from './components/CoilQuality'
import { SstTestBanner } from './components/SstTestBanner'
import { SystemTests } from './components/SystemTests'
import { FaultDetector } from './components/FaultDetector'
import { ScadaTelemetryBar } from './components/ScadaTelemetryBar'
import { TelemetryCard } from './components/TelemetryCard'
import { PhoneScreen, type PhoneTab } from './components/PhoneScreen'
import { PhoneCamera } from './scene/PhoneCamera'
import { HMI_URL, useSimulation } from './live/useSimulation'
import { liveValues } from './live/liveValues'
import { useIsTwin, useLiveSource, usePlantKind, useTelemetry, useWaitingMessage } from './live/telemetryStore'
import { usePhone } from './live/usePhone'
import { useWorld } from './live/useWorld'
import { canOperate, visitor } from './live/access'
import { download } from './download'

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
  { type: 'cabinet', label: 'Cabinet' },
  { type: 'robot_cell', label: 'Robot Cell' },
  { type: 'pipe_rack', label: 'Pipe/Cable Rack' },
  { type: 'agv', label: 'Coil AGV' },
  { type: 'control_pulpit', label: 'Control Pulpit' },
  { type: 'line_gantry', label: 'Line Gantry' },
  { type: 'surge_arrester', label: 'Surge Arresters' },
  { type: 'disconnector', label: 'Disconnector' },
  { type: 'instrument_transformer', label: 'CT/VT' },
  { type: 'switchgear_panel', label: 'Switchgear Panel' },
  { type: 'sst', label: 'SST (72 modules)' },
  { type: 'battery_container', label: 'Battery Container' },
  { type: 'server_rack', label: 'Server Rack' },
  { type: 'cdu', label: 'CDU' },
]

const BRIGHTNESS_KEY = 'forgeworld.brightness'

/** What the selected machine measures now. */
function LiveValues({ id }: { id: string }) {
  const text = useTelemetry((f) => liveValues(f?.equipment[id]).join(' • '))
  return text ? <p style={{ margin: '8px 0 0' }}>{text}</p> : null
}

export default function App() {
  const phone = usePhone()
  const [phoneTab, setPhoneTab] = useState<PhoneTab>('view')
  const [chosenView, setViewMode] = useState<StudioViewMode>('metallic')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [gizmoMode, setGizmoMode] = useState<GizmoMode>(canOperate ? 'translate' : 'off')
  const [activeCamera, setActiveCamera] = useState<CameraBookmark | null>(null)
  const [showLabels, setShowLabels] = useState(true)
  const [showBounds, setShowBounds] = useState(false)
  const [brightness, setBrightness] = useState(
    () => Number(localStorage.getItem(BRIGHTNESS_KEY)) || 1
  )
  const [useBlenderGlbs, setUseBlenderGlbs] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const [sidePanel, setSidePanel] = useState<'hmi' | 'coils' | 'sst' | 'detector' | 'agent' | null>(null)
  // Once opened it stays mounted while hidden, so the chat is not lost.
  const [agentUsed, setAgentUsed] = useState(false)
  const isTwin = useIsTwin()
  // A data center has no strip and so no tension to show.
  const isDatacenter = usePlantKind() === 'datacenter'
  const viewModes = isDatacenter ? VIEW_MODES.filter((m) => m !== 'tension') : VIEW_MODES
  const viewMode = viewModes.includes(chosenView) ? chosenView : 'metallic'
  const liveSource = useLiveSource()
  const isPlant = liveSource === 'plant'
  const plantSilent = useWaitingMessage() !== null && isPlant
  // The HMI belongs to the simulation.
  const openPanel =
    sidePanel === 'agent' || (sidePanel === 'sst' || sidePanel === 'detector' ? isDatacenter : isTwin && !(isPlant && sidePanel === 'hmi')) ? sidePanel : null
  const modelInputRef = useRef<HTMLInputElement | null>(null)
  const [modelImport, setModelImport] = useState<{ file: File; worldId: string } | null>(null)
  const csvInputRef = useRef<HTMLInputElement | null>(null)
  const canvasStateRef = useRef<RootState | null>(null)

  const handleViewerCommand = (msg: any, reply: (msg: unknown) => void) => {
    // An agent's cameras and screenshots are for the Studio on a computer.
    if (phone) return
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
    fromHub,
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
    selectSource,
    running,
    toggleRunning,
    setControls,
    send: sendToSim,
  } = useSimulation(world, fromHub, setNotice, phone)

  // Frame each world with its own first camera when switching.
  const shownWorldId = useRef(world.id)
  useEffect(() => {
    if (shownWorldId.current === world.id) return
    shownWorldId.current = world.id
    setSelectedId(null)
    if (world.cameras[0]) setActiveCamera({ ...world.cameras[0] })
  }, [world.id, world.cameras])

  useEffect(() => {
    if (!canOperate) return
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'z') {
        e.preventDefault()
        undo()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [undo])

  const validation = useMemo(() => validateWorld(world), [world])
  const selectedEquip = useMemo(
    () => world.equipment.find((e) => e.id === selectedId) ?? null,
    [world.equipment, selectedId]
  )
  const selectedGlbUrl = selectedEquip?.asset?.glbUrl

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

  const handleModelImported = (model: ImportedModel, target: string | null) => {
    const { worldId } = modelImport!
    setModelImport(null)
    if (worldId !== world.id) {
      setNotice(`"${model.name}" was not added, because another world was opened meanwhile. Import it again.`)
      return
    }
    const size = model.size && `${model.size.map((v) => v.toFixed(2)).join(' × ')} m`
    if (target) {
      const machine = world.equipment.find((e) => e.id === target)
      if (!machine) {
        setNotice(`"${model.name}" was saved, but the machine it was for is no longer in this world.`)
        return
      }
      updateWorld((prev) => ({
        ...prev,
        equipment: prev.equipment.map((e) =>
          e.id === target ? { ...e, asset: { ...e.asset, glbUrl: model.url } } : e
        ),
      }))
      setNotice(
        `${machine.name} now shows "${model.name}"${size ? ` (${size})` : ''}. Its own size, used for collisions, is still ${machine.dimensions.join(' × ')} m.`
      )
      return
    }
    const id = `model_${Date.now()}`
    updateWorld((prev) => ({
      ...prev,
      equipment: [
        ...prev.equipment,
        {
          id,
          name: model.name,
          archetype: 'generic_machine',
          position: [0, 0, 2],
          rotation: [0, 0, 0],
          scale: [1, 1, 1],
          dimensions: model.size ?? [...ARCHETYPE_DEFAULT_DIMENSIONS.generic_machine],
          ports: [],
          asset: { glbUrl: model.url },
          params: {},
          metadata: { createdIn: 'studio' },
        },
      ],
    }))
    setSelectedId(id)
    setNotice(
      size
        ? `Added "${model.name}", ${size} (width × height × depth). Check the size, then move it into place.`
        : `Added "${model.name}", but its size could not be read, so its box is only a guess.`
    )
  }

  const handleToggleSelectedGlb = useCallback(() => {
    if (!selectedId) return
    const showProcedural = Boolean(selectedGlbUrl)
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
  }, [selectedId, selectedGlbUrl, updateWorld])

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

  const handleExportJson = () =>
    download(
      `${world.id}.world.json`,
      new Blob([JSON.stringify(world, null, 2)], { type: 'application/json' })
    )

  const [showDrawing, setShowDrawing] = useState(true)
  const [floorPick, setFloorPick] = useState<Parameters<PickFloor>[0]>(null)
  const pickFloor = useCallback<PickFloor>((onPick) => {
    if (onPick) setSelectedId(null)
    setFloorPick(() => onPick)
  }, [])

  const [exporting, setExporting] = useState(false)
  const handleExportPlant = async () => {
    setExporting(true)
    // The selected machine is drawn in blue. Give the 3D view a moment to paint it normally.
    setSelectedId(null)
    await new Promise((resolve) => setTimeout(resolve, 100))
    try {
      const plant = canvasStateRef.current?.scene.getObjectByName(PLANT)
      if (!plant) throw new Error('the 3D view is not ready')
      download(`${world.id}.glb`, await plantToGlb(plant, world))
    } catch (e) {
      setNotice(`Could not export the plant: ${(e as Error).message}`)
    } finally {
      setExporting(false)
    }
  }

  return (
    <div className={phone ? `studio-shell phone tab-${phoneTab}` : `studio-shell ${openPanel ? 'with-side-panel' : ''} ${openPanel === 'agent' ? 'with-agent' : ''}`}>
      <div className="studio-canvas">
        <Canvas
          shadows
          dpr={[1, 2]}
          // Saves the phone's battery while the coil charts cover the 3D view.
          frameloop={phone && phoneTab === 'coils' ? 'never' : 'always'}
          onCreated={(state) => {
            canvasStateRef.current = state
          }}
          camera={{ position: [28, 22, 34], fov: 42, near: 0.2, far: 500 }}
        >
          {phone && <PhoneCamera />}
          <WorldScene
            world={world}
            validation={validation}
            useBlenderGlbs={useBlenderGlbs}
            viewMode={viewMode}
            selectedId={selectedId}
            gizmoMode={phone ? 'off' : gizmoMode}
            activeCamera={activeCamera}
            running={running}
            showLabels={showLabels}
            showBounds={showBounds}
            showDrawing={showDrawing}
            onPickFloor={floorPick}
            brightness={brightness}
            onSelect={setSelectedId}
            onTransformEquipment={handleTransformEquipment}
          />
        </Canvas>
      </div>

      {phone && (
        <PhoneScreen
          world={world}
          tab={phoneTab}
          onTab={setPhoneTab}
          connected={hubConnected && simConnected}
          notice={notice}
          onDismissNotice={() => setNotice(null)}
          selected={selectedEquip}
          onSelect={setSelectedId}
          activeCamera={activeCamera}
          onCamera={setActiveCamera}
          viewModes={viewModes}
          viewMode={viewMode}
          onViewMode={setViewMode}
          showLabels={showLabels}
          onLabels={setShowLabels}
        />
      )}

      {!phone && <div className="studio-hud">
        {/* TOP BAR */}
        <header className="topbar">
          <div className="brand">
            <div className="brand-badge">
              <Box size={18} />
            </div>
            <div>
              {canOperate && worldIds.length > 1 ? (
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
            <span className={`sync-pill ${simConnected && !plantSilent ? 'online' : 'offline'}`}>
              <Activity size={12} />
              {simConnected ? (plantSilent ? 'No Plant Data' : isPlant ? 'Plant Live' : 'Sim Live') : 'Sim Offline'}
            </span>
            {visitor && (
              <span className="sync-pill online" title={`Signed in as ${visitor.login}`}>
                <Eye size={12} /> {canOperate ? 'Remote' : 'View Only'}
              </span>
            )}
            {canOperate && simConnected && liveSource && (
              <div className="segmented" role="group" aria-label="Source of the live values">
                {(['simulation', 'plant'] as const).map((source) => (
                  <button
                    key={source}
                    type="button"
                    className={`seg-btn ${liveSource === source ? `active ${source}` : ''}`}
                    onClick={() => selectSource(source)}
                    title={
                      source === 'plant'
                        ? 'Show live values of the real plant over OPC UA. It can only be viewed'
                        : 'Show the simulated mill'
                    }
                  >
                    {source === 'plant' ? 'Plant' : 'Simulation'}
                  </button>
                ))}
              </div>
            )}
          </div>

          <div className="toolbar">
            {canOperate && <>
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
            </>}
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
            {canOperate && !isPlant && (
              <button type="button" className="btn" onClick={toggleRunning}>
                {running ? <Pause size={14} /> : <Play size={14} />}
                {running ? 'Pause' : 'Play'}
              </button>
            )}
            {isTwin && (
              <>
                {canOperate && !isPlant && <button
                  type="button"
                  className={`btn ${openPanel === 'hmi' ? 'active' : ''}`}
                  onClick={() => setSidePanel((p) => (p === 'hmi' ? null : 'hmi'))}
                  title="Open the mill HMI beside the 3D factory. Both show the same process"
                >
                  <MonitorCog size={14} /> Mill HMI
                </button>}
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
            {isDatacenter && (
              <button
                type="button"
                className={`btn ${openPanel === 'sst' ? 'active' : ''}`}
                onClick={() => setSidePanel((p) => (p === 'sst' ? null : 'sst'))}
                title="Test the SST, the battery converter and the whole data center, and watch the cases in the 3D view"
              >
                <FlaskConical size={14} /> System Tests
              </button>
            )}
            {isDatacenter && (
              <button
                type="button"
                className={`btn ${openPanel === 'detector' ? 'active' : ''}`}
                onClick={() => setSidePanel((p) => (p === 'detector' ? null : 'detector'))}
                title="What the neural fault detector sees in the live data center, and its training"
              >
                <BrainCircuit size={14} /> Fault Detector
              </button>
            )}
            {canOperate && <button
              type="button"
              className={`btn ${openPanel === 'agent' ? 'active' : ''}`}
              onClick={() => {
                setAgentUsed(true)
                setSidePanel((p) => (p === 'agent' ? null : 'agent'))
              }}
              title="Ask questions or request changes in plain language"
            >
              <Bot size={14} /> Agent
            </button>}
            <div className="segmented" role="group" aria-label="3D overlay mode">
              {viewModes.map((m) => (
                <button
                  key={m}
                  type="button"
                  className={`seg-btn ${viewMode === m ? 'active' : ''}`}
                  onClick={() => setViewMode(m)}
                >
                  {VIEW_NAMES[m]}
                </button>
              ))}
            </div>
            {viewMode !== 'metallic' && <ViewLegend view={viewMode} />}
            <button
              type="button"
              className={`btn ${useBlenderGlbs ? 'active' : ''}`}
              onClick={() => setUseBlenderGlbs((v) => !v)}
              title="Show Blender .glb models instead of the built-in shapes (this view only)"
            >
              <Sparkles size={14} /> {useBlenderGlbs ? 'Blender GLB: ON' : 'Use Blender GLBs'}
            </button>
            {canOperate && <>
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
            <input
              ref={modelInputRef}
              type="file"
              accept={MODEL_FILES}
              aria-label="3D model file"
              style={{ display: 'none' }}
              onChange={(e) => {
                const f = e.target.files?.[0]
                if (f) setModelImport({ file: f, worldId: world.id })
                e.target.value = ''
              }}
            />
            <button
              type="button"
              className="btn"
              onClick={() => modelInputRef.current?.click()}
              title="Add a STEP, IGES or GLB model as a new machine, or use it for the selected one"
            >
              <Box size={14} /> Import 3D Model
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => void handleExportPlant()}
              disabled={exporting}
              title="Save the whole plant, as it looks now, as one GLB file for Blender and other 3D programs"
            >
              <Download size={14} /> {exporting ? 'Exporting…' : 'Export 3D Plant'}
            </button>
            <button type="button" className="btn primary" onClick={handleExportJson}>
              <Download size={14} /> Export World JSON
            </button>
            </>}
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
          {modelImport && (
            <ModelImport
              key={`${modelImport.file.name}/${modelImport.file.lastModified}`}
              file={modelImport.file}
              selected={selectedEquip}
              onDone={handleModelImported}
              onClose={() => setModelImport(null)}
            />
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

          {canOperate && <FloorDrawingCard
            world={world}
            shown={showDrawing}
            onShow={setShowDrawing}
            onChange={(drawing) => updateWorld((prev) => ({ ...prev, drawing }))}
            pickFloor={pickFloor}
          />}

          {canOperate && <section className="card">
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
          </section>}

          {selectedEquip && (
            <section className="card">
              <div className="card-title space-between">
                <span>Selected: {selectedEquip.name}</span>
                {canOperate && <button
                  type="button"
                  className="btn danger-icon"
                  onClick={handleDeleteSelected}
                  title="Delete equipment"
                >
                  <Trash2 size={13} />
                </button>}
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
              <LiveValues id={selectedEquip.id} />
              {canOperate && <div className="chip-grid" style={{ marginTop: 8 }}>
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
                  onClick={() => modelInputRef.current?.click()}
                  title="Show a STEP, IGES or GLB model for this machine"
                >
                  <Upload size={11} style={{ marginRight: 4 }} />
                  Upload model
                </button>
              </div>}
            </section>
          )}
        </aside>

        <SstTestBanner send={sendToSim} />

        {/* BOTTOM LIVE SCADA TELEMETRY STRIP */}
        <ScadaTelemetryBar
          selectedId={selectedId}
          onSelectEquipment={setSelectedId}
        />
      </div>}

      {!phone && openPanel === 'hmi' && <iframe className="side-panel" src={HMI_URL} title="Hot strip mill HMI" />}
      {!phone && openPanel === 'coils' && <CoilQuality onClose={() => setSidePanel(null)} />}
      {!phone && openPanel === 'sst' && <SystemTests send={sendToSim} onClose={() => setSidePanel(null)} />}
      {!phone && openPanel === 'detector' && <FaultDetector onClose={() => setSidePanel(null)} />}
      {agentUsed && <AgentPanel hidden={phone || openPanel !== 'agent'} datacenter={isDatacenter} onClose={() => setSidePanel(null)} />}
    </div>
  )
}
