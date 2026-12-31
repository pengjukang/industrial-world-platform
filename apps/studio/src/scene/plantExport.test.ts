import assert from 'node:assert/strict'
import test from 'node:test'
import * as THREE from 'three'
import type { WorldDocument } from '@forgeworld/schema'
import { SCREEN_ONLY, plantSnapshot } from './plantExport.ts'

const world = {
  name: 'Test plant',
  equipment: [{ id: 'f1', name: 'Finishing Stand F1', archetype: 'mill_stand_4hi' }],
} as unknown as WorldDocument

const box = (material: THREE.Material = new THREE.MeshStandardMaterial({ color: '#566780' })) =>
  new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), material)

function meshes(root: THREE.Object3D): THREE.Mesh[] {
  const found: THREE.Mesh[] = []
  root.traverse((o) => void (o instanceof THREE.Mesh && found.push(o)))
  return found
}

test('machines keep their place and get their names, without the screen helpers', () => {
  const plant = new THREE.Group()
  const machine = new THREE.Group()
  machine.name = 'eq_f1'
  machine.position.set(5, 0, -12)
  machine.rotation.y = 1
  const helper = box()
  helper.userData = { ...SCREEN_ONLY }
  const hidden = box()
  hidden.visible = false
  machine.add(box(), helper, hidden, new THREE.Group())
  plant.add(machine)

  const scene = plantSnapshot(plant, world)
  assert.equal(scene.name, 'Test plant')
  const copy = scene.getObjectByName('Finishing Stand F1')!
  assert.deepEqual(copy.position.toArray(), [5, 0, -12])
  assert.ok(Math.abs(copy.rotation.y - 1) < 1e-9)
  assert.deepEqual(copy.userData, { id: 'f1', archetype: 'mill_stand_4hi' })
  assert.equal(copy.children.length, 1)
  assert.equal(machine.children.length, 4) // the Studio's own scene is untouched
})

test('repeated columns become separate objects in the right places', () => {
  const plant = new THREE.Group()
  const columns = new THREE.InstancedMesh(new THREE.BoxGeometry(), new THREE.MeshStandardMaterial(), 3)
  for (let i = 0; i < 3; i++) columns.setMatrixAt(i, new THREE.Matrix4().makeTranslation(i * 6, 5, 0))
  plant.add(columns)
  const copies = meshes(plantSnapshot(plant, world))
  assert.deepEqual(copies.map((m) => m.position.x), [0, 6, 12])
  assert.ok(copies.every((m) => m.geometry === columns.geometry && !(m instanceof THREE.InstancedMesh)))
})

test('equal materials are shared, and pictures on imported models stay', () => {
  const plant = new THREE.Group()
  const picture = new THREE.MeshStandardMaterial({ map: new THREE.Texture() })
  const bands = new THREE.MeshStandardMaterial({ color: '#566780', map: new THREE.CanvasTexture({} as HTMLCanvasElement) })
  plant.add(box(), box(), box(new THREE.MeshStandardMaterial({ color: '#ff0000' })), box(picture), box(bands))
  const used = meshes(plantSnapshot(plant, world)).map((m) => m.material as THREE.MeshStandardMaterial)
  assert.equal(used[0], used[1])
  assert.notEqual(used[0], used[2])
  assert.equal(used[3], picture)
  assert.equal(used[4], used[0]) // the canvas bands are dropped
  assert.ok(bands.map) // but not from the Studio
})
