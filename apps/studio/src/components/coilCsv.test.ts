import assert from 'node:assert/strict'
import test from 'node:test'
import type { Coil } from '../live/coilHistory'
import { coilFileName, coilsCsv, readingsCsv } from './coilCsv.ts'

const result = { mean: 2.001, min: 1.99, max: 2.03, within_pct: 98.5 }
const coil: Coil = {
  key: 'k',
  source: 'simulation',
  coil: 7,
  finished_at: '2026-12-31T20:34:07.850Z',
  grade: '50W800',
  width_mm: 1250,
  length_m: 6,
  weight_t: 24.9,
  spacing_m: 2,
  targets: { thickness_mm: 2, fdt_c: 880, ct_c: 550 },
  limits: {
    thickness_mm: { marginal: 0.02, reject: 0.05 },
    fdt_c: { marginal: 15, reject: 25 },
    ct_c: { marginal: 20, reject: 35 },
  },
  results: { thickness_mm: result, fdt_c: result, ct_c: result },
  quality: 'good',
  profile: { thickness_mm: [2.01, 1.99, null], fdt_c: [880, 881, null], ct_c: [550, 0, 552] },
}

test('the coil list has one line per coil, with a value under every heading', () => {
  const lines = coilsCsv([coil, { ...coil, coil: 6 }]).split('\r\n')
  assert.equal(lines.length, 4) // the heading, two coils and the final line end
  const names = lines[0].split(',')
  const values = lines[1].split(',')
  assert.equal(values.length, names.length)
  const at = (name: string) => values[names.indexOf(name)]
  assert.equal(at('coil'), '7')
  assert.equal(at('thickness_mm_target'), '2')
  assert.equal(at('thickness_mm_tolerance'), '0.02')
  assert.equal(at('ct_c_within_tolerance_pct'), '98.5')
})

test('missing readings stay empty, and zero stays zero', () => {
  assert.equal(
    readingsCsv(coil),
    'distance_m,thickness_mm,fdt_c,ct_c\r\n0,2.01,880,550\r\n2,1.99,881,0\r\n4,,,552\r\n'
  )
})

test('text cannot break the columns or run as a formula', () => {
  assert.match(coilsCsv([{ ...coil, grade: 'Hi-B, "M4"' }]), /,"Hi-B, ""M4""",1250/)
  assert.match(coilsCsv([{ ...coil, grade: '=1+1' }]), /,'=1\+1,1250/)
})

test('file names have the number and the time, and nothing a file system refuses', () => {
  assert.equal(coilFileName(coil), 'coil-7-2026-12-31-203407')
})

test('what a plant does not report stays empty, and its coil numbers may be any text', () => {
  const plant: Coil = {
    ...coil,
    source: 'plant',
    coil: '=A/1',
    weight_t: null,
    quality: null,
    targets: { ...coil.targets, ct_c: null },
    results: { ...coil.results, ct_c: null },
  }
  const [names, values] = coilsCsv([plant]).split('\r\n').map((line) => line.split(','))
  const at = (name: string) => values[names.indexOf(name)]
  assert.equal(values.length, names.length)
  assert.deepEqual([at('source'), at('coil'), at('weight_t'), at('quality')], ['plant', "'=A/1", '', ''])
  assert.deepEqual([at('ct_c_target'), at('ct_c_mean'), at('ct_c_within_tolerance_pct')], ['', '', ''])
  assert.match(coilFileName(plant), /^plant-coil-_A_1-2026/)
  assert.match(coilFileName({ ...plant, coil: null, source: 'simulated_plc' }), /^simulated-plc-coil-unknown-/)
})
