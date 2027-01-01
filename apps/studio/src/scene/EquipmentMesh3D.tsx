import { Component, Suspense, memo, useMemo, useRef, type ReactNode } from 'react'
import { useFrame } from '@react-three/fiber'
import { Html, useGLTF } from '@react-three/drei'
import * as THREE from 'three'
import type { EquipmentNode } from '@forgeworld/schema'
import { telemetryStore, useTelemetry } from '../live/telemetryStore'
import { labelValue } from '../live/liveValues'
import { POWER_ARCHETYPES, PowerEquipment3D } from './PowerEquipment3D'
import { SCREEN_ONLY } from './plantExport'
import { viewColor, type ColoredView, type StudioViewMode } from './viewColors'

interface EquipmentMesh3DProps {
  node: EquipmentNode
  glbUrl?: string
  selected: boolean
  hasError: boolean
  viewMode: StudioViewMode
  running: boolean
  showLabels: boolean
  showBounds: boolean
  onSelect: (id: string) => void
}

/** Shows the fallback when a model is missing or broken, instead of losing the whole page. */
export class GlbErrorBoundary extends Component<
  { fallback: ReactNode; children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    return this.state.failed ? this.props.fallback : this.props.children
  }
}

function GlbEquipment({ url }: { url: string }) {
  const gltf = useGLTF(url)
  const model = useMemo(() => {
    const copy = gltf.scene.clone()
    copy.traverse((o) => {
      o.castShadow = true
      o.receiveShadow = true
    })
    return copy
  }, [gltf.scene])
  return <primitive object={model} />
}

/** A 762 mm mandrel inside the built-in 0.88 m radius coil shape. */
const BARE_MANDREL_SCALE = 0.381 / 0.88

const ProceduralArchetype = memo(function ProceduralArchetype({
  node,
  selected,
  running,
}: {
  node: EquipmentNode
  selected: boolean
  running: boolean
}) {
  const spinRefA = useRef<THREE.Mesh>(null)
  const spinRefB = useRef<THREE.Mesh>(null)
  const agvRef = useRef<THREE.Group>(null)
  const waterRef = useRef<THREE.Group>(null)
  const [w, h, d] = node.dimensions
  const frameColor = selected ? '#2563eb' : '#566780'

  useFrame((state, delta) => {
    const twin = telemetryStore.isTwin()
    // The process view draws the real coil and water, so hide the built-in ones.
    if (waterRef.current) waterRef.current.visible = !twin
    if (node.archetype === 'coiler' && spinRefA.current) {
      const s = twin ? BARE_MANDREL_SCALE : 1
      spinRefA.current.scale.set(s, 1, s)
    }
    if (!running) return
    let step = Math.min(delta, 0.05) * 2.2
    if (twin) {
      // Rolls turn only while the process moves material through this machine.
      const speed = telemetryStore.get()?.equipment[node.id]?.speed_ms ?? 0
      if (speed === 0) return
      step = Math.min(delta, 0.05) * THREE.MathUtils.clamp(speed * 2, -14, 14)
    }
    if (spinRefA.current) spinRefA.current.rotation.y += step
    if (spinRefB.current) spinRefB.current.rotation.y -= step
    if (agvRef.current) {
      const range = Number(node.params?.patrolRangeM ?? 6.5)
      agvRef.current.position.x = Math.sin(state.clock.elapsedTime * 0.45) * range
    }
  })

  switch (node.archetype) {
    case 'mill_stand_4hi':
      return (
        <group>
          <mesh position={[0, 0.18, 0]} castShadow receiveShadow>
            <boxGeometry args={[w, 0.36, d]} />
            <meshStandardMaterial color="#3b4a60" roughness={0.6} metalness={0.3} />
          </mesh>
          {[-d * 0.36, d * 0.36].map((z) => (
            <group key={z} position={[0, 0, z]}>
              <mesh position={[-w * 0.24, h * 0.42, 0]} castShadow>
                <boxGeometry args={[w * 0.24, h * 0.72, 0.44]} />
                <meshStandardMaterial color={frameColor} roughness={0.42} metalness={0.3} />
              </mesh>
              <mesh position={[w * 0.24, h * 0.42, 0]} castShadow>
                <boxGeometry args={[w * 0.24, h * 0.72, 0.44]} />
                <meshStandardMaterial color={frameColor} roughness={0.42} metalness={0.3} />
              </mesh>
              <mesh position={[0, h * 0.8, 0]} castShadow>
                <boxGeometry args={[w * 0.78, 0.5, 0.5]} />
                <meshStandardMaterial color={frameColor} roughness={0.4} metalness={0.3} />
              </mesh>
              <mesh position={[0, h * 0.92, 0]} castShadow>
                <cylinderGeometry args={[0.2, 0.22, 0.68, 18]} />
                <meshStandardMaterial color="#d97706" roughness={0.35} metalness={0.55} />
              </mesh>
            </group>
          ))}
          <mesh position={[0, 0.94, 0]} rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.42, 0.42, d * 0.66, 24]} />
            <meshStandardMaterial color="#64748b" roughness={0.28} metalness={0.9} />
          </mesh>
          <mesh ref={spinRefA} position={[0, 1.59, 0]} rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.21, 0.21, d * 0.72, 20]} />
            <meshStandardMaterial color="#e2e8f0" roughness={0.14} metalness={0.96} />
          </mesh>
          <mesh ref={spinRefB} position={[0, 2.05, 0]} rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.21, 0.21, d * 0.72, 20]} />
            <meshStandardMaterial color="#e2e8f0" roughness={0.14} metalness={0.96} />
          </mesh>
          <mesh position={[0, 2.7, 0]} rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.42, 0.42, d * 0.66, 24]} />
            <meshStandardMaterial color="#64748b" roughness={0.28} metalness={0.9} />
          </mesh>
        </group>
      )

    case 'coiler':
      return (
        <group>
          <mesh position={[0, 0.18, 0]} castShadow receiveShadow>
            <boxGeometry args={[w, 0.36, d]} />
            <meshStandardMaterial color="#3b4a60" roughness={0.6} metalness={0.3} />
          </mesh>
          <mesh position={[0, 1.25, d * 0.38]} castShadow>
            <boxGeometry args={[w * 0.72, 1.8, 0.8]} />
            <meshStandardMaterial color={frameColor} roughness={0.48} metalness={0.3} />
          </mesh>
          <mesh ref={spinRefA} position={[0, 1.52, -0.08]} rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.88, 0.88, d * 0.54, 32]} />
            <meshStandardMaterial color="#cbd5e1" roughness={0.22} metalness={0.94} />
          </mesh>
        </group>
      )

    case 'furnace':
      return (
        <group>
          <mesh position={[0, h * 0.48, 0]} castShadow receiveShadow>
            <boxGeometry args={[w, h * 0.86, d]} />
            <meshStandardMaterial
              color={selected ? '#2563eb' : '#71829b'}
              roughness={0.55}
              metalness={0.3}
            />
          </mesh>
          <mesh position={[0, h * 0.42, d / 2 + 0.02]}>
            <boxGeometry args={[w * 0.72, 0.42, 0.04]} />
            <meshStandardMaterial color="#fb923c" emissive="#ea580c" emissiveIntensity={2.2} />
          </mesh>
          {[-w * 0.25, w * 0.25].map((x) => (
            <mesh key={x} position={[x, h * 1.05, 0]} castShadow>
              <cylinderGeometry args={[0.35, 0.42, 1.5, 16]} />
              <meshStandardMaterial color="#475569" roughness={0.45} metalness={0.8} />
            </mesh>
          ))}
        </group>
      )

    case 'conveyor':
      return (
        <group>
          <mesh position={[0, h * 0.82, 0]} castShadow receiveShadow>
            <boxGeometry args={[w, 0.26, d]} />
            <meshStandardMaterial
              color={selected ? '#2563eb' : '#71829b'}
              roughness={0.45}
              metalness={0.3}
            />
          </mesh>
          {[-w * 0.42, 0, w * 0.42].map((x) => (
            <mesh key={x} position={[x, h * 0.4, 0]} castShadow>
              <boxGeometry args={[0.22, h * 0.8, d * 0.88]} />
              <meshStandardMaterial color="#566780" roughness={0.55} metalness={0.3} />
            </mesh>
          ))}
        </group>
      )

    case 'tank':
      return (
        <group>
          <mesh position={[0, h * 0.5, 0]} castShadow receiveShadow>
            <cylinderGeometry args={[w * 0.46, w * 0.48, h * 0.92, 28]} />
            <meshStandardMaterial
              color={selected ? '#38bdf8' : '#64748b'}
              roughness={0.32}
              metalness={0.86}
            />
          </mesh>
          <mesh position={[0, h * 0.96, 0]}>
            <sphereGeometry args={[w * 0.46, 24, 12, 0, Math.PI * 2, 0, Math.PI / 2]} />
            <meshStandardMaterial color="#94a3b8" roughness={0.28} metalness={0.88} />
          </mesh>
        </group>
      )

    case 'cabinet':
      return (
        <group>
          <mesh position={[0, h * 0.5, 0]} castShadow receiveShadow>
            <boxGeometry args={[w, h, d]} />
            <meshStandardMaterial
              color={selected ? '#2563eb' : '#1e3a5f'}
              roughness={0.42}
              metalness={0.65}
            />
          </mesh>
          <mesh position={[0, h * 0.72, d / 2 + 0.02]}>
            <boxGeometry args={[w * 0.65, 0.35, 0.03]} />
            <meshStandardMaterial color="#38bdf8" emissive="#0284c7" emissiveIntensity={1.5} />
          </mesh>
        </group>
      )

    case 'robot_cell':
      return (
        <group>
          <mesh position={[0, 0.14, 0]} castShadow receiveShadow>
            <boxGeometry args={[w, 0.28, d]} />
            <meshStandardMaterial color="#566780" roughness={0.6} metalness={0.3} />
          </mesh>
          <mesh position={[0, 0.75, 0]} castShadow>
            <cylinderGeometry args={[0.38, 0.48, 0.95, 18]} />
            <meshStandardMaterial color="#f59e0b" roughness={0.38} metalness={0.5} />
          </mesh>
          <mesh ref={spinRefA} position={[0, 1.55, 0]} castShadow>
            <boxGeometry args={[0.34, 1.15, 0.34]} />
            <meshStandardMaterial color="#fbbf24" roughness={0.35} metalness={0.55} />
          </mesh>
        </group>
      )

    case 'mill_stand_6hi':
      return (
        <group>
          <mesh position={[0, 0.19, 0]} castShadow receiveShadow>
            <boxGeometry args={[w, 0.38, d]} />
            <meshStandardMaterial color="#3b4a60" roughness={0.55} metalness={0.3} />
          </mesh>
          {[-d * 0.37, d * 0.37].map((z) => (
            <group key={z} position={[0, 0, z]}>
              <mesh position={[-w * 0.24, h * 0.43, 0]} castShadow>
                <boxGeometry args={[w * 0.24, h * 0.76, 0.48]} />
                <meshStandardMaterial color={frameColor} roughness={0.38} metalness={0.3} />
              </mesh>
              <mesh position={[w * 0.24, h * 0.43, 0]} castShadow>
                <boxGeometry args={[w * 0.24, h * 0.76, 0.48]} />
                <meshStandardMaterial color={frameColor} roughness={0.38} metalness={0.3} />
              </mesh>
              <mesh position={[0, h * 0.83, 0]} castShadow>
                <boxGeometry args={[w * 0.78, 0.56, 0.54]} />
                <meshStandardMaterial color={frameColor} roughness={0.38} metalness={0.3} />
              </mesh>
              <mesh position={[0, h * 0.94, 0]} castShadow>
                <cylinderGeometry args={[0.23, 0.24, 0.78, 20]} />
                <meshStandardMaterial color="#d97706" roughness={0.32} metalness={0.55} />
              </mesh>
            </group>
          ))}
          {/* 6-Hi Roll Stack (Backup + Intermediate + Work) */}
          <mesh position={[0, 0.86, 0]} rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.46, 0.46, d * 0.65, 24]} />
            <meshStandardMaterial color="#64748b" roughness={0.28} metalness={0.9} />
          </mesh>
          <mesh position={[0, 1.61, -0.06]} rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.28, 0.28, d * 0.7, 22]} />
            <meshStandardMaterial color="#94a3b8" roughness={0.22} metalness={0.94} />
          </mesh>
          <mesh ref={spinRefA} position={[0, 2.09, 0]} rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.2, 0.2, d * 0.74, 20]} />
            <meshStandardMaterial color="#e2e8f0" roughness={0.12} metalness={0.98} />
          </mesh>
          <mesh ref={spinRefB} position={[0, 2.51, 0]} rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.2, 0.2, d * 0.74, 20]} />
            <meshStandardMaterial color="#e2e8f0" roughness={0.12} metalness={0.98} />
          </mesh>
          <mesh position={[0, 2.99, 0.06]} rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.28, 0.28, d * 0.7, 22]} />
            <meshStandardMaterial color="#94a3b8" roughness={0.22} metalness={0.94} />
          </mesh>
          <mesh position={[0, 3.74, 0]} rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.46, 0.46, d * 0.65, 24]} />
            <meshStandardMaterial color="#64748b" roughness={0.28} metalness={0.9} />
          </mesh>
        </group>
      )

    case 'descaler':
      // A portal over the roller table with one spray header above the strip and one below.
      return (
        <group>
          <mesh position={[0, 0.17, 0]} castShadow receiveShadow>
            <boxGeometry args={[w, 0.34, d]} />
            <meshStandardMaterial color="#3b4a60" roughness={0.6} metalness={0.3} />
          </mesh>
          {[-d * 0.42, d * 0.42].map((z) => (
            <mesh key={z} position={[0, h * 0.48, z]} castShadow>
              <boxGeometry args={[w * 0.8, h * 0.88, 0.3]} />
              <meshStandardMaterial color={frameColor} roughness={0.44} metalness={0.3} />
            </mesh>
          ))}
          <mesh position={[0, h * 0.94, 0]} castShadow>
            <boxGeometry args={[w, 0.24, d]} />
            <meshStandardMaterial color={frameColor} roughness={0.44} metalness={0.3} />
          </mesh>
          {[1.45, 2.62].map((y) => (
            <group key={y}>
              <mesh position={[0, y, 0]} rotation={[Math.PI / 2, 0, 0]}>
                <cylinderGeometry args={[0.12, 0.12, d * 0.8, 16]} />
                <meshStandardMaterial color="#0284c7" roughness={0.32} metalness={0.68} />
              </mesh>
              {[-0.6, -0.3, 0, 0.3, 0.6].map((z) => (
                <mesh key={z} position={[0, y + (y > 2 ? -0.17 : 0.17), z]}>
                  <boxGeometry args={[0.1, 0.12, 0.08]} />
                  <meshStandardMaterial color="#e2e8f0" roughness={0.2} metalness={0.9} />
                </mesh>
              ))}
            </group>
          ))}
        </group>
      )

    case 'coilbox':
      // Side frames around a cradle; the coil itself comes from the live process.
      return (
        <group>
          <mesh position={[0, 0.18, 0]} castShadow receiveShadow>
            <boxGeometry args={[w, 0.36, d]} />
            <meshStandardMaterial color="#3b4a60" roughness={0.6} metalness={0.3} />
          </mesh>
          {[-d * 0.44, d * 0.44].map((z) => (
            <group key={z} position={[0, 0, z]}>
              {[-w * 0.42, w * 0.42].map((x) => (
                <mesh key={x} position={[x, h * 0.5, 0]} castShadow>
                  <boxGeometry args={[0.28, h * 0.94, 0.3]} />
                  <meshStandardMaterial color={frameColor} roughness={0.44} metalness={0.3} />
                </mesh>
              ))}
              <mesh position={[0, 1.35, 0]} castShadow>
                <boxGeometry args={[w * 0.86, 0.5, 0.26]} />
                <meshStandardMaterial color={frameColor} roughness={0.44} metalness={0.3} />
              </mesh>
              <mesh position={[0, h * 0.96, 0]} castShadow>
                <boxGeometry args={[w * 0.96, 0.24, 0.3]} />
                <meshStandardMaterial color="#d97706" roughness={0.35} metalness={0.55} />
              </mesh>
            </group>
          ))}
          {[-0.62, 0.62].map((x) => (
            <mesh key={x} position={[x, 1.72, 0]} rotation={[Math.PI / 2, 0, 0]} castShadow>
              <cylinderGeometry args={[0.15, 0.15, d * 0.8, 18]} />
              <meshStandardMaterial color="#cbd5e1" roughness={0.22} metalness={0.92} />
            </mesh>
          ))}
        </group>
      )

    case 'crop_shear':
      return (
        <group>
          <mesh position={[0, 0.17, 0]} castShadow receiveShadow>
            <boxGeometry args={[w, 0.34, d]} />
            <meshStandardMaterial color="#3b4a60" roughness={0.6} metalness={0.3} />
          </mesh>
          {[-d * 0.36, d * 0.36].map((z) => (
            <mesh key={z} position={[0, 1.65, z]} castShadow>
              <boxGeometry args={[1.5, 2.65, 0.38]} />
              <meshStandardMaterial color={frameColor} roughness={0.44} metalness={0.3} />
            </mesh>
          ))}
          <mesh ref={spinRefA} position={[0, 1.42, 0]} rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.32, 0.32, d * 0.72, 22]} />
            <meshStandardMaterial color="#cbd5e1" roughness={0.22} metalness={0.92} />
          </mesh>
          <mesh ref={spinRefB} position={[0, 2.22, 0]} rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.32, 0.32, d * 0.72, 22]} />
            <meshStandardMaterial color="#cbd5e1" roughness={0.22} metalness={0.92} />
          </mesh>
        </group>
      )

    case 'laminar_cooling':
      return (
        <group>
          {[-w * 0.44, 0, w * 0.44].map((x) => (
            <group key={x}>
              {[-d * 0.44, d * 0.44].map((z) => (
                <mesh key={z} position={[x, h * 0.48, z]} castShadow>
                  <boxGeometry args={[0.24, h * 0.96, 0.24]} />
                  <meshStandardMaterial color={frameColor} roughness={0.45} metalness={0.3} />
                </mesh>
              ))}
              <mesh position={[x, h * 0.95, 0]}>
                <boxGeometry args={[0.24, 0.26, d * 0.96]} />
                <meshStandardMaterial color={frameColor} roughness={0.45} metalness={0.3} />
              </mesh>
            </group>
          ))}
          <mesh position={[0, h * 0.85, d * 0.34]} rotation={[0, 0, Math.PI / 2]}>
            <cylinderGeometry args={[0.22, 0.22, w * 0.95, 20]} />
            <meshStandardMaterial color="#0284c7" roughness={0.32} metalness={0.68} />
          </mesh>
          <group ref={waterRef}>
          {[-2.8, -1.7, -0.6, 0.6, 1.7, 2.8].map((x) => (
            <mesh key={x} position={[x, h * 0.56, 0]}>
              <boxGeometry args={[0.05, 1.65, d * 0.52]} />
              <meshStandardMaterial
                color="#38bdf8"
                emissive="#0ea5e9"
                emissiveIntensity={1.2}
                transparent
                opacity={0.72}
              />
            </mesh>
          ))}
          </group>
          <mesh position={[0, 1.15, 0]} receiveShadow>
            <boxGeometry args={[w * 0.98, 0.28, d * 0.65]} />
            <meshStandardMaterial color="#71829b" roughness={0.45} metalness={0.3} />
          </mesh>
        </group>
      )

    case 'pipe_rack':
      return (
        <group>
          {[-w * 0.44, 0, w * 0.44].map((x) => (
            <group key={x}>
              {[-d * 0.44, d * 0.44].map((z) => (
                <mesh key={z} position={[x, h * 0.5, z]} castShadow>
                  <boxGeometry args={[0.18, h, 0.18]} />
                  <meshStandardMaterial color="#71829b" roughness={0.5} metalness={0.3} />
                </mesh>
              ))}
              <mesh position={[x, h * 0.74, 0]}>
                <boxGeometry args={[0.18, 0.18, d]} />
                <meshStandardMaterial color="#71829b" roughness={0.5} metalness={0.3} />
              </mesh>
            </group>
          ))}
          <mesh position={[0, h * 0.8, -0.42]} rotation={[0, 0, Math.PI / 2]}>
            <cylinderGeometry args={[0.14, 0.14, w, 16]} />
            <meshStandardMaterial color="#0284c7" roughness={0.3} metalness={0.7} />
          </mesh>
          <mesh position={[0, h * 0.8, 0.05]} rotation={[0, 0, Math.PI / 2]}>
            <cylinderGeometry args={[0.11, 0.11, w, 16]} />
            <meshStandardMaterial color="#d97706" roughness={0.32} metalness={0.7} />
          </mesh>
          <mesh position={[0, h * 0.8, 0.45]} rotation={[0, 0, Math.PI / 2]}>
            <cylinderGeometry args={[0.09, 0.09, w, 16]} />
            <meshStandardMaterial color="#14b8a6" roughness={0.3} metalness={0.7} />
          </mesh>
          <mesh position={[0, h * 0.96, 0]}>
            <boxGeometry args={[w, 0.1, d * 0.72]} />
            <meshStandardMaterial color="#94a3b8" roughness={0.38} metalness={0.85} />
          </mesh>
        </group>
      )

    case 'agv':
      return (
        <group ref={agvRef}>
          <mesh position={[0, 0.32, 0]} castShadow>
            <boxGeometry args={[w * 0.95, 0.36, d * 0.94]} />
            <meshStandardMaterial color="#566780" roughness={0.5} metalness={0.3} />
          </mesh>
          <mesh position={[0, 0.56, 0]} castShadow>
            <boxGeometry args={[w, 0.18, d]} />
            <meshStandardMaterial color="#eab308" roughness={0.35} metalness={0.45} />
          </mesh>
          <mesh position={[0, 1.18, 0]} rotation={[0, 0, Math.PI / 2]} castShadow>
            <cylinderGeometry args={[0.54, 0.54, 1.25, 28]} />
            <meshStandardMaterial color="#cbd5e1" roughness={0.2} metalness={0.94} />
          </mesh>
          {[-w * 0.48, w * 0.48].map((x) => (
            <mesh key={x} position={[x, 0.72, 0]}>
              <cylinderGeometry args={[0.09, 0.09, 0.14, 14]} />
              <meshStandardMaterial color="#38bdf8" emissive="#38bdf8" emissiveIntensity={2.2} />
            </mesh>
          ))}
        </group>
      )

    case 'control_pulpit':
      return (
        <group>
          {[-w * 0.44, w * 0.44].map((x) =>
            [-d * 0.42, d * 0.42].map((z) => (
              <mesh key={`${x}_${z}`} position={[x, 1.28, z]} castShadow>
                <boxGeometry args={[0.24, 2.55, 0.24]} />
                <meshStandardMaterial color="#71829b" roughness={0.5} metalness={0.3} />
              </mesh>
            ))
          )}
          <mesh position={[0, 2.62, 0]} castShadow>
            <boxGeometry args={[w, 0.24, d]} />
            <meshStandardMaterial color="#566780" roughness={0.5} metalness={0.3} />
          </mesh>
          <mesh position={[0, 3.2, 0]} castShadow>
            <boxGeometry args={[w * 0.92, 0.95, d * 0.88]} />
            <meshStandardMaterial color={selected ? '#2563eb' : '#71829b'} roughness={0.45} metalness={0.3} />
          </mesh>
          <mesh position={[0, 4.22, 0]}>
            <boxGeometry args={[w * 0.9, 1.1, d * 0.86]} />
            <meshStandardMaterial
              color="#38bdf8"
              emissive="#0284c7"
              emissiveIntensity={0.65}
              roughness={0.1}
              metalness={0.2}
              transparent
              opacity={0.78}
            />
          </mesh>
          <mesh position={[0, 4.9, 0]} castShadow>
            <boxGeometry args={[w * 0.96, 0.26, d * 0.94]} />
            <meshStandardMaterial color="#566780" roughness={0.45} metalness={0.3} />
          </mesh>
        </group>
      )

    default:
      return (
        <mesh position={[0, h / 2, 0]} castShadow receiveShadow>
          <boxGeometry args={[w, h, d]} />
          <meshStandardMaterial color={frameColor} roughness={0.48} metalness={0.3} />
        </mesh>
      )
  }
})

function HeatShell({ node, viewMode }: { node: EquipmentNode; viewMode: ColoredView }) {
  const color = useTelemetry((f) => {
    const live = f?.equipment[node.id]
    const value = viewMode === 'thermal' ? live?.temp_c : live?.tension_mpa
    return value === undefined ? null : viewColor(viewMode, value, telemetryStore.plantKind())
  })
  if (!color) return null
  const [w, h, d] = node.dimensions
  return (
    <mesh position={[0, h / 2, 0]} userData={SCREEN_ONLY}>
      <boxGeometry args={[w + 0.14, h + 0.12, d + 0.14]} />
      <meshStandardMaterial
        color={color}
        emissive={color}
        emissiveIntensity={0.85}
        transparent
        opacity={0.32}
        depthWrite={false}
      />
    </mesh>
  )
}

function EquipmentLabel({
  node,
  selected,
  alarmActive,
}: {
  node: EquipmentNode
  selected: boolean
  alarmActive: boolean
}) {
  const reading = useTelemetry((f) => {
    const value = labelValue(f?.equipment[node.id])
    return value ? ` • ${value}` : ''
  })
  const [, name, note] = node.name.match(/^(.+?)(\s*\(.*\))?$/) ?? [null, node.name]
  return (
    <Html
      position={[0, node.dimensions[1] + 0.65, 0]}
      center
      distanceFactor={24}
      style={{ pointerEvents: 'none' }}
    >
      {/* LabelLayout moves the tag; the anchor stays put, so it can be measured. */}
      <div className="eq-anchor">
        <div className={`eq-tag ${selected ? 'selected' : ''} ${alarmActive ? 'error' : ''}`}>
          {name}
          {note && <span className="eq-note">{note}</span>}
          {reading}
        </div>
      </div>
    </Html>
  )
}

export const EquipmentMesh3D = memo(function EquipmentMesh3D({
  node,
  glbUrl,
  selected,
  hasError,
  viewMode,
  running,
  showLabels,
  showBounds,
  onSelect,
}: EquipmentMesh3DProps) {
  const [w, h, d] = node.dimensions
  const status = useTelemetry((f) => f?.equipment[node.id]?.status)
  const alarmActive = hasError || status === 'alarm'
  const warnActive = status === 'warning'
  const beaconColor = alarmActive ? '#ef4444' : warnActive ? '#f59e0b' : '#22c55e'

  // 64 racks would bury the view in labels and lights; each rack shows its own state.
  const isRack = node.archetype === 'server_rack'
  const procedural = POWER_ARCHETYPES.has(node.archetype) ? (
    <PowerEquipment3D node={node} selected={selected} />
  ) : (
    <ProceduralArchetype node={node} selected={selected} running={running} />
  )

  return (
    <group
      name={`eq_${node.id}`}
      position={node.position}
      rotation={node.rotation}
      scale={node.scale}
      onClick={(e) => {
        e.stopPropagation()
        onSelect(node.id)
      }}
    >
      {glbUrl ? (
        <GlbErrorBoundary key={glbUrl} fallback={procedural}>
          <Suspense fallback={procedural}>
            <GlbEquipment url={glbUrl} />
          </Suspense>
        </GlbErrorBoundary>
      ) : (
        procedural
      )}

      {viewMode !== 'metallic' && <HeatShell node={node} viewMode={viewMode} />}

      {(showBounds || selected || alarmActive || warnActive) && (
        <mesh position={[0, h / 2, 0]} userData={SCREEN_ONLY}>
          <boxGeometry args={[w + 0.08, h + 0.08, d + 0.08]} />
          <meshBasicMaterial
            color={alarmActive ? '#ef4444' : warnActive ? '#f59e0b' : selected ? '#38bdf8' : '#64748b'}
            wireframe
          />
        </mesh>
      )}

      {/* Live Telemetry Status Beacon */}
      {status && !isRack && (
        <mesh position={[0, h + 0.25, 0]} userData={SCREEN_ONLY}>
          <sphereGeometry args={[0.14, 14, 14]} />
          <meshStandardMaterial
            color={beaconColor}
            emissive={beaconColor}
            emissiveIntensity={2.0}
          />
        </mesh>
      )}

      {showLabels && (!isRack || selected || alarmActive) && (
        <EquipmentLabel node={node} selected={selected} alarmActive={alarmActive} />
      )}
    </group>
  )
})
