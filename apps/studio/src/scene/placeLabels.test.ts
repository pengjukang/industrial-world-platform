import assert from 'node:assert/strict'
import test from 'node:test'
import { placeLabels, type LabelBox } from './placeLabels.ts'

const label = (x: number, y: number, width = 100, shortWidth = 60, height = 20): LabelBox =>
  ({ x, y, width, shortWidth, height })

function visibleBoxes(labels: LabelBox[]) {
  return placeLabels(labels).flatMap(({ dy, short, hidden }, i) =>
    hidden ? [] : [{ ...labels[i], y: labels[i].y + dy, width: short ? labels[i].shortWidth : labels[i].width }]
  )
}

test('labels with room stay as they are', () => {
  assert.deepEqual(placeLabels([label(0, 0), label(200, 0), label(0, 50)]), [
    { dy: 0, short: false, hidden: false },
    { dy: 0, short: false, hidden: false },
    { dy: 0, short: false, hidden: false },
  ])
})

test('a crowded label drops its brackets, then moves as little as possible', () => {
  const [, shortened] = placeLabels([label(0, 0), label(90, 0)])
  assert.deepEqual(shortened, { dy: 0, short: true, hidden: false })
  const [, moved] = placeLabels([label(0, 0), label(20, -8)])
  assert.deepEqual(moved, { dy: -14, short: true, hidden: false })
})

test('a row of stands seen at an angle keeps every label, and none overlap', () => {
  const row = Array.from({ length: 7 }, (_, i) => {
    const s = 0.82 ** i
    return label(500 + 700 * (1 - s), 160 - 90 * (1 - s), 330 * s, 230 * s, 32 * s)
  })
  const boxes = visibleBoxes(row)
  assert.equal(boxes.length, 7)
  boxes.forEach((a, i) => boxes.slice(i + 1).forEach((b) => {
    assert.ok(
      Math.abs(a.x - b.x) >= (a.width + b.width) / 2 || Math.abs(a.y - b.y) >= (a.height + b.height) / 2,
      `${JSON.stringify(a)} covers ${JSON.stringify(b)}`
    )
  }))
})

test('a label with no place near its machine is hidden', () => {
  const pile = placeLabels(Array.from({ length: 12 }, () => label(0, 0)))
  assert.equal(pile[0].hidden, false)
  assert.equal(pile[11].hidden, true)
})
