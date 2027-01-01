/** Colours of an SST module by its link voltage, for the 3D view and the map in the test panel. */
export const MODULES_PER_PHASE = 24
/** Normal link voltage, and how far from it the colours reach. */
export const LINK_V = 1490
export const LINK_RANGE_V = 120
export const MODULE_COLORS = { low: '#8b5cf6', normal: '#64748b', high: '#f97316', empty: '#1e293b', bypassed: '#fbbf24' }

const rgb = (hex: string) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16))
const mix = (from: string, to: string, share: number) => {
  const b = rgb(to)
  return `#${rgb(from).map((v, i) => Math.round(v + (b[i] - v) * share).toString(16).padStart(2, '0')).join('')}`
}
/** In steps, so that small ripple does not repaint the modules with every frame. */
const STEPS = 12

export function moduleColor(volts: number, bypassed: boolean): string {
  if (bypassed) return MODULE_COLORS.bypassed
  if (volts < 300) return MODULE_COLORS.empty
  const share = Math.min(1, Math.max(-1, (volts - LINK_V) / LINK_RANGE_V))
  const step = Math.round(Math.abs(share) * STEPS) / STEPS
  return mix(MODULE_COLORS.normal, share < 0 ? MODULE_COLORS.low : MODULE_COLORS.high, step)
}
