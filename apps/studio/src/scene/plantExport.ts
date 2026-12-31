/** Copies the 3D plant, as it looks at this moment, into a scene that other 3D programs can open. */
import * as THREE from 'three'
import type { WorldDocument } from '@forgeworld/schema'

/** The group in the Studio's scene that holds everything that belongs to the plant. */
export const PLANT = 'plant'
/** `userData` of things that only help on screen, such as status lights and selection boxes. */
export const SCREEN_ONLY = { screenOnly: true }

/** Every machine in the Studio has materials of its own. Equal ones are merged, to keep the file tidy. */
function materialPool() {
  const pool = new Map<string, THREE.Material>()
  return (source: THREE.Material): THREE.Material => {
    if (!(source instanceof THREE.MeshStandardMaterial)) return source
    // The moving bands on belts and strip are drawn on a canvas. They are no part of the plant.
    const bands = source.map instanceof THREE.CanvasTexture
    const textured = Object.values(source).some((v) => v instanceof THREE.Texture)
    if (textured && !bands) return source
    const { color, roughness, metalness, emissive, emissiveIntensity, opacity, transparent, side } = source
    const key = [color.getHex(), roughness, metalness, emissive.getHex(), emissiveIntensity, opacity, transparent, side, source.vertexColors].join()
    let material = pool.get(key)
    if (!material) {
      const copy = source.clone()
      copy.map = null
      copy.name = source.name || `steel_${color.getHexString()}`
      pool.set(key, (material = copy))
    }
    return material
  }
}

export function plantSnapshot(plant: THREE.Object3D, world: WorldDocument): THREE.Scene {
  const machines = new Map(world.equipment.map((e) => [`eq_${e.id}`, e]))
  const share = materialPool()

  /** Null when nothing in it can be seen. */
  const copy = (source: THREE.Object3D): THREE.Object3D | null => {
    if (!source.visible || source.userData.screenOnly) return null
    let target: THREE.Object3D = new THREE.Group()
    if (source instanceof THREE.Mesh) {
      const material = Array.isArray(source.material) ? source.material.map(share) : share(source.material)
      if (source instanceof THREE.InstancedMesh) {
        // Few programs can read instances, so each gets its own object. They still share one shape.
        for (let i = 0; i < source.count; i++) {
          const one = new THREE.Mesh(source.geometry, material)
          const matrix = new THREE.Matrix4()
          source.getMatrixAt(i, matrix)
          matrix.decompose(one.position, one.quaternion, one.scale)
          target.add(one)
        }
      } else {
        target = new THREE.Mesh(source.geometry, material)
      }
    }
    for (const child of source.children) {
      const part = copy(child)
      if (part) target.add(part)
    }
    if (!(target instanceof THREE.Mesh) && target.children.length === 0) return null

    target.position.copy(source.position)
    target.quaternion.copy(source.quaternion)
    target.scale.copy(source.scale)
    const machine = machines.get(source.name)
    target.name = machine?.name ?? source.name
    if (machine) target.userData = { id: machine.id, archetype: machine.archetype }
    return target
  }

  const scene = new THREE.Scene()
  scene.name = world.name
  const content = copy(plant)
  if (content) scene.add(...content.children)
  return scene
}

/** Metres, Y up, with everything in one binary file. */
export async function plantToGlb(plant: THREE.Object3D, world: WorldDocument): Promise<Blob> {
  const { GLTFExporter } = await import('three/examples/jsm/exporters/GLTFExporter.js')
  const data = await new GLTFExporter().parseAsync(plantSnapshot(plant, world), { binary: true })
  return new Blob([data as ArrayBuffer], { type: 'model/gltf-binary' })
}
