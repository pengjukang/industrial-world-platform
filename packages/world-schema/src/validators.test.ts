import test from 'node:test'
import assert from 'node:assert/strict'
import {
  WorldDocumentSchema,
  importEquipmentCsv,
  layoutProcessLine,
  validateWorld,
} from './index.js'

test('layoutProcessLine generates aligned equipment and valid flows', () => {
  const { equipment, flows } = layoutProcessLine({
    lineId: 'tcm5',
    buildingId: 'bay_mill',
    startPosition: [-10, 0, 0],
    spacing: 5,
    passlineHeight: 1.82,
    items: [
      { id: 'por', name: 'Uncoiler', archetype: 'coiler' },
      { id: 's1', name: 'Stand S1', archetype: 'mill_stand_4hi' },
      { id: 's2', name: 'Stand S2', archetype: 'mill_stand_4hi' },
    ],
  })

  const world = WorldDocumentSchema.parse({
    id: 'test-world',
    name: 'Test Plant',
    buildings: [
      {
        id: 'bay_mill',
        name: 'Mill Bay',
        position: [0, 0, 0],
        dimensions: [40, 12, 20],
      },
    ],
    equipment,
    flows,
  })

  const report = validateWorld(world)
  assert.equal(report.valid, true)
  assert.equal(report.errorCount, 0)
  assert.equal(flows.length, 2)
})

test('validateWorld detects overlapping equipment collisions', () => {
  const world = WorldDocumentSchema.parse({
    id: 'collision-world',
    name: 'Collision Test',
    equipment: [
      {
        id: 'a',
        name: 'Stand A',
        archetype: 'mill_stand_4hi',
        position: [0, 0, 0],
        dimensions: [2, 4, 3],
      },
      {
        id: 'b',
        name: 'Stand B',
        archetype: 'mill_stand_4hi',
        position: [0.5, 0, 0],
        dimensions: [2, 4, 3],
      },
    ],
  })

  const report = validateWorld(world)
  assert.equal(report.valid, false)
  assert.ok(report.issues.some((i) => i.code === 'COLLISION'))
})

test('temporary blob: model links are dropped from world documents', () => {
  const parseUrl = (glbUrl: string) =>
    WorldDocumentSchema.parse({
      id: 'w',
      name: 'W',
      equipment: [
        { id: 'a', name: 'A', archetype: 'tank', position: [0, 0, 0], asset: { glbUrl } },
      ],
    }).equipment[0].asset?.glbUrl

  assert.equal(parseUrl('blob:http://localhost:5174/dead'), undefined)
  assert.equal(parseUrl('/models/tank.glb'), '/models/tank.glb')
})

test('importEquipmentCsv parses equipment schedule rows', () => {
  const csv = `id,name,archetype,x,y,z,lineId
f1,Annealing Furnace,furnace,0,0,12,anneal
t1,Quench Tank,tank,10,0,12,anneal`
  const nodes = importEquipmentCsv(csv)
  assert.equal(nodes.length, 2)
  assert.equal(nodes[0].archetype, 'furnace')
  assert.equal(nodes[1].position[0], 10)
})
