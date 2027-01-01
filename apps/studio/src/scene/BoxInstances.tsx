import { useLayoutEffect, useRef, type ReactNode } from 'react'
import * as THREE from 'three'
import type { Vec3 } from '@forgeworld/schema'

const matrix = new THREE.Matrix4()
const tint = new THREE.Color()

/** Draws many identical boxes in a single draw call. */
export function BoxInstances({
  size,
  positions,
  shadows = false,
  colors,
  children,
}: {
  size: Vec3
  positions: Vec3[]
  shadows?: boolean
  /** One colour per box; the material should then be white. */
  colors?: string[]
  children: ReactNode
}) {
  const ref = useRef<THREE.InstancedMesh>(null)

  useLayoutEffect(() => {
    const mesh = ref.current
    if (!mesh) return
    positions.forEach((p, i) => mesh.setMatrixAt(i, matrix.makeTranslation(...p)))
    mesh.instanceMatrix.needsUpdate = true
    mesh.computeBoundingSphere()
  }, [positions])

  useLayoutEffect(() => {
    const mesh = ref.current
    if (!mesh || !colors) return
    colors.forEach((c, i) => mesh.setColorAt(i, tint.set(c)))
    if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true
  }, [colors, positions])

  return (
    <instancedMesh
      key={positions.length}
      ref={ref}
      args={[undefined, undefined, positions.length]}
      castShadow={shadows}
      receiveShadow={shadows}
    >
      <boxGeometry args={size} />
      {children}
    </instancedMesh>
  )
}
