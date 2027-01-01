import assert from 'node:assert/strict'
import { test } from 'node:test'
import { drawingKind, plotNames, svgAddress, svgSize, unifyMath } from './richText.ts'

test('every way of writing a formula ends as $ or $$', () => {
  assert.equal(unifyMath('so \\(V_{dc}\\) is'), 'so $V_{dc}$ is')
  assert.equal(unifyMath('\\[ P = V I \\]'), '\n$$\nP = V I\n$$\n')
  assert.equal(unifyMath('$$P = V I$$'), '$$\nP = V I\n$$')
  assert.equal(unifyMath('$a$ and $b$'), '$a$ and $b$')
})

test('code is left alone, also while it is still being written', () => {
  for (const code of ['`\\(x\\)`', '```c\na\\[1\\]\n```', '```c\na\\(1\\)']) assert.equal(unifyMath(code), code)
})

test('drawings are told from code', () => {
  assert.equal(drawingKind('mermaid', 'flowchart LR'), 'mermaid')
  assert.equal(drawingKind('xml', '<svg viewBox="0 0 9 9"><path/></svg>'), 'svg')
  assert.equal(drawingKind('svg', '<svg><path/>'), null) // not finished
  assert.equal(drawingKind('html', '<script>alert(1)</script>'), null)
  assert.equal(drawingKind('c', 'int a;'), null)
})

test('only plots of a study are fetched', () => {
  assert.deepEqual(plotNames('stability/20270101-140000/nyquist\n stability/20270101-140000/bus_impedance \n'), [
    'stability/20270101-140000/nyquist',
    'stability/20270101-140000/bus_impedance',
  ])
  assert.deepEqual(plotNames('data/20270101-140000-3'), ['data/20270101-140000-3'])
  assert.deepEqual(plotNames('https://example.org/x.svg\nstability/../../api/mill'), [])
})

test('a drawing becomes a picture with its own size', () => {
  const svg = '<svg viewBox="0 0 300 150"><text>50 %</text></svg>'
  assert.match(decodeURIComponent(svgAddress(svg)), /^data:image\/svg\+xml;charset=utf-8,<svg xmlns="http:\/\/www.w3.org\/2000\/svg" viewBox/)
  assert.deepEqual(svgSize(svg), { width: 300, height: 150 })
  assert.deepEqual(svgSize('<svg width="40px" height="20">'), { width: 40, height: 20 })
  assert.equal(svgSize('<svg width="100%">'), null)
})
