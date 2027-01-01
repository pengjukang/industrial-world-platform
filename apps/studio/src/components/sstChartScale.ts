import type { Part, SstColumns, SstPanel } from '../live/sstTests'

/** Lowest and highest value of a chart's axis. */
export function axisOf(panel: Pick<SstPanel, 'range' | 'zero'>, series: (number | null)[][]): { lo: number; hi: number } {
  let lo = panel.range?.[0] ?? Infinity
  let hi = panel.range?.[1] ?? -Infinity
  for (const values of series)
    for (const v of values) {
      if (v === null) continue
      if (v < lo) lo = v
      if (v > hi) hi = v
    }
  if (panel.zero && lo > 0) lo = 0
  if (!(hi > lo)) return Number.isFinite(lo) ? { lo: lo - 0.5, hi: lo + 0.5 } : { lo: 0, hi: 1 }
  const margin = panel.range ? 0 : 0.06 * (hi - lo)
  return { lo: panel.zero && lo === 0 ? 0 : lo - margin, hi: hi + margin }
}

/** Round values between two limits, about `count` of them. */
export function niceTicks(lo: number, hi: number, count: number): number[] {
  const rough = (hi - lo) / count
  const power = 10 ** Math.floor(Math.log10(rough))
  const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= rough * 0.999)!
  const ticks: number[] = []
  for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + step * 1e-9; v += step) ticks.push(Number(v.toFixed(9)) + 0)
  return ticks
}

/** Where a rising list of times comes closest to `at`. */
export function nearest(times: number[], at: number): number {
  let lo = 0
  let hi = times.length - 1
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1
    if (times[mid] < at) lo = mid
    else hi = mid
  }
  return Math.abs(times[lo] - at) <= Math.abs(times[hi] - at) ? lo : hi
}

/** Adds what was computed since to the columns. */
export function joinColumns(have: SstColumns | null, part: Part): SstColumns {
  if (!have || part.from === 0) return part
  const cols = Object.fromEntries(Object.entries(part.cols).map(([k, v]) => [k, [...(have.cols[k] ?? []), ...v]]))
  return { ...part, cols }
}
