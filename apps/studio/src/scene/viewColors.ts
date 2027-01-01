import type { PlantKind } from '../live/telemetryStore'

export type StudioViewMode = 'metallic' | 'thermal' | 'tension'
export const VIEW_NAMES: Record<StudioViewMode, string> = {
  metallic: 'Metallic',
  thermal: 'Thermal',
  tension: 'Tension',
}
export type ColoredView = Exclude<StudioViewMode, 'metallic'>

interface Scale {
  min: number
  max: number
  unit: string
  /** Hue of the lowest value, in degrees; the highest is red. */
  hue: number
}

/** Hot strip is far hotter and pulled far less than cold strip, so each plant has its own range. */
const SCALES: Record<PlantKind, Record<ColoredView, Scale>> = {
  hot: {
    thermal: { min: 500, max: 1250, unit: '°C', hue: 230 },
    tension: { min: 5, max: 25, unit: 'MPa', hue: 202 },
  },
  cold: {
    thermal: { min: 40, max: 190, unit: '°C', hue: 230 },
    tension: { min: 45, max: 190, unit: 'MPa', hue: 202 },
  },
  // Coolant to semiconductors. There is no strip, so the tension view is not offered.
  datacenter: {
    thermal: { min: 20, max: 130, unit: '°C', hue: 230 },
    tension: { min: 45, max: 190, unit: 'MPa', hue: 202 },
  },
}

/** Few enough that small wobbles rarely change the colour and cause a redraw. */
const STEPS = 40

export const viewScale = (view: ColoredView, plant: PlantKind): Scale =>
  SCALES[plant][view]

export function viewColor(view: ColoredView, value: number, plant: PlantKind): string {
  const { min, max, hue } = viewScale(view, plant)
  const share = Math.min(1, Math.max(0, (value - min) / (max - min)))
  return `hsl(${(hue * (1 - Math.round(share * STEPS) / STEPS)).toFixed(1)}, 90%, 52%)`
}

/** The colours from the lowest to the highest value, as a CSS background. */
export function viewGradient(view: ColoredView, plant: PlantKind): string {
  const { min, max } = viewScale(view, plant)
  const stops = Array.from({ length: 9 }, (_, i) => viewColor(view, min + ((max - min) * i) / 8, plant))
  return `linear-gradient(to right, ${stops.join(', ')})`
}
