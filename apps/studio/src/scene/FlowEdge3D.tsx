import { useMemo, useRef } from 'react'
import { useFrame } from '@react-three/fiber'
import * as THREE from 'three'
import {
  getPortWorldPosition,
  type EquipmentNode,
  type FlowEdge,
} from '@forgeworld/schema'
import type { EquipmentTelemetry } from '../types/telemetry'

export type StudioViewMode = 'metallic' | 'thermal' | 'tension'

export function thermalColorFromTemp(tempC: number): string {
  const norm =
    tempC > 250
      ? THREE.MathUtils.clamp((tempC - 250) / 650, 0.72, 1.0)
      : THREE.MathUtils.clamp((tempC - 40) / 150, 0, 0.78)
  const c = new THREE.Color().setHSL(0.64 - norm * 0.64, 0.92, 0.52)
  return `#${c.getHexString()}`
}

export function tensionColorFromMpa(mpa: number): string {
  const norm = THREE.MathUtils.clamp((mpa - 45) / 145, 0, 1)
  const c = new THREE.Color().setHSL(0.56 - norm * 0.56, 0.88, 0.52)
  return `#${c.getHexString()}`
}

interface FlowEdge3DProps {
  flow: FlowEdge
  equipById: Map<string, EquipmentNode>
  viewMode: StudioViewMode
  sourceTelemetry?: EquipmentTelemetry
  running: boolean
}

export function FlowEdge3D({
  flow,
  equipById,
  viewMode,
  sourceTelemetry,
  running,
}: FlowEdge3DProps) {
  const geomData = useMemo(() => {
    const fromEq = equipById.get(flow.from.equipmentId)
    const toEq = equipById.get(flow.to.equipmentId)
    if (!fromEq || !toEq) return null
    const p0 = getPortWorldPosition(fromEq, flow.from.portId)
    const p1 = getPortWorldPosition(toEq, flow.to.portId)
    if (!p0 || !p1) return null

    const v0 = new THREE.Vector3(...p0)
    const v1 = new THREE.Vector3(...p1)
    const mid = v0.clone().add(v1).multiplyScalar(0.5)
    const dir = v1.clone().sub(v0)
    const length = dir.length()
    if (length < 0.05) return null

    const yaw = Math.atan2(-dir.z, dir.x)
    return { mid, length, yaw }
  }, [flow, equipById])

  // Procedural scrolling grain / thermal streak texture so strip motion is unmistakable in 3D
  const scrollTex = useMemo(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 256
    canvas.height = 64
    const ctx = canvas.getContext('2d')
    if (ctx) {
      ctx.fillStyle = '#ffffff'
      ctx.fillRect(0, 0, 256, 64)
      for (let i = 0; i < 8; i++) {
        const x = i * 32
        ctx.fillStyle = 'rgba(0,0,0,0.28)'
        ctx.fillRect(x, 0, 10, 64)
        ctx.fillStyle = 'rgba(255,255,255,0.45)'
        ctx.fillRect(x + 12, 0, 6, 64)
      }
    }
    const tex = new THREE.CanvasTexture(canvas)
    tex.wrapS = THREE.RepeatWrapping
    tex.wrapT = THREE.RepeatWrapping
    tex.repeat.set(Math.max(1.5, (geomData?.length ?? 4) * 0.45), 1)
    return tex
  }, [geomData?.length])

  const texRef = useRef(scrollTex)
  texRef.current = scrollTex

  useFrame((_, delta) => {
    if (!running) return
    const speedMs = sourceTelemetry?.speed_ms ?? 5.0
    texRef.current.offset.x -= speedMs * Math.min(delta, 0.05) * 0.18
  })

  if (!geomData) return null

  const thickness =
    flow.kind === 'strip' ? 0.05 : flow.kind === 'pipe' ? 0.22 : 0.09

  let color = flow.color
  let emissive = '#000000'
  let emissiveIntensity = 0

  if (viewMode === 'thermal' && sourceTelemetry?.temp_c !== undefined) {
    color = thermalColorFromTemp(sourceTelemetry.temp_c)
    emissive = color
    emissiveIntensity = 0.85
  } else if (viewMode === 'tension' && sourceTelemetry?.tension_mpa !== undefined) {
    color = tensionColorFromMpa(sourceTelemetry.tension_mpa)
    emissive = color
    emissiveIntensity = 0.85
  } else if (flow.kind === 'strip' && (sourceTelemetry?.temp_c ?? 0) > 650) {
    emissive = flow.color
    emissiveIntensity = 0.65
  }

  return (
    <mesh
      position={[geomData.mid.x, geomData.mid.y, geomData.mid.z]}
      rotation={[0, geomData.yaw, 0]}
      castShadow
    >
      <boxGeometry args={[geomData.length, thickness, flow.width]} />
      <meshStandardMaterial
        map={scrollTex}
        color={color}
        roughness={viewMode === 'metallic' && flow.kind === 'strip' ? 0.22 : 0.36}
        metalness={viewMode === 'metallic' && flow.kind === 'strip' ? 0.85 : 0.35}
        emissive={emissive}
        emissiveIntensity={emissiveIntensity}
      />
    </mesh>
  )
}
