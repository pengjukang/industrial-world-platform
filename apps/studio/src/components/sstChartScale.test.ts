import assert from 'node:assert/strict'
import { test } from 'node:test'
import { axisOf, joinColumns, niceTicks } from './sstChartScale.ts'

test('the axis shows all values and at least the range asked for', () => {
  assert.deepEqual(axisOf({ range: [640, 990] }, [[700, 1000]]), { lo: 640, hi: 1000 })
  assert.equal(axisOf({ zero: true }, [[2, 4, null]]).lo, 0)
  assert.ok(axisOf({ zero: true }, [[-2, 4]]).lo < -2)
  assert.deepEqual(axisOf({}, [[5, 5]]), { lo: 4.5, hi: 5.5 })
  assert.deepEqual(axisOf({}, [[null]]), { lo: 0, hi: 1 })
})

test('ticks are round and within the axis', () => {
  assert.deepEqual(niceTicks(640, 990, 4), [700, 800, 900])
  assert.deepEqual(niceTicks(-0.1, 0.1, 4), [-0.1, -0.05, 0, 0.05, 0.1])
})

test('a case that is being computed grows, and a new run starts again', () => {
  const part = (from: number, t: number[]) => ({ case: 'A', status: 'computing' as const, from, end: from + t.length, cols: { t } })
  const first = joinColumns(null, part(0, [1, 2]))
  assert.deepEqual(joinColumns(first, part(2, [3])).cols.t, [1, 2, 3])
  assert.deepEqual(joinColumns(first, part(0, [9])).cols.t, [9])
})
