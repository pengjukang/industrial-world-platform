import assert from 'node:assert/strict'
import test from 'node:test'
import { portraitFov } from './portraitFov.ts'

const width = (fov: number, aspect: number) => Math.tan((fov * Math.PI) / 360) * aspect

test('an upright view keeps its width, and a wide one is left alone', () => {
  assert.equal(portraitFov(42, 1.8), 42)
  assert.equal(portraitFov(42, 1), 42)
  assert.ok(Math.abs(width(portraitFov(42, 0.6), 0.6) - width(42, 1)) < 1e-9)
})

test('very narrow or unknown shapes give a usable angle', () => {
  assert.equal(portraitFov(42, 0.1), 75)
  assert.equal(portraitFov(42, NaN), 42)
  assert.equal(portraitFov(42, 0), 42)
})
