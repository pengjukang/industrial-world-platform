import { useMemo, useRef } from 'react'
import { useFrame } from '@react-three/fiber'
import { Html } from '@react-three/drei'
import * as THREE from 'three'
import type { WorldDocument } from '@forgeworld/schema'
import type { TelemetryFrame } from '../types/telemetry'

interface DynamicStripTracker3DProps {
  world: WorldDocument
  telemetry: TelemetryFrame | null
  running: boolean
}

const FURNACE_SLAB_COUNT = 4

/**
 * Full-Line Simultaneous 3D Process Visualization for Electrical Steel HSM v3.1:
 *  1. Inside Reheating Furnace (3 Zones: Preheat -> Heat -> Soak): 4 slabs stepping & heating (650°C -> 1215°C)
 *  2. Rough Rolling (5-Pass Reversing Roughing Mill RM): glowing slab oscillating back & forth, elongating & thinning
 *  3. Crop Shear + Fine Rolling (7 Stands F1-F7 + 6 ISC Zones): hot strip accelerating head-to-tail with pulsing cyan ISC sprays
 *  4. ROT Laminar Cooling (3 Zones / 15 Banks) + Downcoiler: falling water curtains cooling strip (880°C -> 580°C) into a growing rotating coil
 */
export function DynamicStripTracker3D({
  world,
  telemetry,
  running,
}: DynamicStripTracker3DProps) {
  const layout = useMemo(() => {
    const byId = new Map(world.equipment.map((e) => [e.id, e]))
    const furnace = byId.get('hsm_furnace_1')
    const rougher = byId.get('hsm_rougher_rm') ?? byId.get('hsm_rougher_r1')
    const shear = byId.get('hsm_crop_shear')
    const f1 = byId.get('hsm_f1')
    const f7 = byId.get('hsm_f7') ?? byId.get('hsm_f6')
    const coiler = byId.get('hsm_coiler_1') ?? byId.get('hsm_downcoiler_1')
    if (!furnace || !rougher || !f1 || !f7 || !coiler) return null

    const finishingStands = [1, 2, 3, 4, 5, 6, 7]
      .map((i) => byId.get(`hsm_f${i}`))
      .filter(Boolean)
      .map((e) => e!.position[0])

    const rotBanks = [1, 2, 3]
      .map((i) => byId.get(`hsm_rot_bank_${i}`) ?? byId.get(`hsm_laminar_${i}`))
      .filter(Boolean)
      .map((e) => e!.position[0])

    return {
      z: furnace.position[2],
      passY: 1.88,
      xFurnaceCenter: furnace.position[0],
      xFurnaceStart: furnace.position[0] - 3.2,
      xFurnaceExit: furnace.position[0] + 3.4,
      xRougher: rougher.position[0],
      xShear: shear ? shear.position[0] : (rougher.position[0] + f1.position[0]) / 2,
      xF1: f1.position[0],
      xFEnd: f7.position[0],
      xCoiler: coiler.position[0],
      finishingStands,
      rotBanks,
    }
  }, [world.equipment])

  const clockRef = useRef(0)
  const furnaceSlabRefs = useRef<(THREE.Mesh | null)[]>([])
  const roughSlabRef = useRef<THREE.Mesh>(null)
  const shearSparkRef = useRef<THREE.Mesh>(null)
  const fineStripRef = useRef<THREE.Mesh>(null)
  const rotStripRefs = useRef<(THREE.Mesh | null)[]>([])
  const growingCoilRef = useRef<THREE.Mesh>(null)
  const iscSprayRefs = useRef<(THREE.Mesh | null)[]>([])
  const rotSprayRefs = useRef<(THREE.Mesh | null)[]>([])
  const phaseLabelRef = useRef<HTMLDivElement>(null)

  useFrame((_, delta) => {
    if (!layout) return
    const speedScale = telemetry?.controls.speed_scale ?? 1.0
    if (running) {
      clockRef.current += Math.min(delta, 0.05) * speedScale
    }
    const t = clockRef.current
    const fastPulse = 0.65 + 0.35 * Math.sin(t * 16)

    // 1. SLABS INSIDE 3-ZONE REHEATING FURNACE (Preheat -> Heat -> Soak -> Discharge)
    furnaceSlabRefs.current.forEach((mesh, idx) => {
      if (!mesh) return
      const prog = ((t * 0.14 + idx / FURNACE_SLAB_COUNT) % 1.0)
      const x = THREE.MathUtils.lerp(layout.xFurnaceStart, layout.xFurnaceExit + 1.4, prog)
      // Visible slightly above/through furnace cutaway window at z + 0.1
      mesh.position.set(x, layout.passY + 0.18, layout.z)
      // Heating color progression: dull red (650°C) -> orange (1000°C) -> bright incandescent (1215°C)
      const col = new THREE.Color('#7f1d1d')
        .lerp(new THREE.Color('#f97316'), Math.min(1, prog * 1.4))
        .lerp(new THREE.Color('#fde047'), Math.max(0, (prog - 0.65) * 1.6))
      const mat = mesh.material as THREE.MeshStandardMaterial
      mat.color.copy(col)
      mat.emissive.copy(col)
      mat.emissiveIntensity = 0.9 + prog * 2.4
    })

    // 2. ROUGH ROLLING: 5-Pass Reversing Slab oscillating through RM (elongating & thinning)
    const rmCycle = (t % 9.0) / 9.0
    if (roughSlabRef.current) {
      const passPhase = rmCycle * 5 * Math.PI
      const osc = Math.sin(passPhase) * 3.6
      const len = THREE.MathUtils.lerp(4.0, 8.6, rmCycle)
      const thick = THREE.MathUtils.lerp(0.24, 0.10, rmCycle)
      roughSlabRef.current.position.set(layout.xRougher + osc, layout.passY + 0.08, layout.z)
      roughSlabRef.current.scale.set(len, thick, 1.54)
    }

    // 3. CROP SHEAR SPARK FLASH (periodic head/tail crop burst)
    if (shearSparkRef.current) {
      const cropWindow = (t % 6.0)
      const active = cropWindow > 4.6 && cropWindow < 5.4
      shearSparkRef.current.visible = active
      if (active) {
        const s = 0.75 + 0.55 * Math.abs(Math.sin(t * 28))
        shearSparkRef.current.scale.set(s, s, s)
      }
    }

    // 4. FINE ROLLING (F1..F7): Dynamic accelerating strip wave + pulsing 6 ISC cooling curtains
    if (fineStripRef.current) {
      const fmCycle = (t % 10.0) / 10.0
      const uHead = Math.min(1, fmCycle * 1.6)
      const uTail = Math.max(0, (fmCycle - 0.55) * 2.2)
      const xHead = THREE.MathUtils.lerp(layout.xShear, layout.xFEnd + 2.2, uHead)
      const xTail = THREE.MathUtils.lerp(layout.xShear, layout.xFEnd + 2.2, Math.min(1, uTail))
      const span = Math.max(1.2, xHead - xTail)
      fineStripRef.current.position.set((xHead + xTail) * 0.5, layout.passY + 0.06, layout.z)
      fineStripRef.current.scale.set(span, 0.075, 1.58)

      iscSprayRefs.current.forEach((mesh, idx) => {
        if (!mesh) return
        const x0 = layout.finishingStands[idx]
        const x1 = layout.finishingStands[idx + 1]
        if (x0 === undefined || x1 === undefined) return
        const mid = (x0 + x1) * 0.5
        const isPresent = xHead >= mid && xTail <= mid
        mesh.visible = isPresent
        if (isPresent) {
          ;(mesh.material as THREE.MeshStandardMaterial).opacity = 0.45 + 0.35 * fastPulse
        }
      })
    }

    // 5. ROT LAMINAR COOLING (3 Zones / 15 Banks): Strip visibly cooling 880°C -> 715°C -> 580°C under animated falling water
    const rotColors = ['#fb923c', '#f59e0b', '#94a3b8']
    rotSprayRefs.current.forEach((mesh, idx) => {
      if (!mesh) return
      const mat = mesh.material as THREE.MeshStandardMaterial
      mat.opacity = 0.35 + 0.30 * Math.abs(Math.sin(t * 10 + idx * 1.4))
      mesh.position.y = layout.passY + 0.65 - ((t * 2.8 + idx * 0.3) % 0.35)
    })
    rotStripRefs.current.forEach((mesh, idx) => {
      if (!mesh) return
      const mat = mesh.material as THREE.MeshStandardMaterial
      mat.color.set(rotColors[idx] ?? '#94a3b8')
      mat.emissive.set(rotColors[idx] ?? '#94a3b8')
      mat.emissiveIntensity = idx === 0 ? 1.15 : idx === 1 ? 0.65 : 0.15
    })

    // 6. DOWNCOILER: Continuously winding & growing hot-rolled coil (cycles every 12s)
    if (growingCoilRef.current) {
      const coilU = (t % 12.0) / 12.0
      const r = THREE.MathUtils.lerp(0.40, 1.08, coilU)
      growingCoilRef.current.scale.set(r, 1, r)
      growingCoilRef.current.rotation.y -= delta * 6.0 * speedScale
    }

    // 7. Live Multi-Stage Status Pill
    if (phaseLabelRef.current) {
      const pass = Math.min(5, Math.floor(rmCycle * 5) + 1)
      const fdt = telemetry?.equipment['hsm_f7']?.temp_c?.toFixed(0) ?? '880'
      const ct = telemetry?.equipment['hsm_coiler_1']?.temp_c?.toFixed(0) ?? '580'
      phaseLabelRef.current.textContent =
        `FURNACE 1215°C (4 SLABS) • RM PASS ${pass}/5 • FM F1–F7 + 6 ISC (FDT ${fdt}°C) • ROT 15 BANKS → COILER (${ct}°C)`
    }
  })

  if (!layout) return null

  return (
    <group>
      {/* 1. Furnace Interior Cutaway Glow + 4 Stepping Slabs (Preheat -> Heat -> Soak) */}
      <mesh position={[layout.xFurnaceCenter, layout.passY + 0.18, layout.z]}>
        <boxGeometry args={[7.8, 0.85, 2.2]} />
        <meshStandardMaterial
          color="#ff6b2b"
          emissive="#ea580c"
          emissiveIntensity={0.85}
          transparent
          opacity={0.22}
          depthWrite={false}
        />
      </mesh>
      {Array.from({ length: FURNACE_SLAB_COUNT }).map((_, idx) => (
        <mesh
          key={`furnace_slab_${idx}`}
          ref={(el) => {
            furnaceSlabRefs.current[idx] = el
          }}
          position={[layout.xFurnaceCenter, layout.passY + 0.18, layout.z]}
        >
          <boxGeometry args={[1.45, 0.28, 3.95]} />
          <meshStandardMaterial
            color="#f97316"
            emissive="#f97316"
            emissiveIntensity={1.8}
            roughness={0.3}
          />
        </mesh>
      ))}

      {/* 2. Reversing Rougher Slab (5 Passes) */}
      <mesh ref={roughSlabRef} castShadow>
        <boxGeometry args={[1, 1, 1]} />
        <meshStandardMaterial
          color="#ff7a2f"
          emissive="#f97316"
          emissiveIntensity={2.1}
          roughness={0.28}
          metalness={0.35}
        />
      </mesh>

      {/* 3. Rotary Crop Shear Spark Flash */}
      <mesh ref={shearSparkRef} position={[layout.xShear, layout.passY + 0.22, layout.z]} visible={false}>
        <octahedronGeometry args={[0.8, 0]} />
        <meshStandardMaterial
          color="#fde047"
          emissive="#f97316"
          emissiveIntensity={4.5}
          transparent
          opacity={0.92}
        />
      </mesh>

      {/* 4. Fine Rolling Dynamic Strip (F1..F7) */}
      <mesh ref={fineStripRef} castShadow>
        <boxGeometry args={[1, 1, 1]} />
        <meshStandardMaterial
          color="#fb923c"
          emissive="#f97316"
          emissiveIntensity={1.7}
          roughness={0.26}
          metalness={0.45}
        />
      </mesh>

      {/* 6 Inter-Stand ISC Spray Curtains */}
      {layout.finishingStands.slice(0, -1).map((x0, idx) => {
        const midX = (x0 + layout.finishingStands[idx + 1]) * 0.5
        return (
          <mesh
            key={`isc_${idx}`}
            ref={(el) => {
              iscSprayRefs.current[idx] = el
            }}
            position={[midX, layout.passY + 0.85, layout.z]}
          >
            <boxGeometry args={[0.48, 1.5, 1.75]} />
            <meshStandardMaterial
              color="#38bdf8"
              emissive="#0ea5e9"
              emissiveIntensity={1.8}
              transparent
              opacity={0.6}
              depthWrite={false}
            />
          </mesh>
        )
      })}

      {/* 5. ROT Laminar Cooling Animated Water Curtains + Cooling Strip Gradient */}
      {layout.rotBanks.map((bx, idx) => (
        <group key={`rot_zone_${idx}`}>
          <mesh
            ref={(el) => {
              rotSprayRefs.current[idx] = el
            }}
            position={[bx, layout.passY + 0.65, layout.z]}
          >
            <boxGeometry args={[6.9, 1.35, 1.78]} />
            <meshStandardMaterial
              color="#7dd3fc"
              emissive="#38bdf8"
              emissiveIntensity={1.5}
              transparent
              opacity={0.5}
              depthWrite={false}
            />
          </mesh>
          <mesh
            ref={(el) => {
              rotStripRefs.current[idx] = el
            }}
            position={[bx, layout.passY + 0.06, layout.z]}
          >
            <boxGeometry args={[8.1, 0.075, 1.58]} />
            <meshStandardMaterial color="#fb923c" emissive="#f97316" emissiveIntensity={1.0} />
          </mesh>
        </group>
      ))}

      {/* 6. Dynamically Winding & Growing Coil on Downcoiler #1 */}
      <mesh
        ref={growingCoilRef}
        position={[layout.xCoiler, 1.52, layout.z - 0.05]}
        rotation={[Math.PI / 2, 0, 0]}
      >
        <cylinderGeometry args={[1, 1, 1.74, 32]} />
        <meshStandardMaterial
          color="#fb923c"
          emissive="#ea580c"
          emissiveIntensity={0.55}
          roughness={0.28}
          metalness={0.8}
        />
      </mesh>

      {/* Live Multi-Stage Process Ticker */}
      <Html
        position={[(layout.xFurnaceCenter + layout.xCoiler) * 0.5, 8.2, layout.z]}
        center
        distanceFactor={48}
        style={{ pointerEvents: 'none' }}
      >
        <div ref={phaseLabelRef} className="strip-phase-pill">
          FURNACE 1215°C • RM 5-PASS • FM F1–F7 + ISC • ROT 15 BANKS → COILER
        </div>
      </Html>
    </group>
  )
}
