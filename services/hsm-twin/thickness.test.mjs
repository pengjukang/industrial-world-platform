import assert from 'node:assert/strict'
import test from 'node:test'
import { open, run, startLine, until } from './line.test-helpers.mjs'

/** F7 thickness errors (µm, without gauge noise) over a number of simulated seconds. */
const errors = (w, seconds) => JSON.parse(w.eval(`{ const e = []
  for (let i = 0; i < ${seconds * 10}; i++) {
    HSMTwin.advance(0.1)
    e.push((FM_Config.stands[6].exitH - FinishingMill.schedule.thicknesses[7]) * 1000)
  } JSON.stringify(e) }`))
const mean = (list) => list.reduce((a, b) => a + b, 0) / list.length
const worst = (list) => Math.max(...list.map(Math.abs))
const AGC = ['ctrlAGCFeedforward', 'ctrlAGCMonitor', 'ctrlMassFlowAGC']

/** A line rolling its first strip. Repeatable; with `even`, all steel is equally hard. */
async function rollFirstStrip({ off = [], even = true }) {
  const w = await open()
  w.eval('{ let s = 77; Math.random = () => (s = (s * 16807) % 2147483647) / 2147483647 }')
  if (even) w.eval('FM_GaugeModel.setupForceError = FM_GaugeModel.skidMarks.amplitude = FM_GaugeModel.drift.amplitude = 0')
  await startLine(w)
  for (const id of off) w.eval(`document.getElementById('${id}').checked = false`)
  until(w, "FinishingMill.phase === 'rolling'")
  return w
}

test('thickness follows from gap, force and stand stiffness', async () => {
  const w = await rollFirstStrip({ even: false })
  run(w, 5)
  const stands = JSON.parse(w.eval('JSON.stringify(FM_Config.stands)'))
  for (const s of stands) {
    assert.ok(s.rollGap < s.exitH)
    assert.ok(Math.abs(s.rollGap + (s.force * 1000) / s.millModulus - s.exitH) < 1e-4, s.name)
  }
  w.close()
})

test('AGC holds the thickness of strip with natural hardness variation', async () => {
  const [on, off] = await Promise.all([[], AGC].map((list) => rollFirstStrip({ off: list, even: false })))
  assert.ok(worst(errors(on, 40)) < 12)
  assert.ok(worst(errors(off, 40)) > 25)
  on.close()
  off.close()
})

test('harder steel comes out thicker until AGC corrects it', async () => {
  const [on, off] = await Promise.all([[], AGC].map((list) => rollFirstStrip({ off: list })))
  for (const w of [on, off]) {
    assert.ok(worst(errors(w, 5)) < 15)
    w.eval("Object.assign(FMControl.disturbances.hardness, { amplitude: 10, waveType: 'square', frequency: 1e-6 })")
  }
  const [corrected, thick] = [errors(on, 25), errors(off, 25)]
  assert.ok(worst(corrected.slice(0, 50)) > 5, 'AGC needs a moment')
  assert.ok(Math.abs(mean(corrected.slice(-50))) < 3)
  assert.ok(mean(thick.slice(-50)) > 70)
  on.close()
  off.close()
})

test('the F7 gauge alone removes a lasting error, and feedforward still acts with it', async () => {
  const hard = "Object.assign(FMControl.disturbances.hardness, { amplitude: 5, waveType: 'square', frequency: 1e-6 })"
  const w = await rollFirstStrip({ off: ['ctrlAGCFeedforward', 'ctrlMassFlowAGC'] })
  w.eval('AdvancedControls.enhancedAGC.enabled = false')
  w.eval(hard)
  const f2Gap = () => w.eval('FM_GaugeModel.gapShift[1]')
  const before = f2Gap()
  assert.ok(worst(errors(w, 8)) > 15)
  assert.ok(Math.abs(mean(errors(w, 30).slice(-50))) < 6)
  assert.equal(f2Gap(), before)
  w.eval("document.getElementById('ctrlAGCFeedforward').checked = true; FMControl.disturbances.hardness.amplitude = 15")
  errors(w, 10)
  assert.ok(f2Gap() < before - 0.01)
  w.close()
})

test('a thicker entry bar shows at F1 and reaches F2 only after the strip has travelled there', async () => {
  const w = await rollFirstStrip({ off: AGC })
  w.eval('Math.random = () => 0.5')
  errors(w, 8) // until the strip's head no longer matters
  const entry = () => JSON.parse(w.eval('JSON.stringify(FM_Config.stands.map((s) => s.entryH))'))
  const [f1, f2] = [w.eval('FM_Config.stands[0].exitH'), entry()[1]]
  w.eval("Object.assign(FMControl.disturbances.thickness, { amplitude: 3, waveType: 'square', frequency: 1e-6 })")
  errors(w, 1)
  assert.ok(w.eval('FM_Config.stands[0].exitH') > f1 + 0.2)
  assert.ok(Math.abs(entry()[1] - f2) < 0.02)
  assert.ok(worst(errors(w, 15)) < 15)
  assert.ok(entry()[1] > f2 + 0.2)
  w.close()
})
