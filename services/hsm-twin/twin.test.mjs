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

test('the roll force alarm goes off at a stand limit and clears again', async () => {
  const w = await open()
  await startLine(w)
  const alarm = () => w.eval("Operations.alarms.active.find((a) => a.id === 'force_high')?.message")
  const light = () => w.eval("document.getElementById('limitForce').textContent")

  // Idle stands hold planned forces, which must not count.
  w.eval('FM_Config.stands[2].maxForce = 5; Operations.checkAlarms()')
  assert.equal(alarm(), undefined)
  w.eval('FM_Config.stands[2].maxForce = 32')

  until(w, "FinishingMill.phase === 'rolling'")
  run(w, 5)
  w.eval('Operations.checkAlarms()')
  assert.equal(alarm(), undefined)
  assert.equal(light(), 'OK')

  w.eval('FM_Config.stands[2].maxForce = 10')
  run(w, 5)
  assert.equal(alarm(), 'F3 roll force HIGH: 10.0 MN (limit 10 MN)')
  assert.equal(light(), 'ALARM')

  w.eval('FM_Config.stands[2].maxForce = 32')
  run(w, 5)
  assert.equal(alarm(), undefined)
  assert.equal(light(), 'OK')
  w.close()
})

test('the strip is cooled and coiled while the rest is still being rolled', async () => {
  const w = await open()
  await startLine(w)
  until(w, "FinishingMill.phase === 'rolling'")
  assert.equal(w.eval('ROT.state'), 'cooling')

  let overlapped = 0
  while (w.eval('Coiler.completedCoils.length') === 0) {
    run(w, 1)
    const { finishing, runout, coiler } = read(w)
    if (finishing.slab === null || runout.slab === null) continue
    assert.equal(runout.slab, finishing.slab)
    // Every metre that left F7 is on the table or on the coil.
    const { rolled, wound, length } = JSON.parse(w.eval(
      'JSON.stringify({ rolled: FinishingMill.rolledLength, wound: Coiler.lengthWound, length: ROT.stripLength })'))
    assert.ok(Math.abs(runout.head_m - rolled) < 0.01)
    if (coiler.slab !== null) {
      overlapped++
      assert.equal(coiler.slab, finishing.slab)
      assert.ok(Math.abs(wound - (rolled - runout.length_m)) < 0.01)
      assert.ok(wound < length)
    }
  }
  assert.ok(overlapped > 60)

  const coil = read(w).production.last
  assert.ok(Math.abs(coil.ct - 550) < 15)
  // Thickness x length must fill the coil's ring between mandrel and outer diameter.
  const ring = (Math.PI / 4) * (coil.outerDia ** 2 - 762 ** 2)
  assert.ok(Math.abs(ring / (coil.thickness * coil.length) - 1) < 0.02)
  w.close()
})

test('the next strip waits at F7 until the previous one is coiled', async () => {
  const w = await open()
  await startLine(w)
  until(w, "FinishingMill.phase === 'threading'")
  w.eval("globalThis.rotUpdate = ROT.update; ROT.update = () => {}; ROT.state = 'cooling'; ROT.current = { id: 99 }")
  run(w, 300)
  assert.equal(w.eval('FinishingMill.phase'), 'threading')
  assert.ok(w.eval('FinishingMill.headPosition < FinishingMill.getF7Exit()'))
  w.eval("ROT.update = rotUpdate; ROT.state = 'ready'; ROT.current = null")
  run(w, 5)
  assert.equal(w.eval('FinishingMill.phase'), 'rolling')
  assert.equal(w.eval('ROT.current.id'), 1)
  w.close()
})

test('coiling temperature follows the whole strip, not only its head', async () => {
  const w = await open()
  await startLine(w)
  w.eval('Math.random = () => 0.5')
  const ct = () => w.eval('ROT.actualCT')
  until(w, "FinishingMill.phase === 'rolling'")
  run(w, 60)
  const steady = ct()
  assert.ok(Math.abs(steady - 550) < 10)

  // Steel leaving F7 hotter from now on is only noticed at the coiler 120 m later.
  w.eval('ROT.autoMode = false; globalThis.fmUpdate = FinishingMill.update')
  w.eval('FinishingMill.update = function (dt) { fmUpdate.call(this, dt); this.lastFDT = 920 }')
  run(w, 5)
  assert.ok(Math.abs(ct() - steady) < 3)
  assert.ok(w.eval('ROT.banks[0].localTemp > ROT.banks[11].localTemp'))
  run(w, 10)
  const hotter = ct()
  assert.ok(hotter > steady + 20, `${steady} -> ${hotter}`)

  // More water cools the strip that is on the table right away.
  w.eval('for (const b of ROT.banks) { b.topFlow = 90; b.bottomFlow = 76 }')
  run(w, 13)
  assert.ok(ct() < hotter - 20)

  // The feedback control brings it back to target, and the coil records the strip's mean.
  w.eval('ROT.autoMode = true; ROT.ctIntegral = 0')
  run(w, 30)
  assert.ok(Math.abs(ct() - 550) < 10, `controlled CT ${ct()}`)
  until(w, 'Coiler.completedCoils.length === 1')
  const mean = w.eval('ROT.ctSum / ROT.ctCount')
  assert.equal(w.eval('Coiler.completedCoils[0].ct'), mean)
  assert.ok(w.eval('ROT.ctCount * ROT.pieceLength / ROT.stripLength') > 0.99)
  w.close()
})

test('each coil records its thickness and temperatures from head to tail', async () => {
  const first = await open()
  await startLine(first)
  until(first, 'Coiler.lengthWound > 100')

  // The recording continues when another copy takes over halfway.
  const w = await open()
  w.HANDOVER = first.eval('JSON.stringify(HSMTwin.save())')
  w.eval('HSMTwin.restore(JSON.parse(HANDOVER))')
  w.eval('FMControl.applyStep("thickness", 0.3)')
  until(w, 'HSMTwin.coils.finished.length === 1')
  const [coil] = JSON.parse(w.eval('JSON.stringify(HSMTwin.coils.finished)'))
  if (process.env.UPDATE_SAMPLE) {
    await writeFile(new URL('./coil.sample.json', import.meta.url), JSON.stringify(coil) + '\n')
  }

  const { thickness_mm, fdt_c, ct_c } = coil.profile
  assert.equal(thickness_mm.length, Math.floor(coil.length_m / coil.spacing_m) + 1)
  assert.equal(fdt_c.length, thickness_mm.length)
  assert.ok(ct_c.length >= thickness_mm.length - 1)
  for (const [values, target, range] of [[thickness_mm, coil.targets.thickness_mm, 0.4],
    [fdt_c, coil.targets.fdt_c, 60], [ct_c, coil.targets.ct_c, 60]]) {
    assert.ok(values.every((v) => v === null || Math.abs(v - target) < range), `${values}`)
  }
  // F7 readings end where the tail leaves F7; nothing is made up after that.
  for (const values of [thickness_mm, fdt_c]) {
    const end = values.indexOf(null)
    assert.ok(end > values.length * 0.9)
    assert.ok(values.slice(end).every((v) => v === null))
    assert.notEqual(values[end - 1], values[end - 8])
  }
  assert.ok(!ct_c.includes(null))
  // The recorded coiling temperatures are the ones the model averages for the coil.
  const mean = ct_c.reduce((a, b) => a + b, 0) / ct_c.length
  assert.ok(Math.abs(mean - w.eval('Coiler.completedCoils[0].ct')) < 0.01)
  assert.equal(coil.coil, 1)

  // The next strip starts a record of its own.
  until(w, 'HSMTwin.coils.finished.length === 2')
  const second = JSON.parse(w.eval('JSON.stringify(HSMTwin.coils.finished[1])'))
  assert.equal(second.coil, 2)
  assert.ok(second.profile.ct_c.every((v) => v !== null))
  first.close()
  w.close()
})
