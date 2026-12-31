import { createPortal } from 'react-dom'
import type { Coil } from '../live/coilHistory'
import { deviations, runsOutside } from './coilChart'
import { DistanceAxis, MEASURES, ProfileChart, Quality } from './CoilQuality'

/** Fits the printed width of A4 and of US Letter. */
const WIDTH = 680
const MAX_SECTIONS = 8

/** The parts of the coil beyond the tolerance, as "head to tail" distances. */
function outside(coil: Coil, measure: (typeof MEASURES)[number]): string {
  const { id } = measure
  const runs = runsOutside(deviations(coil.profile[id], coil.targets[id]), coil.limits[id].marginal)
  if (runs.length === 0) return 'none'
  const metres = (i: number) => (i * coil.spacing_m).toFixed(0)
  const named = runs.slice(0, MAX_SECTIONS).map(([a, b]) => (a === b ? metres(a) : `${metres(a)}–${metres(b)}`))
  const more = runs.length - named.length
  return `at ${named.join(', ')} m${more > 0 ? ` and ${more} more` : ''}`
}

/** One coil on paper. Only shown while printing. */
export function CoilReport({ coil }: { coil: Coil }) {
  const facts = [
    ['Finished', new Date(coil.finished_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })],
    ['Steel', coil.grade],
    ['Thickness', `${coil.targets.thickness_mm.toFixed(2)} mm (target)`],
    ['Width', `${coil.width_mm.toFixed(0)} mm`],
    ['Length', `${coil.length_m.toFixed(0)} m`],
    ['Weight', `${coil.weight_t.toFixed(1)} t`],
  ]
  return createPortal(
    <article className="coil-report">
      <header>
        <h1>Coil #{coil.coil} quality report</h1>
        <Quality quality={coil.quality} />
      </header>
      <p className="simulated">Hot strip mill simulation. These are model results, not plant measurements.</p>
      <dl>
        {facts.map(([name, value]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <table>
        <thead>
          <tr>
            <th>Measured</th>
            <th>Target</th>
            <th>Mean</th>
            <th>Lowest</th>
            <th>Highest</th>
            <th>In tolerance</th>
            <th>Outside tolerance</th>
          </tr>
        </thead>
        <tbody>
          {MEASURES.map((m) => {
            const r = coil.results[m.id]
            return (
              <tr key={m.id}>
                <td>
                  {m.name} ({m.unit})
                </td>
                <td>
                  {coil.targets[m.id].toFixed(m.digits)} ± {coil.limits[m.id].marginal}
                </td>
                <td>{r.mean.toFixed(m.digits)}</td>
                <td>{r.min.toFixed(m.digits)}</td>
                <td>{r.max.toFixed(m.digits)}</td>
                <td>{r.within_pct.toFixed(1)} %</td>
                <td>{outside(coil, m)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {MEASURES.map((m) => (
        <ProfileChart key={m.id} measure={m} coil={coil} other={null} width={WIDTH} length={coil.length_m} at={null} />
      ))}
      <DistanceAxis width={WIDTH} length={coil.length_m} />
      <footer>
        Grey bands show the tolerance; red marks under a line show where the coil is outside it. There is a reading
        every {coil.spacing_m} m. The grade uses the averages: Marginal when one is outside its tolerance, Reject
        when it is off by more than {coil.limits.thickness_mm.reject} mm, {coil.limits.fdt_c.reject} °C at F7 or{' '}
        {coil.limits.ct_c.reject} °C at the coiler. The F7 lines end before the tail because in the model the tail
        leaves F7 about 5 % before the full strip length has come out.
      </footer>
    </article>,
    document.body
  )
}
