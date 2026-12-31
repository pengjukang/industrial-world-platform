import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import test from 'node:test'
import { loadHmi } from './background.mjs'

const open = () => loadHmi('http://127.0.0.1:4200/hmi', { HSM_TWIN_OFFLINE: true })
const read = (w) => JSON.parse(w.eval('JSON.stringify(HSMTwin.snapshot())'))
const run = (w, seconds) => w.eval(`HSMTwin.advance(${seconds}, 0.25)`)
const until = (w, condition) =>
  w.eval(`{ let n = 0; while (!(${condition})) { if (++n > 9000) throw Error('never: ' + ${JSON.stringify(condition)}); HSMTwin.advance(1, 0.25) } }`)

/** Field names only; lists are represented by their first item. */
const shape = (v) =>
  Array.isArray(v) ? [shape(v[0])]
  : v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, shape(x)]))
  : null

async function startLine(w) {
  await w.eval('calculateAllSchedules()')
  w.eval('applyScheduleToLine()')
  while (w.eval('LineSim.state') !== 'ready') await new Promise((r) => setTimeout(r, 20))
  w.eval('LineSim.start()')
}

test('snapshots follow one slab through the line, and a second copy continues it', async () => {
  const first = await open()
  assert.equal(read(first).state, 'idle')
  await startLine(first)

  until(first, "RoughingMill.state === 'rolling'")
  assert.equal(read(first).rougher.slab, 1)
  assert.ok(read(first).furnace.slabs.length > 5)

  until(first, "FinishingMill.phase === 'rolling'")
  run(first, 5)
  const rolling = read(first)
  assert.ok(rolling.finishing.stands.every((s) => s.active && s.force_mn > 1 && s.force_mn < s.max_force_mn))
  assert.equal(rolling.rougher, null)
  assert.ok(Math.abs(rolling.finishing.fdt_c - rolling.product.fdt_target_c) < 30)

  // The bridge's tests read this sample, so its fields must match what is really sent.
  const sample = new URL('./snapshot.sample.json', import.meta.url)
  if (process.env.UPDATE_SAMPLE) await writeFile(sample, JSON.stringify(rolling, null, 1) + '\n')
  assert.deepEqual(shape(rolling), shape(JSON.parse(await readFile(sample, 'utf8'))))

  // Hand over mid-strip, through JSON like the bridge does.
  const second = await open()
  second.HANDOVER = first.eval('JSON.stringify(HSMTwin.save())')
  second.eval('HSMTwin.restore(JSON.parse(HANDOVER))')
  assert.deepEqual(read(second), rolling)

  // Without random noise both copies must stay identical to the end of the coil.
  for (const w of [first, second]) w.eval('Math.random = () => 0.5')
  for (const w of [first, second]) until(w, 'Coiler.completedCoils.length === 1')
  const [a, b] = [first, second].map(read)
  delete a.production.last.timestamp
  delete b.production.last.timestamp
  assert.deepEqual(b, a)
  assert.equal(b.production.coils, 1)
  assert.equal(second.eval('Operations.alarms.history.every(a => a.time instanceof Date)'), true)
  first.close()
  second.close()
})
