import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useFrame, useThree } from '@react-three/fiber'
import {
  Environment,
  Grid,
  Lightformer,
  OrbitControls,
  TransformControls,
} from '@react-three/drei'
import * as THREE from 'three'
import type { OrbitControls as OrbitControlsImpl } from 'three-stdlib'
import type {
  CameraBookmark,
  EquipmentNode,
  ValidationReport,
  Vec3,
  WorldDocument,
} from '@forgeworld/schema'
import { BuildingBay3D } from './BuildingBay3D'
import { EquipmentMesh3D } from './EquipmentMesh3D'
import { FloorDrawing3D, FloorPicker } from './FloorDrawing3D'
import { FlowEdge3D } from './FlowEdge3D'
import { RoutedFlow3D } from './RoutedFlow3D'
import { FaultEffects3D } from './FaultEffects3D'
import type { StudioViewMode } from './viewColors'
import { useIsTwin } from '../live/telemetryStore'
import { LabelLayout } from './LabelLayout'
import { lighten } from './lighten'
import { looksStraightDown, planView, type Insets } from './planView'
import { MillProcess3D } from './MillProcess3D'
import { PLANT } from './plantExport'

export type GizmoMode = 'off' | 'translate' | 'rotate'

interface WorldSceneProps {
  world: WorldDocument
  validation: ValidationReport
  useBlenderGlbs: boolean
  viewMode: StudioViewMode
  selectedId: string | null
  gizmoMode: GizmoMode
  activeCamera: CameraBookmark | null
  running: boolean
  showLabels: boolean
  showBounds: boolean
  showDrawing: boolean
  /** When set, the next click picks a point on the floor instead of selecting a machine. */
  onPickFloor: ((x: number, z: number) => void) | null
  /** Scales every light; 1 is normal. */
  brightness: number
  onSelect: (id: string | null) => void
  onTransformEquipment: (id: string, position: Vec3, rotation: Vec3) => void
}

/** How much of the 3D view the Studio's panels cover. */
function panelInsets(canvas: HTMLElement): Insets {
  const view = canvas.getBoundingClientRect()
  const panel = (name: string) => document.querySelector(name)?.getBoundingClientRect()
  return {
    left: Math.max(0, (panel('.sidebar')?.right ?? view.left) - view.left),
    right: 0,
    top: Math.max(0, (panel('.topbar')?.bottom ?? view.top) - view.top),
    bottom: Math.max(0, view.bottom - (panel('.scada-bar')?.top ?? view.bottom)),
  }
}

export const WorldScene = memo(function WorldScene({
  world,
  validation,
  useBlenderGlbs,
  viewMode,
  selectedId,
  gizmoMode,
  activeCamera,
  running,
  showLabels,
  showBounds,
  showDrawing,
  onPickFloor,
  brightness,
  onSelect: select,
  onTransformEquipment,
}: WorldSceneProps) {
  const picking = Boolean(onPickFloor)
  const onSelect = useCallback((id: string | null) => void (picking || select(id)), [picking, select])
  const orbitRef = useRef<OrbitControlsImpl>(null)
  const { camera, scene, gl } = useThree()
  const isTwin = useIsTwin()
  const desiredPos = useRef(new THREE.Vector3(28, 22, 34))
  const desiredTarget = useRef(new THREE.Vector3(0, 2, 2))
  const animatingCam = useRef(false)
  const worldRef = useRef(world)
  worldRef.current = world

  useEffect(() => {
    if (!activeCamera) return
    const fitted =
      looksStraightDown(activeCamera) && camera instanceof THREE.PerspectiveCamera
        ? planView(worldRef.current, gl.domElement.getBoundingClientRect(), panelInsets(gl.domElement), camera.fov)
        : null
    const { position, target } = fitted ?? activeCamera
    desiredPos.current.set(...position)
    desiredTarget.current.set(...target)
    animatingCam.current = true
  }, [activeCamera, camera, gl])

  useFrame((_, delta) => {
    // From high above, the haze would cover the whole plant.
    if (scene.fog instanceof THREE.Fog) {
      const clear = Math.max(0, camera.position.y - 40)
      scene.fog.near = world.campus.fogNear + clear
      scene.fog.far = world.campus.fogFar + clear
    }
    if (!animatingCam.current || !orbitRef.current) return
    const alpha = 1 - Math.exp(-delta * 5)
    camera.position.lerp(desiredPos.current, alpha)
    orbitRef.current.target.lerp(desiredTarget.current, alpha)
    orbitRef.current.update()
    if (
      camera.position.distanceTo(desiredPos.current) < 0.08 &&
      orbitRef.current.target.distanceTo(desiredTarget.current) < 0.08
    ) {
      camera.position.copy(desiredPos.current)
      orbitRef.current.target.copy(desiredTarget.current)
      orbitRef.current.update()
      animatingCam.current = false
    }
  })

  const equipById = useMemo(() => {
    const map = new Map<string, EquipmentNode>()
    world.equipment.forEach((e) => map.set(e.id, e))
    return map
  }, [world.equipment])

  const errorIds = useMemo(() => {
    const set = new Set<string>()
    for (const issue of validation.issues) {
      if (issue.severity === 'error') {
        issue.equipmentIds.forEach((id) => set.add(id))
      }
    }
    return set
  }, [validation])

  // Looked up after mounting, so equipment that was just added gets its gizmo too.
  const [selectedObj, setSelectedObj] = useState<THREE.Object3D | null>(null)
  useEffect(() => {
    setSelectedObj((selectedId && scene.getObjectByName(`eq_${selectedId}`)) || null)
  }, [scene, selectedId, world.equipment])

  const haze = lighten(world.campus.groundColor, 0.12)
  // The shadows reach over sites deeper than a single hall.
  const shade = Math.max(1, world.campus.size[1] / 65)

  return (
    <>
      <color attach="background" args={[haze]} />
      <fog
        attach="fog"
        args={[haze, world.campus.fogNear, world.campus.fogFar]}
      />

      <Environment resolution={256} frames={1} environmentIntensity={1.6 * brightness}>
        <Lightformer
          form="rect"
          intensity={2.2}
          position={[0, 18, 0]}
          rotation={[Math.PI / 2, 0, 0]}
          scale={[50, 18, 1]}
          color="#e2eeff"
        />
        <Lightformer
          form="rect"
          intensity={1.3}
          position={[-24, 10, 16]}
          rotation={[0, Math.PI / 3, 0]}
          scale={[18, 6, 1]}
          color="#93c5fd"
        />
        <Lightformer
          form="rect"
          intensity={1.2}
          position={[24, 8, -16]}
          rotation={[0, -Math.PI * 0.75, 0]}
          scale={[18, 6, 1]}
          color="#fde68a"
        />
      </Environment>

      <ambientLight intensity={0.8 * brightness} color="#cbd5e1" />
      <hemisphereLight args={['#dbeafe', '#64748b']} intensity={1.1 * brightness} />
      <directionalLight
        position={[24 * shade, 34 * shade, 22 * shade]}
        intensity={2.6 * brightness}
        color="#f8fafc"
        castShadow
        shadow-mapSize={[2048, 2048]}
        shadow-camera-left={-45 * shade}
        shadow-camera-right={45 * shade}
        shadow-camera-top={40 * shade}
        shadow-camera-bottom={-40 * shade}
        shadow-camera-near={2}
        shadow-camera-far={110 * shade}
        shadow-bias={-0.0004}
      />

      <Grid
        position={[0, 0.005, 0]}
        args={[world.campus.size[0], world.campus.size[1]]}
        cellSize={2}
        cellThickness={0.5}
        cellColor="#475569"
        sectionSize={10}
        sectionThickness={1}
        sectionColor="#64748b"
        fadeDistance={85}
        fadeStrength={1.5}
      />

      {showDrawing && world.drawing && <FloorDrawing3D drawing={world.drawing} />}
      {onPickFloor && <FloorPicker onPick={onPickFloor} />}

      {/* Everything in here is part of the exported plant */}
      <group name={PLANT}>
        {/* Campus Ground */}
        <mesh
          rotation={[-Math.PI / 2, 0, 0]}
          position={[0, -0.02, 0]}
          receiveShadow
          onClick={() => onSelect(null)}
        >
          <planeGeometry args={[world.campus.size[0], world.campus.size[1]]} />
          <meshStandardMaterial color="#2a3340" roughness={0.95} metalness={0} />
        </mesh>

        {/* Industrial Buildings / Bays */}
        {world.buildings.map((bay) => (
          <BuildingBay3D
            key={bay.id}
            bay={bay}
            running={running && !isTwin}
            showLabels={showLabels}
          />
        ))}

        {/* Equipment Nodes */}
        {world.equipment.map((node) => (
          <EquipmentMesh3D
            key={node.id}
            node={node}
            glbUrl={
              node.asset?.glbUrl ??
              (useBlenderGlbs && node.archetype !== 'generic_machine'
                ? `/models/${node.archetype}.glb`
                : undefined)
            }
            selected={node.id === selectedId}
            hasError={errorIds.has(node.id)}
            viewMode={viewMode}
            running={running}
            showLabels={showLabels}
            showBounds={showBounds}
            onSelect={onSelect}
          />
        ))}

        {/* Flow Edges */}
        {world.flows.map((flow) => flow.path ? (
          <RoutedFlow3D key={flow.id} flow={flow} equipById={equipById} running={running} />
        ) : (
          <FlowEdge3D
            key={flow.id}
            flow={flow}
            equipById={equipById}
            viewMode={viewMode}
            running={running}
          />
        ))}

        {/* Slabs, strip, water and coil of the hot strip mill, placed from the live process */}
        <MillProcess3D world={world} />
      </group>

      <FaultEffects3D equipById={equipById} />

      {showLabels && <LabelLayout />}

      {/* Interactive 3D Transform Gizmo for Co-Design */}
      {selectedId && selectedObj && gizmoMode !== 'off' && (
        <TransformControls
          object={selectedObj}
          mode={gizmoMode}
          onMouseDown={() => {
            if (orbitRef.current) orbitRef.current.enabled = false
          }}
          onMouseUp={() => {
            if (orbitRef.current) orbitRef.current.enabled = true
            const node = equipById.get(selectedId)
            if (!node) return
            const p = selectedObj.position
            const r = selectedObj.rotation
            const position: Vec3 = [
              Number(p.x.toFixed(2)),
              Number(Math.max(0, p.y).toFixed(2)),
              Number(p.z.toFixed(2)),
            ]
            const rotation: Vec3 = [
              Number(r.x.toFixed(3)),
              Number(r.y.toFixed(3)),
              Number(r.z.toFixed(3)),
            ]
            selectedObj.position.set(...position)
            // A click on the gizmo without a drag is not an edit.
            const moved = (a: Vec3, b: Vec3) => a.some((v, i) => Math.abs(v - b[i]) > 0.005)
            if (moved(position, node.position) || moved(rotation, node.rotation)) {
              onTransformEquipment(selectedId, position, rotation)
            }
          }}
        />
      )}

      <OrbitControls
        ref={orbitRef}
        makeDefault
        enableDamping
        dampingFactor={0.08}
        maxPolarAngle={Math.PI / 2 - 0.04}
        minDistance={4}
        maxDistance={300}
        onStart={() => {
          animatingCam.current = false
        }}
      />
    </>
  )
})
