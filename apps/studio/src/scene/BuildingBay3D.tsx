import { memo, useMemo, useRef } from 'react'
import { useFrame } from '@react-three/fiber'
import { Html } from '@react-three/drei'
import * as THREE from 'three'
import type { BuildingBay, Vec3 } from '@forgeworld/schema'
import { lighten } from './lighten'
import { BoxInstances } from './BoxInstances'

interface BuildingBay3DProps {
  bay: BuildingBay
  running: boolean
  showLabels: boolean
}

export const BuildingBay3D = memo(function BuildingBay3D({ bay, running, showLabels }: BuildingBay3DProps) {
  const craneRef = useRef<THREE.Group>(null)
  const [lenX, heightY, widthZ] = bay.dimensions
  const halfX = lenX / 2
  const halfZ = widthZ / 2

  const { columns, trusses } = useMemo(() => {
    const count = Math.max(3, Math.round(lenX / 6) + 1)
    const xs = Array.from({ length: count }, (_, i) => -halfX + (i / (count - 1)) * lenX)
    return {
      columns: xs.flatMap((x): Vec3[] => [
        [x, heightY / 2, -halfZ + 0.35],
        [x, heightY / 2, halfZ - 0.35],
      ]),
      trusses: xs.map((x): Vec3 => [x, heightY - 0.25, 0]),
    }
  }, [lenX, heightY, halfX, halfZ])

  useFrame((state) => {
    if (!craneRef.current || !running) return
    const travel = Math.max(2, halfX - 4)
    craneRef.current.position.x =
      Math.sin(state.clock.elapsedTime * 0.14 + bay.position[2]) * travel
  })

  return (
    <group position={bay.position} rotation={[0, bay.rotationY, 0]}>
      <mesh position={[0, 0.02, 0]} receiveShadow>
        <boxGeometry args={[lenX, 0.04, widthZ]} />
        <meshStandardMaterial
          color={bay.style.floorColor}
          roughness={0.85}
          metalness={0.14}
        />
      </mesh>

      {[-halfZ + 1.2, halfZ - 1.2].map((z) => (
        <mesh key={z} position={[0, 0.048, z]}>
          <boxGeometry args={[lenX - 1.2, 0.012, 0.16]} />
          <meshStandardMaterial color={bay.style.accentColor} roughness={0.45} />
        </mesh>
      ))}

      <BoxInstances size={[0.42, heightY, 0.42]} positions={columns} shadows>
        <meshStandardMaterial
          color={lighten(bay.style.structureColor, 0.3)}
          roughness={0.55}
          metalness={0.3}
        />
      </BoxInstances>
      <BoxInstances size={[0.26, 0.36, widthZ - 0.5]} positions={trusses}>
        <meshStandardMaterial
          color={lighten(bay.style.structureColor, 0.3)}
          roughness={0.6}
          metalness={0.3}
        />
      </BoxInstances>

      {bay.crane?.enabled && (
        <group>
          {[-halfZ + 0.65, halfZ - 0.65].map((z) => (
            <mesh key={z} position={[0, bay.crane!.railHeight, z]}>
              <boxGeometry args={[lenX - 0.4, 0.32, 0.26]} />
              <meshStandardMaterial color="#71829b" roughness={0.5} metalness={0.3} />
            </mesh>
          ))}
          <group ref={craneRef} position={[0, bay.crane.railHeight + 0.35, 0]}>
            {[-0.5, 0.5].map((x) => (
              <mesh key={x} position={[x, 0, 0]} castShadow>
                <boxGeometry args={[0.34, 0.65, widthZ - 1.1]} />
                <meshStandardMaterial color="#ca8a04" roughness={0.42} metalness={0.48} />
              </mesh>
            ))}
            <mesh position={[0, -0.4, 0]}>
              <boxGeometry args={[1.25, 0.42, 1.4]} />
              <meshStandardMaterial color="#71829b" roughness={0.4} metalness={0.3} />
            </mesh>
          </group>
        </group>
      )}

      {showLabels && (
        <Html
          position={[-halfX + 4, heightY + 0.9, -halfZ + 1]}
          center
          distanceFactor={36}
          style={{ pointerEvents: 'none' }}
        >
          <div className="bay-label">{bay.name}</div>
        </Html>
      )}
    </group>
  )
})
