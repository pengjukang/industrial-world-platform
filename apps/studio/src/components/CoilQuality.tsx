import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'
import { flushSync } from 'react-dom'
import { AlertTriangle, CheckCircle2, Download, Printer, X, XCircle } from 'lucide-react'
import { useCoil, useCoils, type Coil, type CoilSummary, type Measure } from '../live/coilHistory'
import { axisLimit, deviations, distanceTicks, linePath, runsOutside } from './coilChart'
import { coilFileName, coilsCsv, readingsCsv } from './coilCsv'
import { CoilReport } from './CoilReport'

export const MEASURES: { id: Measure; name: string; unit: string; digits: number; scale: number; offUnit: string }[] = [
  { id: 'thickness_mm', name: 'Thickness after F7', unit: 'mm', digits: 3, scale: 1000, offUnit: 'µm' },
  { id: 'fdt_c', name: 'F7 exit temperature', unit: '°C', digits: 0, scale: 1, offUnit: '°C' },
  { id: 'ct_c', name: 'Coiling temperature', unit: '°C', digits: 0, scale: 1, offUnit: '°C' },
]
const QUALITY = {
  good: { label: 'Good', Icon: CheckCircle2 },
  marginal: { label: 'Marginal', Icon: AlertTriangle },
  reject: { label: 'Reject', Icon: XCircle },
}
const PLOT = { height: 92, left: 40, right: 8 }

const time = (coil: CoilSummary) =>
  new Date(coil.finished_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
const signed = (value: number) => {
  const whole = Math.round(value)
  return `${whole > 0 ? '+' : whole < 0 ? '−' : ''}${Math.abs(whole)}`
}

function download(name: string, csv: string) {
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }))
  Object.assign(document.createElement('a'), { href: url, download: `${name}.csv` }).click()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

export function Quality({ quality }: { quality: CoilSummary['quality'] }) {
  const { label, Icon } = QUALITY[quality]
  return (
    <span className={`coil-quality ${quality}`}>
      <Icon size={12} aria-hidden /> {label}
    </span>
  )
}

interface ChartProps {
  measure: (typeof MEASURES)[number]
  coil: Coil
  other: Coil | null
  width: number
  length: number
  at: number | null
  /** Left out on paper, where nothing can be pointed at. */
  onPoint?: (metres: number | null) => void
}

export function ProfileChart({ measure, coil, other, width, length, at, onPoint }: ChartProps) {
  const { id, name, unit, digits, scale, offUnit } = measure
  const tolerance = coil.limits[id].marginal
  const own = deviations(coil.profile[id], coil.targets[id])
  const theirs = other ? deviations(other.profile[id], other.targets[id]) : []
  const limit = axisLimit(tolerance, own, theirs)
  const inner = Math.max(10, width - PLOT.left - PLOT.right)
  const x = (metres: number) => PLOT.left + (metres / length) * inner
  const y = (value: number) => PLOT.height / 2 - (value / limit) * (PLOT.height / 2 - 6)

  const reading = (c: Coil) => {
    const value = at === null ? null : c.profile[id][Math.round(at / c.spacing_m)]
    if (value === null || value === undefined) return '–'
    return `${value.toFixed(digits)} ${unit} (${signed((value - c.targets[id]) * scale)} ${offUnit})`
  }
  const point = (e: PointerEvent<SVGSVGElement>) => {
    const metres = ((e.clientX - e.currentTarget.getBoundingClientRect().left - PLOT.left) / inner) * length
    onPoint?.(Math.min(length, Math.max(0, metres)))
  }
  const step = (e: KeyboardEvent) => {
    const by = { ArrowLeft: -10, ArrowRight: 10, PageDown: -100, PageUp: 100 }[e.key]
    if (!by) return
    e.preventDefault()
    onPoint?.(Math.min(length, Math.max(0, (at ?? 0) + by)))
  }

  return (
    <figure className="coil-chart">
      <figcaption>
        <strong>{name}</strong>
        <span>
          off target, {offUnit} (target {coil.targets[id].toFixed(id === 'thickness_mm' ? 2 : 0)} {unit})
        </span>
        {at !== null && (
          <output>
            <i className="line-key own" /> <b>{reading(coil)}</b>
            {other && (
              <>
                {' '}
                <i className="line-key other" /> <b>{reading(other)}</b>
              </>
            )}
          </output>
        )}
      </figcaption>
      <svg
        width={width}
        height={PLOT.height}
        tabIndex={0}
        role="img"
        aria-label={`${name} from head to tail of coil ${coil.coil}: ${coil.results[id].within_pct}% within ±${tolerance * scale} ${offUnit}. Arrow keys move the reading.`}
        onPointerMove={point}
        onPointerLeave={() => onPoint?.(null)}
        onKeyDown={step}
        onBlur={() => onPoint?.(null)}
      >
        <rect
          className="tolerance"
          x={PLOT.left}
          width={inner}
          y={y(tolerance)}
          height={y(-tolerance) - y(tolerance)}
        />
        {[tolerance, 0, -tolerance].map((v) => (
          <g key={v}>
            <line className="grid" x1={PLOT.left} x2={PLOT.left + inner} y1={y(v)} y2={y(v)} />
            <text x={PLOT.left - 5} y={y(v) + 3} textAnchor="end">
              {signed(v * scale)}
            </text>
          </g>
        ))}
        {other && <path className="series other" d={linePath(theirs, (i) => x(i * other.spacing_m), y)} />}
        <path className="series own" d={linePath(own, (i) => x(i * coil.spacing_m), y)} />
        {runsOutside(own, tolerance).map(([a, b]) => (
          <rect
            key={a}
            className="outside"
            x={x((a - 0.5) * coil.spacing_m)}
            width={Math.max(2, x((b + 0.5) * coil.spacing_m) - x((a - 0.5) * coil.spacing_m))}
            y={PLOT.height - 4}
            height={4}
          />
        ))}
        {at !== null && <line className="crosshair" x1={x(at)} x2={x(at)} y1={0} y2={PLOT.height} />}
      </svg>
    </figure>
  )
}

export function DistanceAxis({ width, length }: { width: number; length: number }) {
  const inner = Math.max(10, width - PLOT.left - PLOT.right)
  return (
    <svg className="coil-axis" width={width} height={28} aria-hidden>
      {distanceTicks(length).map((t) => (
        <text key={t} x={PLOT.left + (t / length) * inner} y={10} textAnchor={t === 0 ? 'start' : 'middle'}>
          {t}
        </text>
      ))}
      <text x={PLOT.left} y={24}>
        head
      </text>
      <text x={PLOT.left + inner / 2} y={24} textAnchor="middle">
        distance along the strip (m)
      </text>
      <text x={PLOT.left + inner} y={24} textAnchor="end">
        tail
      </text>
    </svg>
  )
}

function Readings({ coil, other }: { coil: Coil; other: Coil | null }) {
  const [open, setOpen] = useState(false)
  const shown = other ? [coil, other] : [coil]
  const longest = shown.reduce((a, b) => (b.profile.fdt_c.length > a.profile.fdt_c.length ? b : a))
  return (
    <details className="coil-readings" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>All readings as a table</summary>
      {open && (
        <div className="scroller">
          <table>
            <thead>
              <tr>
                <th>Distance (m)</th>
                {shown.flatMap((c) =>
                  MEASURES.map((m) => (
                    <th key={c.key + m.id}>
                      #{c.coil} {m.name} ({m.unit})
                    </th>
                  ))
                )}
              </tr>
            </thead>
            <tbody>
              {longest.profile.fdt_c.map((_, i) => (
                <tr key={i}>
                  <td>{i * longest.spacing_m}</td>
                  {shown.flatMap((c) =>
                    MEASURES.map((m) => (
                      <td key={c.key + m.id}>
                        {c.profile[m.id][Math.round((i * longest.spacing_m) / c.spacing_m)]?.toFixed(
                          m.digits || 1
                        ) ?? '–'}
                      </td>
                    ))
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </details>
  )
}

function CoilCharts({ coil, other }: { coil: Coil; other: Coil | null }) {
  const ref = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  const [at, setAt] = useState<number | null>(null)
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)))
    observer.observe(ref.current!)
    return () => observer.disconnect()
  }, [])
  const length = Math.max(coil.length_m, other?.length_m ?? 0)

  return (
    <section ref={ref}>
      <div className="coil-legend">
        <span>
          <i className="line-key own" /> Coil #{coil.coil}
        </span>
        {other && (
          <span>
            <i className="line-key other" /> Coil #{other.coil}
          </span>
        )}
        <span>
          <i className="tolerance-key" /> within tolerance
        </span>
        <span>
          <i className="outside-key" /> coil #{coil.coil} outside tolerance
        </span>
        <span className="at">{at === null ? '' : `at ${at.toFixed(0)} m`}</span>
      </div>
      {width > 0 && (
        <>
          {MEASURES.map((m) => (
            <ProfileChart
              key={m.id}
              measure={m}
              coil={coil}
              other={other}
              width={width}
              length={length}
              at={at}
              onPoint={setAt}
            />
          ))}
          <DistanceAxis width={width} length={length} />
        </>
      )}
      <table className="coil-results">
        <thead>
          <tr>
            <th>Coil</th>
            <th>Measured</th>
            <th>Target</th>
            <th>Mean</th>
            <th>Lowest</th>
            <th>Highest</th>
            <th>In tolerance</th>
          </tr>
        </thead>
        <tbody>
          {MEASURES.flatMap((m) =>
            (other ? [coil, other] : [coil]).map((c) => {
              const r = c.results[m.id]
              return (
                <tr key={m.id + c.key}>
                  <td>#{c.coil}</td>
                  <td>
                    {m.name} ({m.unit})
                  </td>
                  <td>{c.targets[m.id].toFixed(m.digits)}</td>
                  <td>{r.mean.toFixed(m.digits)}</td>
                  <td>{r.min.toFixed(m.digits)}</td>
                  <td>{r.max.toFixed(m.digits)}</td>
                  <td>{r.within_pct.toFixed(1)} %</td>
                </tr>
              )
            })
          )}
        </tbody>
      </table>
      <Readings coil={coil} other={other} />
    </section>
  )
}

/** Every finished coil, with its thickness and temperatures from head to tail. */
export function CoilQuality({ onClose }: { onClose: () => void }) {
  const { coils, error } = useCoils()
  // Until one is picked, the newest coil is shown.
  const [picked, setPicked] = useState<string | null>(null)
  const [compared, setCompared] = useState<string | null>(null)
  const has = (key: string | null) => Boolean(coils?.some((c) => c.key === key))
  const shownKey = has(picked) ? picked : (coils?.[0]?.key ?? null)
  const coil = useCoil(shownKey)
  const other = useCoil(has(compared) && compared !== shownKey ? compared : null)
  const [printed, setPrinted] = useState<Coil | null>(null)

  const print = (report: Coil) => {
    const title = document.title
    window.addEventListener(
      'afterprint',
      () => {
        document.title = title
        setPrinted(null)
      },
      { once: true }
    )
    flushSync(() => setPrinted(report))
    document.title = coilFileName(report) // the name a saved PDF gets
    window.print()
  }

  return (
    <aside className="side-panel coil-panel scroller" aria-label="Coil quality">
      <header>
        <h2>Coil quality</h2>
        <button type="button" className="btn" onClick={onClose} aria-label="Close coil quality">
          <X size={14} />
        </button>
      </header>
      {error && <p className="err">Could not load the coils: {error}</p>}
      {coils?.length === 0 && (
        <p className="muted">No coils yet. Each coil appears here as soon as it is fully coiled.</p>
      )}
      {coils && coils.length > 0 && (
        <>
          <div className="coil-filters">
            <label>
              Coil{' '}
              <select value={has(picked) ? picked! : ''} onChange={(e) => setPicked(e.target.value || null)}>
                <option value="">Newest (#{coils[0].coil})</option>
                {coils.map((c) => (
                  <option key={c.key} value={c.key}>
                    #{c.coil}, {time(c)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Compare with{' '}
              <select value={compared ?? ''} onChange={(e) => setCompared(e.target.value || null)}>
                <option value="">nothing</option>
                {coils
                  .filter((c) => c.key !== shownKey)
                  .map((c) => (
                    <option key={c.key} value={c.key}>
                      #{c.coil}, {time(c)}
                    </option>
                  ))}
              </select>
            </label>
          </div>
          {coil && (
            <>
              <div className="coil-actions">
                <button type="button" className="btn" onClick={() => print(coil)}>
                  <Printer size={13} /> Print report for #{coil.coil}
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() => download(coilFileName(coil), readingsCsv(coil))}
                >
                  <Download size={13} /> Readings of #{coil.coil} (CSV)
                </button>
              </div>
              <CoilCharts coil={coil} other={other} />
            </>
          )}
          {printed && <CoilReport coil={printed} />}
          <div className="coil-list-head">
            <h3>
              {coils.length} finished coil{coils.length === 1 ? '' : 's'}
            </h3>
            <button
              type="button"
              className="btn"
              onClick={() => download(`coils-to-${coilFileName(coils[0]).slice(5)}`, coilsCsv(coils))}
            >
              <Download size={13} /> All coils (CSV)
            </button>
          </div>
          <table className="coil-list">
            <thead>
              <tr>
                <th>Coil</th>
                <th>Finished</th>
                <th>Steel</th>
                <th>Thickness</th>
                <th>F7 temp.</th>
                <th>Coiling temp.</th>
                <th>Quality</th>
              </tr>
            </thead>
            <tbody>
              {coils.map((c) => (
                <tr key={c.key} className={c.key === shownKey ? 'selected' : ''}>
                  <td>
                    <button type="button" onClick={() => setPicked(c.key)} aria-pressed={c.key === shownKey}>
                      #{c.coil}
                    </button>
                  </td>
                  <td>{time(c)}</td>
                  <td>{c.grade}</td>
                  {MEASURES.map((m) => (
                    <td key={m.id}>{c.results[m.id].within_pct.toFixed(0)} %</td>
                  ))}
                  <td>
                    <Quality quality={c.quality} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="muted">
            Percentages show how much of the strip is within ±{coils[0].limits.thickness_mm.marginal * 1000} µm, ±
            {coils[0].limits.fdt_c.marginal} °C and ±{coils[0].limits.ct_c.marginal} °C of target. Quality uses the
            coil's averages and the mill HMI's own limits. The two F7 lines end before the tail because in the
            model the tail leaves F7 about 5 % before the full strip length has come out.
          </p>
        </>
      )}
    </aside>
  )
}
