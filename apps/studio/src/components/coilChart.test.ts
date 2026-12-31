import assert from 'node:assert/strict'
import test from 'node:test'
import { axisLimit, deviations, distanceTicks, linePath, runsOutside } from './coilChart.ts'

test('sections outside the tolerance are found, and gaps are not counted', () => {
  const d = deviations([550, 575, 572, null, 580, 560, 520], 550)
  assert.deepEqual(d, [0, 25, 22, null, 30, 10, -30])
  assert.deepEqual(runsOutside(d, 20), [[1, 2], [4, 4], [6, 6]])
  assert.deepEqual(runsOutside([20, -20], 20), [])
})

test('lines break where a reading is missing', () => {
  assert.equal(linePath([1, 2, null, 3], (i) => i, (v) => v), 'M0.0,1.0L1.0,2.0M3.0,3.0')
})

test('the axis always shows the tolerance and every reading', () => {
  assert.equal(axisLimit(20, [1, null, -2]), 26)
  assert.ok(axisLimit(20, [1], [-90]) >= 90)
  assert.deepEqual(distanceTicks(1240), [0, 500, 1000])
  assert.deepEqual(distanceTicks(900), [0, 200, 400, 600, 800])
  assert.deepEqual(distanceTicks(0), [0])
})
