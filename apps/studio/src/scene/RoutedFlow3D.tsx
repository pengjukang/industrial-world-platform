import { memo, useEffect, useMemo } from 'react'
import { useFrame } from '@react-three/fiber'
import * as THREE from 'three'
import { getPortWorldPosition, type EquipmentNode, type FlowEdge, type Vec3 } from '@forgeworld/schema'
import { telemetryStore, useTelemetry } from '../live/telemetryStore'
import { routeSegments } from './routeSegments'

/** Megawatts, or litres per minute in a pipe, at which the marks move at 1 m/s. */
const PACE = { cable: 1.5, pipe: 700 }
const MAX_SPEED_MS = 4
const MARK_SPACING_M = 1.2
const IDLE_COLOR = '#64748b'

let markCanvas: HTMLCanvasElement | null = null
function marks(): HTMLCanvasElement {
  if (markCanvas) return markCanvas
  markCanvas = document.createElement('canvas')
  markCanvas.width = 4
  markCanvas.height = 64
  const ctx = markCanvas.getContext('2d')
  if (ctx) {
    ctx.fillStyle = '#6b7280'
    ctx.fillRect(0, 0, 4, 64)
    ctx.fillStyle = '#ffffff'
    ctx.fillRect(0, 0, 4, 24)
  }
  return markCanvas
}

const up = new THREE.Vector3(0, 1, 0)

/**
 * A cable or pipe that follows the corners of its `path`. Marks run along it while power or coolant
 * flows; a negative value of its tag reverses them.
 */
export const RoutedFlow3D = memo(function RoutedFlow3D({
  flow,
  equipById,
  running,
}: {
  flow: FlowEdge
  equipById: Map<string, EquipmentNode>
  running: boolean
}) {
  const segments = useMemo(() => {
    const from = equipById.get(flow.from.equipmentId)
    const to = equipById.get(flow.to.equipmentId)
    const start = from && getPortWorldPosition(from, flow.from.portId)
    const end = to && getPortWorldPosition(to, flow.to.portId)
    if (!start || !end) return []
    return routeSegments([start, ...(flow.path ?? []), end] as Vec3[]).map(({ from, to, at, length }) => {
      const a = new THREE.Vector3(...from)
      const b = new THREE.Vector3(...to)
      const geometry = new THREE.CylinderGeometry(flow.width / 2, flow.width / 2, length, 10, 1)
      // Lengthways in metres from the start, so the marks run on around every corner.
      const uv = geometry.attributes.uv
      for (let i = 0; i < uv.count; i++) uv.setY(i, (at + uv.getY(i) * length) / MARK_SPACING_M)
      return {
        geometry,
        position: a.clone().add(b).multiplyScalar(0.5),
        quaternion: new THREE.Quaternion().setFromUnitVectors(up, b.sub(a).normalize()),
      }
    })
  }, [flow, equipById])
  useEffect(() => () => segments.forEach((s) => s.geometry.dispose()), [segments])

  const texture = useMemo(() => {
    const tex = new THREE.CanvasTexture(marks())
    tex.wrapS = tex.wrapT = THREE.RepeatWrapping
    return tex
  }, [])
  useEffect(() => () => texture.dispose(), [texture])

  const tag = flow.telemetryTag
  const pace = flow.kind === 'pipe' ? PACE.pipe : PACE.cable
  const still = pace * 0.01
  const active = useTelemetry((f) => (tag && f ? Math.abs(f.tags[tag] ?? 0) > still : false))

  useFrame((_, delta) => {
    if (!running || !tag) return
    const value = telemetryStore.get()?.tags[tag] ?? 0
    if (Math.abs(value) <= still) return
    const speed = THREE.MathUtils.clamp(value / pace, -MAX_SPEED_MS, MAX_SPEED_MS)
    texture.offset.y = (texture.offset.y - (speed * Math.min(delta, 0.05)) / MARK_SPACING_M) % 1
  })

  const color = active ? flow.color : IDLE_COLOR
  return (
    <group>
      {segments.map((s, i) => (
        <mesh key={i} geometry={s.geometry} position={s.position} quaternion={s.quaternion} castShadow>
          <meshStandardMaterial
            map={texture}
            color={color}
            emissive={color}
            emissiveMap={texture}
            emissiveIntensity={active ? 0.55 : 0}
            roughness={0.5}
            metalness={0.2}
          />
        </mesh>
      ))}
    </group>
  )
})
