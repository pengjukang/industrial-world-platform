import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import type { WorldDocument } from '@forgeworld/schema'
import { millLayout, toX } from './millLayout.ts'

const world = (id: string): WorldDocument =>
  JSON.parse(readFileSync(new URL(`../../../../worlds/${id}.world.json`, import.meta.url), 'utf8'))
const x = (w: WorldDocument, id: string) => w.equipment.find((e) => e.id === id)!.position[0]

test('strip positions in the model land on the matching machine', () => {
  const w = world('es_hsm_v31')
  const layout = millLayout(w, 5.5)!
  for (let i = 0; i < 7; i++) assert.equal(toX(layout.finishing, i * 5.5), x(w, `hsm_f${i + 1}`))
  assert.equal(toX(layout.finishing, 2.5 * 5.5), (x(w, 'hsm_f3') + x(w, 'hsm_f4')) / 2)
  assert.equal(toX(layout.runout, 120), x(w, 'hsm_coiler_1'))
  assert.equal(toX(layout.runout, 5000), x(w, 'hsm_coiler_1'))

  // Banks 1-4 belong to the first cooling unit, 5-8 to the second, 9-12 to the third.
  layout.banks.forEach(([x0, x1], i) => {
    const centre = x(w, `hsm_rot_bank_${Math.floor(i / 4) + 1}`)
    assert.ok(x0 >= centre - 4.01 && x1 <= centre + 4.01, `bank ${i + 1}`)
  })
})

test('material only ever moves downstream as its position grows', () => {
  for (const id of ['es_hsm_v31', 'hsm_hot_strip_mill']) {
    const layout = millLayout(world(id), 5.5)!
    for (const track of [layout.finishing, layout.runout]) {
      for (let m = 0; m < 130; m += 0.5) assert.ok(toX(track, m + 0.5) >= toX(track, m), id)
    }
  }
})

test('other plants have no mill layout', () => {
  assert.equal(millLayout(world('tcm5_plant'), 5.5), null)
})

test('the line runs through the machines in the order of the model', () => {
  const w = world('es_hsm_v31')
  const layout = millLayout(w, 5.5)!
  const order = ['hsm_furnace_1', 'hsm_descaler', 'hsm_rougher_rm', 'hsm_scale_breaker', 'hsm_coilbox', 'hsm_f1']
  const xs = order.map((id) => x(w, id))
  assert.deepEqual(xs, [...xs].sort((a, b) => a - b))
  assert.equal(layout.xCoilbox, x(w, 'hsm_coilbox'))
  assert.deepEqual(layout.descalers, [x(w, 'hsm_descaler'), x(w, 'hsm_scale_breaker')])
})
