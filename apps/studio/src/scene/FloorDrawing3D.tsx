import { Suspense, useEffect, useMemo, useState } from 'react'
import { useThree } from '@react-three/fiber'
import { useGLTF } from '@react-three/drei'
import * as THREE from 'three'
import type { FloorDrawing } from '@forgeworld/schema'
import { GlbErrorBoundary } from './EquipmentMesh3D'

/** Just above the floors of the bays and their painted lines. */
const HEIGHT = 0.07

function Lines({ url }: { url: string }) {
  const { scene } = useGLTF(url)
  const model = useMemo(() => scene.clone(), [scene])
  return <primitive object={model} />
}

export function FloorDrawing3D({ drawing }: { drawing: FloorDrawing }) {
  const [x, z] = drawing.position
  return (
    <group position={[x, HEIGHT, z]} rotation={[0, drawing.rotationY, 0]}>
      <GlbErrorBoundary key={drawing.url} fallback={null}>
        <Suspense fallback={null}>
          <Lines url={drawing.url} />
        </Suspense>
      </GlbErrorBoundary>
    </group>
  )
}

/** Reports the floor point under a click, also through machines. Dragging still turns the view. */
export function FloorPicker({ onPick }: { onPick: (x: number, z: number) => void }) {
  const { gl, camera } = useThree()
  const [picked, setPicked] = useState<THREE.Vector3 | null>(null)
  useEffect(() => {
    const canvas = gl.domElement
    let down: [number, number] | null = null
    const press = (e: PointerEvent) => {
      down = e.button === 0 ? [e.clientX, e.clientY] : null
    }
    const release = (e: PointerEvent) => {
      if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 4) return
      const box = canvas.getBoundingClientRect()
      const pointer = new THREE.Vector2(
        ((e.clientX - box.left) / box.width) * 2 - 1,
        1 - ((e.clientY - box.top) / box.height) * 2
      )
      const ray = new THREE.Raycaster()
      ray.setFromCamera(pointer, camera)
      const point = ray.ray.intersectPlane(new THREE.Plane(new THREE.Vector3(0, 1, 0), -HEIGHT), new THREE.Vector3())
      if (!point) return
      setPicked(point)
      onPick(point.x, point.z)
    }
    const cursor = canvas.style.cursor
    canvas.style.cursor = 'crosshair'
    canvas.addEventListener('pointerdown', press, true)
    canvas.addEventListener('pointerup', release, true)
    return () => {
      canvas.style.cursor = cursor
      canvas.removeEventListener('pointerdown', press, true)
      canvas.removeEventListener('pointerup', release, true)
    }
  }, [gl, camera, onPick])

  if (!picked) return null
  return (
    <mesh position={picked} rotation={[-Math.PI / 2, 0, 0]} renderOrder={10}>
      <ringGeometry args={[0.18, 0.28, 32]} />
      <meshBasicMaterial color="#f59e0b" depthTest={false} transparent toneMapped={false} />
    </mesh>
  )
}
