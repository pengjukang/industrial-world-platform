import { useLayoutEffect, useRef, type ReactNode } from 'react'
import * as THREE from 'three'
import type { Vec3 } from '@forgeworld/schema'

const matrix = new THREE.Matrix4()

/** Draws many identical boxes in a single draw call. */
export function BoxInstances({
  size,
  positions,
  shadows = false,
  children,
}: {
  size: Vec3
  positions: Vec3[]
  shadows?: boolean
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
