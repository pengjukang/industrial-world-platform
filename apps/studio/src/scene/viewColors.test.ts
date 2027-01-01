import assert from 'node:assert/strict'
import test from 'node:test'
import * as THREE from 'three'
import { viewColor, viewGradient } from './viewColors.ts'

const allDiffer = (colors: string[]) => assert.equal(new Set(colors).size, colors.length, colors.join(' '))

test('the tensions between the finishing stands have different colours', () => {
  allDiffer([10, 12, 14, 16, 18, 20].map((mpa) => viewColor('tension', mpa, 'hot')))
})

test('furnace, finishing exit and coiling temperature have different colours', () => {
  allDiffer([1222, 1100, 880, 700, 550].map((c) => viewColor('thermal', c, 'hot')))
})

test('values outside the range get the colour at its end', () => {
  assert.equal(viewColor('tension', 0, 'hot'), viewColor('tension', 5, 'hot'))
  assert.equal(viewColor('thermal', 1400, 'hot'), viewColor('thermal', 1250, 'hot'))
})

test('the cold mill keeps its own range', () => {
  allDiffer([60, 100, 140, 180].map((mpa) => viewColor('tension', mpa, 'cold')))
})

test('three.js reads the colours, and the legend uses the same ones', () => {
  const red = new THREE.Color(viewColor('tension', 25, 'hot'))
  assert.ok(red.r > 0.8 && red.b < 0.1)
  const blue = new THREE.Color(viewColor('tension', 5, 'hot'))
  assert.ok(blue.b > 0.8 && blue.r < 0.1)
  assert.ok(viewGradient('tension', 'hot').includes(viewColor('tension', 15, 'hot')))
})
