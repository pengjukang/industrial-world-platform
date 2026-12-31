import test from 'node:test'
import assert from 'node:assert/strict'
import {
  WorldDocumentSchema,
  applyWorldPatch,
  checkThresholds,
  diffWorld,
  getPortWorldPosition,
  importEquipmentCsv,
  isEmptyPatch,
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

test('importEquipmentCsv handles quoted fields and rejects bad numbers', () => {
  const [tank] = importEquipmentCsv(
    'id,name,archetype,x,y,z\r\n# comment\r\nt1,"Tank, ""quench""",tank,10,0,12\r\n'
  )
  assert.equal(tank.name, 'Tank, "quench"')
  assert.equal(tank.archetype, 'tank')
  assert.deepEqual(tank.position, [10, 0, 12])

  assert.throws(() => importEquipmentCsv('id,x\nt1,10m'), /row 2.*10m/)
  assert.throws(() => importEquipmentCsv('id,name\nt1,"oops'), /unclosed quote/)
})

const makeWorld = (ids: string[]) =>
  WorldDocumentSchema.parse({
    id: 'w',
    name: 'W',
    equipment: ids.map((id, i) => ({
      id,
      name: id,
      archetype: 'tank',
      position: [i * 10, 0, 0],
    })),
  })

test('patches from two editors combine, and undo reverses only its own edit', () => {
  const base = makeWorld(['a', 'b', 'c'])
  const mine = {
    ...base,
    equipment: base.equipment
      .filter((e) => e.id !== 'c')
      .map((e) => (e.id === 'a' ? { ...e, name: 'mine' } : e)),
  }
  const theirs = {
    ...base,
    equipment: [
      ...base.equipment.map((e) => (e.id === 'b' ? { ...e, name: 'theirs' } : e)),
      ...makeWorld(['d']).equipment,
    ],
  }
  const both = applyWorldPatch(theirs, diffWorld(base, mine))
  assert.deepEqual(both.equipment.map((e) => e.name), ['mine', 'theirs', 'd'])

  const undone = applyWorldPatch(both, diffWorld(mine, base))
  assert.deepEqual(undone.equipment.map((e) => e.name).sort(), ['a', 'c', 'd', 'theirs'])

  assert.ok(isEmptyPatch(diffWorld(base, { ...base })))
  assert.throws(() => applyWorldPatch({ ...base, id: 'x' }, diffWorld(base, mine)), /"x" is open/)
})

test('checkThresholds reports the most severe limit passed', () => {
  const binding = {
    tag: 't',
    equipmentId: 'e',
    property: 'force' as const,
    unit: 'kN',
    nominal: 1,
    warnThreshold: 10,
    alarmThreshold: 20,
  }
  const severity = (t: number) => checkThresholds([binding], { t })[0]?.severity
  assert.deepEqual([5, 15, 25].map(severity), [undefined, 'warning', 'alarm'])
  assert.deepEqual(checkThresholds([binding], {}), [])
})

test('port positions scale before rotating', () => {
  const node = WorldDocumentSchema.parse({
    id: 'w',
    name: 'W',
    equipment: [
      {
        id: 'a',
        name: 'A',
        archetype: 'tank',
        position: [0, 0, 0],
        rotation: [0, Math.PI / 2, 0],
        scale: [3, 1, 1],
        ports: [{ id: 'out', kind: 'pipe_out', localOffset: [1, 0, 0] }],
      },
    ],
  }).equipment[0]
  const [x, , z] = getPortWorldPosition(node, 'out')!
  assert.ok(Math.abs(x) < 1e-9 && Math.abs(z + 3) < 1e-9)
})

test('building containment follows the building rotation', () => {
  const issues = (rotationY: number) =>
    validateWorld(
      WorldDocumentSchema.parse({
        id: 'w',
        name: 'W',
        buildings: [
          { id: 'b', name: 'B', position: [5, 0, 5], rotationY, dimensions: [40, 10, 6] },
        ],
        equipment: [
          { id: 'a', name: 'A', archetype: 'tank', buildingId: 'b', position: [5, 0, 18] },
        ],
      })
    ).issues.map((i) => i.code)
  assert.deepEqual(issues(0), ['OUTSIDE_BUILDING'])
  assert.deepEqual(issues(Math.PI / 2), [])
})

test('a floor drawing can be added, moved and removed without touching other edits', () => {
  const base = WorldDocumentSchema.parse({ id: 'w', name: 'W' })
  assert.equal(base.drawing, undefined)
  const drawing = { name: 'hall.dxf', url: '/uploads/hall.glb', position: [1, 2] as [number, number], rotationY: 0 }
  const added = { ...base, drawing }
  assert.deepEqual(applyWorldPatch(base, diffWorld(base, added)).drawing, drawing)
  // An edit of something else must not bring back an old drawing.
  assert.equal('drawing' in diffWorld(base, { ...base, equipment: [] }), false)
  // As sent over the wire, where a missing value and null are different things.
  const removal = JSON.parse(JSON.stringify(diffWorld(added, base)))
  assert.equal(isEmptyPatch(removal), false)
  assert.equal(applyWorldPatch(added, removal).drawing, undefined)
})
