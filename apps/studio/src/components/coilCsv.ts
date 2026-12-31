/** Coil data as CSV text, kept apart from React so it can be tested. */
import type { Coil, CoilSummary, Measure } from '../live/coilHistory'

const MEASURES: Measure[] = ['thickness_mm', 'fdt_c', 'ct_c']

function cell(value: string | number | null | undefined): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'number') return String(value)
  // A spreadsheet would run text that starts like a formula.
  const text = /^[=+\-@\t\r]/.test(value) ? `'${value}` : value
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text
}

const toCsv = (rows: (string | number | null | undefined)[][]) =>
  rows.map((row) => row.map(cell).join(',') + '\r\n').join('')

/** One line per coil: what it is, its targets, and how well it met them. */
export function coilsCsv(coils: CoilSummary[]): string {
  const columns = MEASURES.flatMap((m) =>
    ['target', 'mean', 'min', 'max', 'tolerance', 'within_tolerance_pct'].map((name) => `${m}_${name}`)
  )
  return toCsv([
    ['source', 'coil', 'finished_at_utc', 'steel', 'width_mm', 'length_m', 'weight_t', 'quality', ...columns],
    ...coils.map((c) => [
      c.source,
      c.coil,
      c.finished_at,
      c.grade,
      c.width_mm,
      c.length_m,
      c.weight_t,
      c.quality,
      ...MEASURES.flatMap((m) => {
        const r = c.results[m]
        return [c.targets[m], r?.mean, r?.min, r?.max, c.limits[m].marginal, r?.within_pct]
      }),
    ]),
  ])
}

/** One line per reading, head to tail. Empty where nothing was measured. */
export function readingsCsv(coil: Coil): string {
  const count = Math.max(...MEASURES.map((m) => coil.profile[m].length))
  return toCsv([
    ['distance_m', ...MEASURES],
    ...Array.from({ length: count }, (_, i) => [
      Number((i * coil.spacing_m).toFixed(3)),
      ...MEASURES.map((m) => coil.profile[m][i]),
    ]),
  ])
}

/** Coil numbers start again with each campaign, so the name carries the finishing time too. */
export const coilFileName = (coil: CoilSummary) =>
  `${coil.source === 'simulation' ? '' : `${coil.source.replace('_', '-')}-`}coil-${String(coil.coil ?? 'unknown').replace(/[^\w.-]+/g, '_')}-${coil.finished_at.slice(0, 19).replace('T', '-').replaceAll(':', '')}`
