import { useMemo, useRef, type Ref } from 'react'
import { useFrame } from '@react-three/fiber'
import { Html } from '@react-three/drei'
import * as THREE from 'three'
import type { WorldDocument } from '@forgeworld/schema'
import { telemetryStore, useIsTwin } from '../live/telemetryStore'
import { millLayout, toX, type MillLayout } from './millLayout'

const PASS_Y = 1.88
const STRIP_WIDTH = 1.58
const STAND_SPACING_M = 5.5
const MAX_SLABS = 12
const SPRAY_ZONES = 6
const { lerp, clamp } = THREE.MathUtils

/** Approximate colour of hot steel. Below about 550 °C it no longer glows visibly. */
const GLOW: [number, THREE.Color, number][] = [
  [20, new THREE.Color('#475569'), 0],
  [520, new THREE.Color('#4a4046'), 0.05],
  [650, new THREE.Color('#7f1d1d'), 0.6],
  [800, new THREE.Color('#c2410c'), 1.1],
  [950, new THREE.Color('#f97316'), 1.6],
  [1100, new THREE.Color('#fbbf24'), 2],
  [1250, new THREE.Color('#fde68a'), 2.4],
]

/** Steel whose temperature is not measured is plain grey, so that it claims nothing. */
const UNMEASURED = new THREE.Color('#94a3b8')

function heat(mesh: THREE.Mesh, tempC: number | null) {
  const material = mesh.material as THREE.MeshStandardMaterial
  if (tempC === null) {
    material.color.copy(UNMEASURED)
    material.emissiveIntensity = 0
    return
  }
  let i = 1
  while (i < GLOW.length - 1 && tempC > GLOW[i][0]) i++
  const [t0, c0, e0] = GLOW[i - 1]
  const [t1, c1, e1] = GLOW[i]
  const u = clamp((tempC - t0) / (t1 - t0), 0, 1)
  material.color.lerpColors(c0, c1, u)
  material.emissive.copy(material.color)
  material.emissiveIntensity = lerp(e0, e1, u)
}

/** Lay a piece of strip from x0 to x1, or hide it when nothing is left of it. */
function lay(mesh: THREE.Mesh | null, x0: number, x1: number, thicknessMm: number, tempC: number | null) {
  if (!mesh) return
  mesh.visible = x1 - x0 > 0.02
  if (!mesh.visible) return
  // Thin strip would be invisible at true scale, so thickness is exaggerated.
  const height = 0.03 + thicknessMm * 0.0011
  mesh.position.x = (x0 + x1) / 2
  mesh.position.y = PASS_Y + height / 2
  mesh.scale.set(x1 - x0, height, STRIP_WIDTH)
  heat(mesh, tempC)
}

const hide = (mesh: THREE.Object3D | null) => {
  if (mesh) mesh.visible = false
}

/** Blend two readings of the same piece of steel. A different piece starts at its own place. */
function between(from: number | null | undefined, to: number, blend: number, same: boolean) {
  return same && from !== null && from !== undefined ? lerp(from, to, blend) : to
}

/**
 * Draws the material in the hot strip mill exactly where the HMI's process models have it:
 * slabs in the furnace, the reversing bar, the coilbox, the strip through F1-F7 with its
 * inter-stand sprays, laminar cooling, and the coil as it winds.
 */
export function MillProcess3D({ world }: { world: WorldDocument }) {
  const isTwin = useIsTwin()
  const layout = useMemo(() => millLayout(world, STAND_SPACING_M), [world])
  if (!isTwin || !layout) return null
  return <MillMaterial layout={layout} />
}

function MillMaterial({ layout }: { layout: MillLayout }) {
  const slabs = useRef<(THREE.Mesh | null)[]>([])
  const bar = useRef<THREE.Mesh>(null)
  const boxCoil = useRef<THREE.Mesh>(null)
  const feed = useRef<THREE.Mesh>(null)
  const strip = useRef<(THREE.Mesh | null)[]>([])
  const sprays = useRef<(THREE.Mesh | null)[]>([])
  const runout = useRef<(THREE.Mesh | null)[]>([])
  const water = useRef<(THREE.Mesh | null)[]>([])
  const coil = useRef<THREE.Mesh>(null)
  const jets = useRef<(THREE.Mesh | null)[]>([])
  const label = useRef<HTMLDivElement>(null)

  const { z, xCoilbox, stands } = layout
  const xDelivery = layout.finishing[layout.finishing.length - 1][1]

  useFrame((state, delta) => {
    const live = telemetryStore.processNow()
    const running = telemetryStore.get()?.controls.running ?? false
    if (!live) {
      const all = [...slabs.current, bar.current, boxCoil.current, feed.current, ...strip.current]
      for (const mesh of [...all, ...sprays.current, ...runout.current, ...water.current, ...jets.current, coil.current]) {
        hide(mesh)
      }
      if (label.current) label.current.textContent = telemetryStore.waiting() ?? ''
      return
    }
    const { from, to, blend } = live
    const isPlant = telemetryStore.get()?.live_source === 'plant'
    /** Stands in for a reading the simulation has for only part of the strip; never for the plant. */
    const typical = (tempC: number) => (isPlant ? null : tempC)

    // Furnace: slabs advance with their residence time and glow with their surface temperature.
    const before = new Map(from.furnace.slabs.map((s) => [s.id, s]))
    slabs.current.forEach((mesh, i) => {
      if (!mesh) return
      const slab = to.furnace.slabs[i]
      mesh.visible = Boolean(slab)
      if (!slab) return
      const old = before.get(slab.id)
      const progress = clamp(between(old?.progress, slab.progress, blend, Boolean(old)), 0, 1)
      mesh.position.x = layout.xFurnace + (progress - 0.5) * (layout.furnaceLength - 0.7)
      heat(mesh, slab.temp_c)
    })

    // One bar at a time between the furnace and the coilbox.
    const xEntry = layout.xRougher - layout.rougherReach
    const xExit = layout.xRougher + layout.rougherReach
    const minLength = layout.rougherReach * 0.5
    if (to.rougher) {
      const now = to.rougher
      const position = between(from.rougher?.position, now.position, blend, from.rougher?.slab === now.slab)
      const length = lerp(minLength, layout.rougherReach * 1.35, clamp(((now.length_m ?? 10) - 10) / 61, 0, 1))
      const x = lerp(xEntry, xExit, position)
      lay(bar.current, x - length / 2, Math.min(x + length / 2, layout.xCoilboxEntry), now.thickness_mm ?? 100, now.temp_c)
    } else if (to.descaler && to.descaler.position !== null) {
      const now = to.descaler
      const position = between(from.descaler?.position, to.descaler.position, blend, from.descaler?.slab === now.slab)
      const x = lerp(layout.xFurnace + layout.furnaceLength / 2, xEntry, clamp(position, 0, 1))
      lay(bar.current, x - minLength / 2, x + minLength / 2, to.product.slab_mm ?? 250, now.temp_c)
    } else if (to.bar_descaler && to.bar_descaler.position !== null) {
      const now = to.bar_descaler
      const position = between(from.bar_descaler?.position, to.bar_descaler.position, blend, from.bar_descaler?.slab === now.slab)
      const half = (layout.rougherReach * 1.35) / 2
      const x = lerp(xExit, layout.xCoilboxEntry + half, clamp(position, 0, 1))
      lay(bar.current, x - half, Math.min(x + half, layout.xCoilboxEntry), 35, now.temp_c)
    } else {
      hide(bar.current)
    }

    // Coilbox, and the bar it feeds to F1.
    const box = to.coilbox
    if (boxCoil.current) {
      boxCoil.current.visible = Boolean(box?.diameter_mm)
      if (box?.diameter_mm) {
        const same = from.coilbox?.slab === box.slab
        const radius = between(from.coilbox?.diameter_mm, box.diameter_mm, blend, same) / 2000
        boxCoil.current.scale.set(radius, 1, radius)
        boxCoil.current.position.y = PASS_Y + 0.12 + radius
        if (running && box.state !== 'holding') boxCoil.current.rotation.y -= Math.min(delta, 0.05) * 5
        heat(boxCoil.current, box.temp_c)
      }
    }
    const fm = to.finishing
    const rolling = fm.head_m !== null && fm.tail_m !== null && fm.entry_length_m !== null
    if (box?.state === 'uncoiling') {
      const same = from.coilbox?.slab === box.slab
      const uncoiled = between(from.coilbox?.uncoiled, box.uncoiled, blend, same)
      lay(feed.current, xCoilbox, lerp(xCoilbox, stands[0], uncoiled), 35, box.temp_c)
    } else if (rolling) {
      const same = from.finishing.slab === fm.slab
      const tail = between(from.finishing.tail_m, fm.tail_m!, blend, same)
      const xTail = lerp(xCoilbox, stands[0], clamp(1 + tail / fm.entry_length_m!, 0, 1))
      lay(feed.current, xTail, stands[0], 35, fm.entry_c ?? typical(1000))
    } else {
      hide(feed.current)
    }

    // Finishing train: each piece between two stands has that stand's exit gauge and temperature.
    if (rolling) {
      const same = from.finishing.slab === fm.slab
      const xHead = toX(layout.finishing, between(from.finishing.head_m, fm.head_m!, blend, same))
      const xTail = toX(layout.finishing, between(from.finishing.tail_m, fm.tail_m!, blend, same))
      strip.current.forEach((mesh, i) => {
        const x0 = stands[i]
        const x1 = stands[i + 1] ?? xDelivery
        const stand = fm.stands[i]
        const temp = stand.exit_c ?? fm.stands[i + 1]?.exit_c ?? fm.entry_c ?? typical(900)
        lay(mesh, Math.max(x0, xTail), Math.min(x1, xHead), stand.exit_mm ?? 2, temp)
      })
    } else {
      strip.current.forEach(hide)
    }
    const ripple = 0.85 + 0.15 * Math.sin(state.clock.elapsedTime * 16)
    const showWater = (mesh: THREE.Mesh | null, flow: number | null | undefined) => {
      if (!mesh) return
      const flowPct = flow ?? 0
      mesh.visible = flowPct > 1
      const material = mesh.material as THREE.MeshStandardMaterial
      material.opacity = (0.12 + (flowPct / 100) * 0.45) * (running ? ripple : 1)
    }
    sprays.current.forEach((mesh, i) => showWater(mesh, fm.spray_pct[i] ?? 0))
    // Each descaler sprays only while its own bar is under the headers.
    const descaling = [to.descaler, to.bar_descaler]
    jets.current.forEach((mesh, i) => {
      const x = layout.descalers[i]
      const steel = bar.current
      const covered = x !== null && steel?.visible &&
        Math.abs(steel.position.x - x) <= steel.scale.x / 2
      const spraying = descaling[i] && (covered || descaling[i].position === null)
      showWater(mesh, spraying && x !== null ? 100 : 0)
    })

    // Runout table and laminar cooling, bank by bank.
    const rot = to.runout
    if (rot.head_m !== null && rot.tail_m !== null) {
      const same = from.runout.slab === rot.slab
      const xHead = toX(layout.runout, between(from.runout.head_m, rot.head_m, blend, same))
      const tail = between(from.runout.tail_m, rot.tail_m, blend, same)
      // Until the tail leaves F7, the strip reaches back to the mill without a gap.
      const xTail = tail < 0 ? xDelivery : toX(layout.runout, tail)
      runout.current.forEach((mesh, i) => {
        const [start, x1] = layout.runoutPieces[i]
        const x0 = i === 0 ? xDelivery : start
        const temp = rot.banks[i]?.temp_c ?? rot.entry_c ?? typical(800)
        lay(mesh, Math.max(x0, xTail), Math.min(x1, xHead), to.product.thickness_mm ?? 2, temp)
      })
    } else {
      runout.current.forEach(hide)
    }
    water.current.forEach((mesh, i) => showWater(mesh, rot.banks[i]?.flow_pct ?? 0))

    // Coil on the mandrel, at its true diameter.
    if (coil.current) {
      const now = to.coiler
      coil.current.visible = now.diameter_mm !== null
      if (now.diameter_mm !== null) {
        const same = from.coiler.slab === now.slab
        const radius = between(from.coiler.diameter_mm, now.diameter_mm, blend, same) / 2000
        coil.current.scale.set(radius, 1, radius)
        if (running) {
          const turn = Math.min((now.speed_ms ?? 0) / radius, 14)
          coil.current.rotation.y -= Math.min(delta, 0.05) * turn
        }
        heat(coil.current, now.temp_c ?? typical(550))
      }
    }

    if (label.current) {
      const { production, product } = to
      const text = [
        isPlant && `${telemetryStore.get()?.simulated_plc ? 'SIMULATED PLC' : 'REAL PLANT'} • strip position estimated`,
        product.grade,
        product.slab_mm !== null && product.thickness_mm !== null && `${product.slab_mm} → ${product.thickness_mm} mm`,
        production && `${production.coils} of ${production.planned} coils • ${production.tons.toFixed(0)} t`,
      ].filter(Boolean).join(' • ')
      if (label.current.textContent !== text) label.current.textContent = text
    }
  })

  return (
    <group>
      {Array.from({ length: MAX_SLABS }, (_, i) => (
        <mesh
          key={i}
          ref={(el) => { slabs.current[i] = el }}
          position={[layout.xFurnace, PASS_Y + 0.18, z]}
          visible={false}
        >
          <boxGeometry args={[0.42, 0.28, layout.furnaceDepth + 0.16]} />
          <meshStandardMaterial roughness={0.4} />
        </mesh>
      ))}

      <Steel meshRef={bar} z={z} />
      <Steel meshRef={feed} z={z} />
      {stands.map((x, i) => (
        <Steel key={x} meshRef={(el) => { strip.current[i] = el }} z={z} />
      ))}
      {layout.runoutPieces.map(([x], i) => (
        <Steel key={x} meshRef={(el) => { runout.current[i] = el }} z={z} />
      ))}

      <Coil meshRef={boxCoil} position={[xCoilbox, PASS_Y + 1, z]} />
      <Coil meshRef={coil} position={[layout.xCoiler, 1.52, z - 0.05]} />

      {Array.from({ length: Math.min(SPRAY_ZONES, stands.length - 1) }, (_, i) => (
        <Water
          key={i}
          meshRef={(el) => { sprays.current[i] = el }}
          position={[(stands[i] + stands[i + 1]) / 2, PASS_Y + 0.75, z]}
          size={[0.48, 1.4, 1.75]}
        />
      ))}
      {layout.descalers.map((x, i) => (
        <Water
          key={i}
          meshRef={(el) => { jets.current[i] = el }}
          position={[x ?? 0, PASS_Y + 0.16, z]}
          size={[0.5, 1.05, 1.75]}
        />
      ))}
      {layout.banks.map(([x0, x1], i) => (
        <Water
          key={i}
          meshRef={(el) => { water.current[i] = el }}
          position={[(x0 + x1) / 2, PASS_Y + 0.7, z]}
          size={[(x1 - x0) * 0.82, 1.35, 1.78]}
        />
      ))}

      <Html
        position={[(layout.xFurnace + layout.xCoiler) / 2, 8.2, z - 6]}
        center
        style={{ pointerEvents: 'none' }}
      >
        <div ref={label} className="strip-phase-pill" />
      </Html>
    </group>
  )
}

type MeshRef = Ref<THREE.Mesh>

function Steel({ meshRef, z }: { meshRef: MeshRef; z: number }) {
  return (
    <mesh ref={meshRef} position={[0, PASS_Y, z]} visible={false} castShadow>
      <boxGeometry args={[1, 1, 1]} />
      <meshStandardMaterial roughness={0.35} metalness={0.4} />
    </mesh>
  )
}

function Coil({ meshRef, position }: { meshRef: MeshRef; position: [number, number, number] }) {
  return (
    <mesh ref={meshRef} position={position} rotation={[Math.PI / 2, 0, 0]} visible={false} castShadow>
      <cylinderGeometry args={[1, 1, 1.74, 32]} />
      <meshStandardMaterial roughness={0.35} metalness={0.6} />
    </mesh>
  )
}

function Water({
  meshRef,
  position,
  size,
}: {
  meshRef: MeshRef
  position: [number, number, number]
  size: [number, number, number]
}) {
  return (
    <mesh ref={meshRef} position={position} visible={false}>
      <boxGeometry args={size} />
      <meshStandardMaterial
        color="#7dd3fc"
        emissive="#38bdf8"
        emissiveIntensity={1.2}
        transparent
        depthWrite={false}
      />
    </mesh>
  )
}
