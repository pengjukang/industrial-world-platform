import { useMemo, useRef } from 'react'
import { useFrame } from '@react-three/fiber'
import * as THREE from 'three'
import type { EquipmentNode } from '@forgeworld/schema'
import { useTelemetry } from '../live/telemetryStore'

/** Equipment where a current flows that should not: these get sparks as well. */
const SPARKS = /short circuit|earth fault/i

const boltMaterial = new THREE.LineBasicMaterial({ color: '#fef08a', toneMapped: false })

/** A red pulse around equipment that is being disturbed, with lightning at a short circuit. */
function FaultEffect({ node, sparks }: { node: EquipmentNode; sparks: boolean }) {
  const [w, h, d] = node.dimensions
  const ring = useRef<THREE.Mesh>(null)
  const light = useRef<THREE.PointLight>(null)
  const nextBolt = useRef(0)
  const radius = Math.max(0.9, Math.min(4, Math.hypot(w, d) / 2))
  const bolts = useMemo(
    () =>
      Array.from({ length: 4 }, () => {
        const geometry = new THREE.BufferGeometry()
        geometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(8 * 3), 3))
        const line = new THREE.Line(geometry, boltMaterial)
        line.frustumCulled = false
        return line
      }),
    []
  )
  useFrame(({ clock }) => {
    const t = clock.elapsedTime
    const pulse = (t * 1.2) % 1
    if (ring.current) {
      ring.current.scale.setScalar(0.6 + 0.9 * pulse)
      ;(ring.current.material as THREE.MeshBasicMaterial).opacity = 0.9 * (1 - pulse)
    }
    if (!sparks || t < nextBolt.current) return
    nextBolt.current = t + 0.07
    if (light.current) light.current.intensity = 20 + 50 * Math.random()
    for (const bolt of bolts) {
      const angle = Math.random() * Math.PI * 2
      const points = bolt.geometry.attributes.position as THREE.BufferAttribute
      for (let i = 0; i < points.count; i++) {
        const out = (i / (points.count - 1)) * (0.7 + 0.9 * Math.random())
        points.setXYZ(
          i,
          Math.cos(angle) * out + (Math.random() - 0.5) * 0.3,
          h * 0.55 + (Math.random() - 0.3) * i * 0.16,
          d / 2 + 0.1 + Math.abs(Math.sin(angle)) * out
        )
      }
      points.needsUpdate = true
    }
  })
  return (
    <group position={node.position} rotation={node.rotation}>
      <mesh ref={ring} rotation={[-Math.PI / 2, 0, 0]} position={[0, 0.06, 0]}>
        <ringGeometry args={[radius * 0.86, radius, 48]} />
        <meshBasicMaterial color="#ef4444" transparent depthWrite={false} side={THREE.DoubleSide} toneMapped={false} />
      </mesh>
      {sparks && (
        <>
          <pointLight ref={light} position={[0, h * 0.6, d / 2 + 0.8]} color="#fde68a" distance={12} />
          {bolts.map((bolt, i) => (
            <primitive key={i} object={bolt} />
          ))}
        </>
      )}
    </group>
  )
}

/** Shows where the played SST test case, or an injected fault, disturbs the plant. */
export function FaultEffects3D({ equipById }: { equipById: Map<string, EquipmentNode> }) {
  // A string, because the frame brings new lists ten times a second.
  const places = useTelemetry((f) => {
    if (!f?.datacenter) return ''
    const on = (f.sst_test ?? f.system_test) ? (f.sst_test ?? f.system_test)!.on : f.faults.map((id): [string, string] => [id, ''])
    const sparking = new Map<string, boolean>()
    for (const [id, text] of on) sparking.set(id, sparking.get(id) || SPARKS.test(text))
    return [...sparking].map(([id, sparks]) => `${id}:${sparks ? 1 : 0}`).join()
  })
  if (!places) return null
  return places.split(',').map((place) => {
    const [id, sparks] = place.split(':')
    const node = equipById.get(id)
    return node && <FaultEffect key={id} node={node} sparks={sparks === '1'} />
  })
}
