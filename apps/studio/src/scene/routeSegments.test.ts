import assert from 'node:assert/strict'
import test from 'node:test'
import { routeSegments } from './routeSegments.ts'

test('a route is cut at its corners and measured from its start', () => {
  const pieces = routeSegments([[0, 0, 0], [0, 3, 0], [4, 3, 0], [4, 3, -5]])
  assert.deepEqual(pieces.map((p) => [p.at, p.length]), [[0, 3], [3, 4], [7, 5]])
})

test('a corner on the same spot makes no piece', () => {
  assert.equal(routeSegments([[1, 1, 1], [1, 1, 1], [2, 1, 1]]).length, 1)
})
