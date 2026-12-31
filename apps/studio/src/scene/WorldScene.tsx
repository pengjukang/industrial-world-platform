import { memo, useEffect, useMemo, useRef, useState } from 'react'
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
import { FlowEdge3D, type StudioViewMode } from './FlowEdge3D'
import { useIsTwin } from '../live/telemetryStore'
import { lighten } from './lighten'
import { MillProcess3D } from './MillProcess3D'

export type GizmoMode = 'off' | 'translate' | 'rotate'

interface WorldSceneProps {
  world: WorldDocument
  localGlbs: Record<string, string>
  validation: ValidationReport
  useBlenderGlbs: boolean
  viewMode: StudioViewMode
  selectedId: string | null
  gizmoMode: GizmoMode
  activeCamera: CameraBookmark | null
  running: boolean
  showLabels: boolean
  showBounds: boolean
  /** Scales every light; 1 is normal. */
  brightness: number
  onSelect: (id: string | null) => void
  onTransformEquipment: (id: string, position: Vec3, rotation: Vec3) => void
}

export const WorldScene = memo(function WorldScene({
  world,
  localGlbs,
  validation,
  useBlenderGlbs,
  viewMode,
  selectedId,
  gizmoMode,
  activeCamera,
  running,
  showLabels,
  showBounds,
  brightness,
  onSelect,
  onTransformEquipment,
}: WorldSceneProps) {
  const orbitRef = useRef<OrbitControlsImpl>(null)
  const { camera, scene } = useThree()
  const isTwin = useIsTwin()
  const desiredPos = useRef(new THREE.Vector3(28, 22, 34))
  const desiredTarget = useRef(new THREE.Vector3(0, 2, 2))
  const animatingCam = useRef(false)

  useEffect(() => {
    if (!activeCamera) return
    desiredPos.current.set(...activeCamera.position)
    desiredTarget.current.set(...activeCamera.target)
    animatingCam.current = true
  }, [activeCamera])

  useFrame((_, delta) => {
    if (!animatingCam.current || !orbitRef.current) return
    const alpha = 1 - Math.exp(-delta * 5)
    camera.position.lerp(desiredPos.current, alpha)
    orbitRef.current.target.lerp(desiredTarget.current, alpha)
    orbitRef.current.update()
    if (
      camera.position.distanceTo(desiredPos.current) < 0.08 &&
      orbitRef.current.target.distanceTo(desiredTarget.current) < 0.08
    ) {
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
        position={[24, 34, 22]}
        intensity={2.6 * brightness}
        color="#f8fafc"
        castShadow
        shadow-mapSize={[2048, 2048]}
        shadow-camera-left={-45}
        shadow-camera-right={45}
        shadow-camera-top={40}
        shadow-camera-bottom={-40}
        shadow-camera-near={2}
        shadow-camera-far={110}
        shadow-bias={-0.0004}
      />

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
            localGlbs[`${world.id}/${node.id}`] ??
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
      {world.flows.map((flow) => (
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
        maxDistance={95}
        onStart={() => {
          animatingCam.current = false
        }}
      />
    </>
  )
})
