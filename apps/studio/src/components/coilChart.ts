/** Geometry of the coil quality charts, kept apart from React so it can be tested. */

/** Distance from target; null where nothing was measured. */
export const deviations = (values: (number | null)[], target: number) =>
  values.map((v) => (v === null ? null : v - target))

/** Largest value the axis must show on both sides of the target. */
export function axisLimit(tolerance: number, ...series: (number | null)[][]): number {
  let max = tolerance * 1.3
  for (const values of series) for (const v of values) if (v !== null) max = Math.max(max, Math.abs(v) * 1.05)
  return max
}

/** SVG path with a gap wherever a reading is missing. */
export function linePath(
  values: (number | null)[],
  x: (index: number) => number,
  y: (value: number) => number
): string {
  let path = ''
  let drawing = false
  values.forEach((v, i) => {
    if (v !== null) path += `${drawing ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`
    drawing = v !== null
  })
  return path
}

/** Runs of readings beyond the tolerance, as [first index, last index]. */
export function runsOutside(values: (number | null)[], tolerance: number): [number, number][] {
  const runs: [number, number][] = []
  values.forEach((v, i) => {
    if (v === null || Math.abs(v) <= tolerance) return
    const last = runs.at(-1)
    if (last && last[1] === i - 1) last[1] = i
    else runs.push([i, i])
  })
  return runs
}

/** Round distances for the axis, about `count` of them. */
export function distanceTicks(length: number, count = 5): number[] {
  if (!(length > 0)) return [0]
  const rough = length / count
  const power = 10 ** Math.floor(Math.log10(rough))
  const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= rough)!
  return Array.from({ length: Math.floor(length / step) + 1 }, (_, i) => i * step)
}
