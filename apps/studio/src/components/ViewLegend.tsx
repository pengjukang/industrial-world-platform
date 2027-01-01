import { usePlantKind } from '../live/telemetryStore'
import { viewGradient, viewScale, type ColoredView } from '../scene/viewColors'

/** What the colours of the Thermal and Tension views mean. */
export function ViewLegend({ view }: { view: ColoredView }) {
  const plant = usePlantKind()
  const { min, max, unit } = viewScale(view, plant)
  const what = view === 'thermal' ? 'Temperature' : 'Strip tension'
  return (
    <span className="view-legend" title={`${what} at each machine. Machines without a reading have no coloured box.`}>
      ≤ {min}
      <i style={{ background: viewGradient(view, plant) }} />≥ {max} {unit}
    </span>
  )
}
