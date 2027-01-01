import { memo, useMemo, useRef } from 'react'
import { useFrame } from '@react-three/fiber'
import * as THREE from 'three'
import type { EquipmentArchetype, EquipmentNode, Vec3 } from '@forgeworld/schema'
import { telemetryStore, useTelemetry } from '../live/telemetryStore'
import type { TelemetryFrame } from '../types/telemetry'
import { BoxInstances } from './BoxInstances'
import { MODULE_COLORS, MODULES_PER_PHASE, moduleColor } from './moduleColors'

/** Built-in shapes of the 35 kV substation and the data center. */
export const POWER_ARCHETYPES: ReadonlySet<EquipmentArchetype> = new Set<EquipmentArchetype>([
  'line_gantry',
  'surge_arrester',
  'disconnector',
  'instrument_transformer',
  'switchgear_panel',
  'sst',
  'battery_container',
  'server_rack',
  'cdu',
])

/** Where the three phases lie across the yard, as in the world's ports. */
const PHASE_Z = [-1.6, 0, 1.6]
const SELECTED = '#2563eb'
/** Modules side by side on one face of an SST. */
const WIDE = MODULES_PER_PHASE / 2
const LAMP = { on: '#22c55e', open: '#f59e0b', alarm: '#ef4444', off: '#334155' }

/** An insulator with sheds, 1 m high and standing on its base. Scaled to the height needed. */
const insulator = (() => {
  const points = [new THREE.Vector2(0.07, 0)]
  const sheds = 9
  for (let i = 0; i < sheds; i++) {
    const y = 0.05 + (i * 0.9) / sheds
    points.push(new THREE.Vector2(0.07, y), new THREE.Vector2(0.15, y + 0.02), new THREE.Vector2(0.07, y + 0.05))
  }
  points.push(new THREE.Vector2(0.07, 1), new THREE.Vector2(0, 1))
  return new THREE.LatheGeometry(points, 14)
})()

function Insulator({ position, height, wide = 1 }: { position: Vec3; height: number; wide?: number }) {
  return (
    <mesh geometry={insulator} position={position} scale={[wide, height, wide]} castShadow>
      <meshStandardMaterial color="#8a5a44" roughness={0.35} metalness={0.05} />
    </mesh>
  )
}

function Steel({ size, position, color = '#8494a9' }: { size: Vec3; position: Vec3; color?: string }) {
  return (
    <mesh position={position} castShadow receiveShadow>
      <boxGeometry args={size} />
      <meshStandardMaterial color={color} roughness={0.5} metalness={0.35} />
    </mesh>
  )
}

/** Green while in service, amber when open, red on an alarm, dark without voltage or flow. */
function Lamp({ id, position, size }: { id: string; position: Vec3; size: Vec3 }) {
  const color = useTelemetry((f) => {
    const live = f?.equipment[id]
    if (!live) return LAMP.off
    if (live.status === 'alarm') return LAMP.alarm
    if (live.closed === false) return LAMP.open
    return live.voltage_v === 0 || live.flow_lpm === 0 ? LAMP.off : LAMP.on
  })
  return (
    <mesh position={position}>
      <boxGeometry args={size} />
      <meshStandardMaterial color={color} emissive={color} emissiveIntensity={color === LAMP.off ? 0 : 1.6} />
    </mesh>
  )
}

/** A test case is played on one SST of the plant. */
const isTested = (f: TelemetryFrame | null, id: string) => f?.datacenter?.ssts.length === 1 && id === `sst_${f.datacenter.ssts[0].sst}`

/** One SST: its three phases are the three tiers, each with 12 modules in front and 12 behind. */
function Sst({ node, body }: { node: EquipmentNode; body: string }) {
  const [w, h, d] = node.dimensions
  const { modules, lamps, feet } = useMemo(() => {
    // In the order of the modules of a test case: phase A is the top tier, module 1 in front on the left.
    const modules: Vec3[] = []
    const lamps: Vec3[] = []
    for (let tier = 0; tier < 3; tier++) {
      for (let n = 0; n < MODULES_PER_PHASE; n++) {
        const side = n < WIDE ? 1 : -1
        const x = side * (-w / 2 + (((n % WIDE) + 0.5) * w) / WIDE)
        const y = 1.05 + (2 - tier) * 0.98
        modules.push([x, y, (side * d) / 4])
        lamps.push([x + side * 0.24, y + 0.26, side * (d / 2 - 0.02)])
      }
    }
    const feet = [-w * 0.45, -w * 0.15, w * 0.15, w * 0.45].flatMap((x): Vec3[] => [
      [x, 0, -d * 0.35],
      [x, 0, d * 0.35],
    ])
    return { modules, lamps, feet }
  }, [w, d])
  const lampColor = useTelemetry((f) => {
    const live = f?.equipment[node.id]
    return !live ? LAMP.off : live.status === 'alarm' ? LAMP.alarm : (live.voltage_v ?? 0) > 1000 ? LAMP.on : LAMP.off
  })
  // While a test case is played, every module has a voltage of its own. Joined, so that it only
  // counts as new when a colour changes.
  const played = useTelemetry((f) => {
    const test = f?.sst_test
    if (!test?.link || !test.bypass || !isTested(f, node.id)) return ''
    return test.link.map((v, i) => moduleColor(v, Boolean(test.bypass![i]))).join()
  })
  const colors = useMemo(() => (played || Array(3 * MODULES_PER_PHASE).fill(body).join()).split(','), [played, body])
  const lampColors = useMemo(
    () => colors.map((c) => (!played ? lampColor : c === MODULE_COLORS.bypassed ? LAMP.open : c === MODULE_COLORS.empty ? LAMP.off : LAMP.on)),
    [colors, played, lampColor]
  )
  // The bar on top shows the state of the whole SST.
  const stateColor = useTelemetry((f) => {
    const test = f?.sst_test
    if (!test?.mode || !isTested(f, node.id)) return lampColor
    return test.mode_ok ? LAMP.on : test.mode === 'Off' || test.mode === 'Blocked' ? LAMP.alarm : LAMP.open
  })
  return (
    <group>
      {/* The modules stand at up to 35 kV, so the SST rests on insulators. */}
      {feet.map((p) => (
        <Insulator key={p.join()} position={p} height={0.5} wide={0.8} />
      ))}
      {[0.52, 1.5, 2.48, h - 0.35].map((y) => (
        <Steel key={y} size={[w, 0.07, d]} position={[0, y, 0]} />
      ))}
      {[-w / 2, 0, w / 2].flatMap((x) =>
        [-d / 2, d / 2].map((z) => <Steel key={`${x}_${z}`} size={[0.07, h - 0.85, 0.07]} position={[x, h / 2 + 0.07, z]} />)
      )}
      <BoxInstances size={[w / WIDE - 0.1, 0.76, d / 2 - 0.1]} positions={modules} colors={colors} shadows>
        <meshStandardMaterial roughness={0.45} metalness={0.3} />
      </BoxInstances>
      <BoxInstances size={[0.07, 0.07, 0.06]} positions={lamps} colors={lampColors}>
        <meshBasicMaterial toneMapped={false} />
      </BoxInstances>
      {[-1, 1].map((side) => (
        <mesh key={side} position={[0, h - 0.27, side * (d / 2 - 0.05)]}>
          <boxGeometry args={[w * 0.9, 0.08, 0.08]} />
          <meshStandardMaterial color={stateColor} emissive={stateColor} emissiveIntensity={stateColor === LAMP.off ? 0 : 1.4} />
        </mesh>
      ))}
    </group>
  )
}

function BatteryContainer({ node, body }: { node: EquipmentNode; body: string }) {
  const [w, h, d] = node.dimensions
  const soc = useTelemetry((f) => Math.round(f?.equipment[node.id]?.soc_pct ?? 0)) / 100
  const ribs = useMemo(
    () => Array.from({ length: 16 }, (_, i): Vec3 => [-w / 2 + ((i + 0.5) * w) / 16, h / 2, 0]),
    [w, h]
  )
  const gauge = w * 0.5
  return (
    <group>
      <mesh position={[0, h / 2, 0]} castShadow receiveShadow>
        <boxGeometry args={[w, h - 0.06, d - 0.1]} />
        <meshStandardMaterial color={body} roughness={0.5} metalness={0.25} />
      </mesh>
      <BoxInstances size={[0.12, h - 0.3, d]} positions={ribs}>
        <meshStandardMaterial color={body} roughness={0.5} metalness={0.25} />
      </BoxInstances>
      {/* How full the battery is */}
      <mesh position={[0, h * 0.62, d / 2 + 0.01]}>
        <boxGeometry args={[gauge + 0.12, 0.52, 0.04]} />
        <meshStandardMaterial color="#0f172a" roughness={0.6} />
      </mesh>
      {soc > 0 && (
        <mesh position={[(-gauge * (1 - soc)) / 2, h * 0.62, d / 2 + 0.03]}>
          <boxGeometry args={[gauge * soc, 0.4, 0.04]} />
          <meshStandardMaterial color="#a3e635" emissive="#65a30d" emissiveIntensity={1.1} />
        </mesh>
      )}
    </group>
  )
}

/** The lights of a rack follow its power. */
function ServerRack({ node, body }: { node: EquipmentNode; body: string }) {
  const [w, h, d] = node.dimensions
  const light = useRef<THREE.MeshStandardMaterial>(null)
  const ratedKw = Number(node.params.ratedKw ?? 130)
  useFrame(() => {
    if (!light.current) return
    const live = telemetryStore.get()?.equipment[node.id]
    const share = Math.min(1, (live?.power_kw ?? 0) / ratedKw)
    light.current.emissiveIntensity = share * share * 2.4
    light.current.emissive.set(live?.status === 'alarm' ? LAMP.alarm : '#22d3ee')
  })
  return (
    <group>
      <mesh position={[0, h / 2, 0]} castShadow receiveShadow>
        <boxGeometry args={[w - 0.02, h, d]} />
        <meshStandardMaterial color={body} roughness={0.5} metalness={0.4} />
      </mesh>
      <mesh position={[0, h / 2, d / 2 + 0.005]}>
        <boxGeometry args={[w * 0.82, h * 0.88, 0.02]} />
        <meshStandardMaterial color="#0b1220" roughness={0.7} />
      </mesh>
      {[-w * 0.3, w * 0.3].map((x, i) => (
        <mesh key={x} position={[x, h / 2, d / 2 + 0.02]}>
          <boxGeometry args={[0.035, h * 0.82, 0.02]} />
          {i === 0 ? (
            <meshStandardMaterial ref={light} color="#0e3a46" />
          ) : (
            <meshStandardMaterial color="#475569" roughness={0.5} metalness={0.5} />
          )}
        </mesh>
      ))}
    </group>
  )
}

export const PowerEquipment3D = memo(function PowerEquipment3D({
  node,
  selected,
}: {
  node: EquipmentNode
  selected: boolean
}) {
  const [w, h, d] = node.dimensions
  const body = (normal: string) => (selected ? SELECTED : normal)

  switch (node.archetype) {
    case 'line_gantry':
      return (
        <group>
          {[-d / 2 + 0.3, d / 2 - 0.3].map((z) => (
            <group key={z}>
              {[-w * 0.35, w * 0.35].map((x) => (
                <Steel key={x} size={[0.16, h, 0.16]} position={[x, h / 2, z]} color={body('#8494a9')} />
              ))}
              {[1.5, 3.5, 5.5].map((y) => (
                <Steel key={y} size={[w * 0.7, 0.1, 0.1]} position={[0, y, z]} />
              ))}
            </group>
          ))}
          <Steel size={[w, 0.35, d]} position={[0, h - 0.5, 0]} color={body('#8494a9')} />
          {PHASE_Z.map((z) => (
            <Insulator key={z} position={[0, 6.6, z]} height={h - 0.67 - 6.6} />
          ))}
        </group>
      )

    case 'surge_arrester':
    case 'instrument_transformer': {
      const isTransformer = node.archetype === 'instrument_transformer'
      const base = isTransformer ? 2.0 : 2.3
      return (
        <group>
          {PHASE_Z.map((z) => (
            <group key={z} position={[0, 0, z]}>
              <Steel size={[0.3, base, 0.3]} position={[0, base / 2, 0]} color={body('#8494a9')} />
              {isTransformer && <Steel size={[0.62, 0.5, 0.62]} position={[0, base + 0.25, 0]} color="#64748b" />}
              <Insulator
                position={[0, isTransformer ? base + 0.5 : base, 0]}
                height={h - 0.1 - base - (isTransformer ? 0.9 : 0.1)}
                wide={isTransformer ? 1.3 : 1.1}
              />
              {isTransformer ? (
                <mesh position={[0, h - 0.3, 0]} castShadow>
                  <cylinderGeometry args={[0.28, 0.28, 0.42, 18]} />
                  <meshStandardMaterial color="#94a3b8" roughness={0.35} metalness={0.6} />
                </mesh>
              ) : (
                <mesh position={[0, h - 0.18, 0]} rotation={[Math.PI / 2, 0, 0]}>
                  <torusGeometry args={[0.26, 0.03, 8, 22]} />
                  <meshStandardMaterial color="#cbd5e1" roughness={0.3} metalness={0.8} />
                </mesh>
              )}
            </group>
          ))}
          <Steel size={[0.16, 0.16, d - 1.2]} position={[0, 0.9, 0]} />
        </group>
      )
    }

    case 'disconnector':
      return (
        <group>
          {[-1.1, 1.1].map((x) =>
            [-d / 2 + 0.3, d / 2 - 0.3].map((z) => (
              <Steel key={`${x}_${z}`} size={[0.2, 2.6, 0.2]} position={[x, 1.3, z]} color={body('#8494a9')} />
            ))
          )}
          <Steel size={[w, 0.18, d - 0.3]} position={[0, 2.6, 0]} color={body('#8494a9')} />
          {PHASE_Z.map((z) => (
            <group key={z} position={[0, 0, z]}>
              {[-1.1, 1.1].map((x) => (
                <Insulator key={x} position={[x, 2.69, 0]} height={1.25} />
              ))}
              <Steel size={[2.3, 0.07, 0.07]} position={[0, 4.0, 0]} color="#d6a354" />
            </group>
          ))}
        </group>
      )

    case 'switchgear_panel':
      return (
        <group>
          <mesh position={[0, h / 2, 0]} castShadow receiveShadow>
            <boxGeometry args={[w - 0.03, h, d]} />
            <meshStandardMaterial color={body('#b9c3cf')} roughness={0.5} metalness={0.15} />
          </mesh>
          {/* Cable, breaker and instrument compartments */}
          {[0.34, 0.7].map((share) => (
            <Steel key={share} size={[w - 0.1, 0.02, 0.02]} position={[0, h * share, d / 2 + 0.005]} color="#64748b" />
          ))}
          <mesh position={[0, h * 0.86, d / 2 + 0.01]}>
            <boxGeometry args={[w * 0.5, 0.24, 0.02]} />
            <meshStandardMaterial color="#0f172a" roughness={0.3} />
          </mesh>
          <Lamp id={node.id} position={[0, h * 0.75, d / 2 + 0.02]} size={[w * 0.5, 0.09, 0.04]} />
          <Steel size={[0.06, 0.34, 0.05]} position={[w * 0.33, h * 0.52, d / 2 + 0.03]} color="#1e293b" />
        </group>
      )

    case 'sst':
      return <Sst node={node} body={body('#3f6ea8')} />
    case 'battery_container':
      return <BatteryContainer node={node} body={body('#cbd5e1')} />
    case 'server_rack':
      return <ServerRack node={node} body={body('#273449')} />

    case 'cdu':
      return (
        <group>
          <mesh position={[0, h / 2, 0]} castShadow receiveShadow>
            <boxGeometry args={[w - 0.03, h, d]} />
            <meshStandardMaterial color={body('#dbe4ee')} roughness={0.45} metalness={0.15} />
          </mesh>
          <mesh position={[0, h * 0.3, d / 2 + 0.005]}>
            <boxGeometry args={[w * 0.74, h * 0.42, 0.02]} />
            <meshStandardMaterial color="#475569" roughness={0.7} />
          </mesh>
          <mesh position={[0, h * 0.68, d / 2 + 0.01]}>
            <boxGeometry args={[w * 0.5, 0.26, 0.02]} />
            <meshStandardMaterial color="#0f766e" emissive="#14b8a6" emissiveIntensity={0.6} />
          </mesh>
          <Lamp id={node.id} position={[0, h * 0.82, d / 2 + 0.015]} size={[w * 0.5, 0.06, 0.03]} />
        </group>
      )

    default:
      return null
  }
})
