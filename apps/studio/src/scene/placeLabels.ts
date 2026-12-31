/** A label on screen: its centre and its size, with and without the part in brackets. */
export interface LabelBox {
  x: number
  y: number
  width: number
  shortWidth: number
  height: number
}

export interface Placement {
  /** How far to move the label up (negative) or down. */
  dy: number
  short: boolean
  hidden: boolean
}

interface Rect {
  x: number
  y: number
  width: number
  height: number
}

const GAP = 2
/** A label further than this many of its own heights from its machine would mislead. */
const MAX_SHIFT = 3.5

const overlaps = (a: Rect, b: Rect) =>
  Math.abs(a.x - b.x) < (a.width + b.width) / 2 + GAP &&
  Math.abs(a.y - b.y) < (a.height + b.height) / 2 + GAP - 0.01

/**
 * Places labels in order of importance so that none covers another. A label that has no
 * room first drops its brackets, then moves up or down as little as possible, and is
 * hidden only when there is no free place near its machine.
 */
export function placeLabels(labels: LabelBox[], obstacles: Rect[] = []): Placement[] {
  const taken = [...obstacles]
  const free = (r: Rect) => !taken.some((t) => overlaps(r, t))
  return labels.map(({ x, y, width, shortWidth, height }) => {
    const full = { x, y, width, height }
    if (free(full)) {
      taken.push(full)
      return { dy: 0, short: false, hidden: false }
    }
    const shifts = taken
      .flatMap((t) => {
        const reach = (t.height + height) / 2 + GAP
        return [t.y - reach - y, t.y + reach - y]
      })
      .filter((dy) => Math.abs(dy) <= MAX_SHIFT * height)
      .sort((a, b) => Math.abs(a) - Math.abs(b))
    for (const dy of [0, ...shifts]) {
      const moved = { x, y: y + dy, width: shortWidth, height }
      if (!free(moved)) continue
      taken.push(moved)
      return { dy, short: true, hidden: false }
    }
    return { dy: 0, short: true, hidden: true }
  })
}
