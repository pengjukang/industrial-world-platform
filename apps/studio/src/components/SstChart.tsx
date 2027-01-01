import { memo, useMemo, useState } from 'react'
import { SIGNALS, type SstColumns, type SstPanel } from '../live/sstTests'
import { useTelemetry } from '../live/telemetryStore'
import { linePath } from './coilChart'
import { axisOf, nearest, niceTicks } from './sstChartScale'

const COLORS = ['var(--series-1)', 'var(--series-2)', 'var(--series-3)']
const PLOT = { left: 46, right: 8, top: 6, height: 96, lane: 30 }

/** The moment the 3D view shows. It moves ten times a second, so nothing else is drawn with it. */
function PlayedAt({ id, x, height }: { id: string; x: (t: number) => number; height: number }) {
  const t = useTelemetry((f) => [f?.sst_test, f?.system_test].find((test) => test?.case === id)?.t ?? null)
  return t === null ? null : <line className="played" x1={x(t)} x2={x(t)} y1={PLOT.top} y2={PLOT.top + height} />
}

function Axis({ width, top, end, x, perSec }: { width: number; top: number; end: number; x: (t: number) => number; perSec: number }) {
  return niceTicks(0, end * perSec, Math.max(3, Math.floor(width / 90))).map((v) => (
    <text key={v} x={Math.min(x(v / perSec), width - 18)} y={top + 12} textAnchor="middle">
      {v}
    </text>
  ))
}

interface Props {
  panel: SstPanel
  data: Pick<SstColumns, 'case' | 'cols'>
  end: number
  width: number
  onSeek?: (t: number) => void
  signals?: typeof SIGNALS
  /** Time in seconds instead of milliseconds. */
  seconds?: boolean
}

/** One chart of the dashboard, for the whole length of the case. */
export const SstChart = memo(function SstChart({ panel, data, end, width, onSeek, signals = SIGNALS, seconds }: Props) {
  const [at, setAt] = useState<number | null>(null)
  const t = data.cols.t as number[]
  const keys = panel.keys.filter((k) => data.cols[k])
  const height = panel.flags ? keys.length * PLOT.lane : PLOT.height
  const inner = width - PLOT.left - PLOT.right
  const x = (sec: number) => PLOT.left + (sec / end) * inner
  const { lo, hi } = useMemo(() => axisOf(panel, keys.map((k) => data.cols[k])), [panel, data, keys.length])
  const y = (v: number) => PLOT.top + ((hi - v) / (hi - lo)) * height
  const paths = useMemo(
    () =>
      keys.map((k, lane) =>
        linePath(
          data.cols[k],
          (i) => x(t[i]),
          panel.flags ? (v) => PLOT.top + (lane + 0.88 - 0.4 * Math.min(1, v)) * PLOT.lane : y
        )
      ),
    [data, panel, width, lo, hi]
  )
  const i = at === null ? t.length - 1 : Math.min(t.length - 1, at)
  const pick = (clientX: number, svg: SVGSVGElement) => {
    const sec = ((clientX - svg.getBoundingClientRect().left - PLOT.left) / inner) * end
    return nearest(t, sec)
  }
  const text = (k: string) => {
    const v = data.cols[k][i]
    if (v === null || v === undefined) return '–'
    return panel.flags ? (v ? 'yes' : 'no') : `${v.toFixed(signals[k][2])}`
  }
  return (
    <figure className="sst-chart">
      <figcaption>
        <strong>{panel.title}</strong>
        {!panel.flags &&
          keys.map((k, n) => (
            <span key={k}>
              {keys.length > 1 && <i style={{ background: COLORS[n % 3] }} />}
              {keys.length > 1 && signals[k][0]} <b>{text(k)}</b>
            </span>
          ))}
        <span className="at">{at === null ? 'at the end' : seconds ? `at ${t[i].toFixed(1)} s` : `at ${(t[i] * 1000).toFixed(1)} ms`}</span>
      </figcaption>
      <svg
        width={width}
        height={PLOT.top + height + 16}
        role="img"
        aria-label={`${panel.title} over ${end} seconds`}
        className={onSeek ? 'seekable' : undefined}
        onPointerMove={(e) => setAt(pick(e.clientX, e.currentTarget))}
        onPointerLeave={() => setAt(null)}
        onClick={(e) => onSeek?.(t[pick(e.clientX, e.currentTarget)])}
      >
        {panel.flags
          ? keys.map((k, lane) => (
              <text key={k} x={PLOT.left + 4} y={PLOT.top + lane * PLOT.lane + 9} className="lane">
                {signals[k][0]}: {text(k)}
              </text>
            ))
          : niceTicks(lo, hi, 4).map((v) => (
              <g key={v}>
                <line className="grid" x1={PLOT.left} x2={width - PLOT.right} y1={y(v)} y2={y(v)} />
                <text x={PLOT.left - 5} y={y(v) + 3} textAnchor="end">
                  {v}
                </text>
              </g>
            ))}
        {panel.ref
          ?.filter(([v]) => v > lo && v < hi)
          .map(([v, name], n) => (
            <g key={name + v}>
              <line className="limit" x1={PLOT.left} x2={width - PLOT.right} y1={y(v)} y2={y(v)} />
              {/* Side by side, because limits lie close to each other */}
              <text x={width - PLOT.right - n * 90} y={y(v) - 3} textAnchor="end">
                {name}
              </text>
            </g>
          ))}
        {paths.map((path, n) => (
          <path key={keys[n]} d={path} fill="none" stroke={COLORS[panel.flags ? 0 : n % 3]} strokeWidth={1.5} />
        ))}
        {at !== null && <line className="cursor" x1={x(t[i])} x2={x(t[i])} y1={PLOT.top} y2={PLOT.top + height} />}
        <PlayedAt id={data.case} x={x} height={height} />
        <Axis width={width} top={PLOT.top + height} end={end} x={x} perSec={seconds ? 1 : 1000} />
      </svg>
      {panel.note && <small>{panel.note}</small>}
    </figure>
  )
})
