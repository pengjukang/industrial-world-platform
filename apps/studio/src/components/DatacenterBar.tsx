import { useState } from 'react'
import { Activity, Gauge, Thermometer } from 'lucide-react'
import { usePowerHistory, type PowerHistoryPoint } from '../live/telemetryStore'
import type { DatacenterState, TelemetryFrame } from '../types/telemetry'

const SERIES = [
  { key: 'load', name: 'Racks and cooling', color: 'var(--power-load)' },
  { key: 'grid', name: 'Grid', color: 'var(--power-grid)' },
  { key: 'battery', name: 'Battery', color: 'var(--power-battery)' },
] as const

const WIDTH = 320
const HEIGHT = 64
/** Fixed, so a swing looks as large as it is: the batteries take at most 7.5 MW, the three SSTs give 29.2 MW. */
const MIN_MW = -7.5
const MAX_MW = 30
const SPAN_SEC = 30
const y = (mw: number) => 2 + ((MAX_MW - mw) / (MAX_MW - MIN_MW)) * (HEIGHT - 4)

function PowerChart({ points }: { points: PowerHistoryPoint[] }) {
  const [hover, setHover] = useState<number | null>(null)
  const last = points.at(-1)
  if (!last) return null
  const x = (t: number) => WIDTH - ((last.t - t) / SPAN_SEC) * WIDTH
  const at = hover === null ? last : points.reduce((a, b) => (Math.abs(x(b.t) - hover) < Math.abs(x(a.t) - hover) ? b : a))
  return (
    <>
      <div className="power-legend">
        {SERIES.map(({ key, name, color }) => (
          <span key={key}>
            <i style={{ background: color }} />
            {name} <strong>{at[key].toFixed(2)}</strong>
          </span>
        ))}
        <span>{hover === null ? 'MW now' : `MW, ${(last.t - at.t).toFixed(1)} s ago`}</span>
      </div>
      <svg
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        preserveAspectRatio="none"
        className="scada-spark power-chart"
        role="img"
        aria-label={`Power over the last ${SPAN_SEC} seconds`}
        onPointerMove={(e) => {
          const box = e.currentTarget.getBoundingClientRect()
          setHover(((e.clientX - box.left) / box.width) * WIDTH)
        }}
        onPointerLeave={() => setHover(null)}
      >
        {[0, 10, 20, 30].map((mw) => (
          <line key={mw} x1="0" x2={WIDTH} y1={y(mw)} y2={y(mw)} className={mw === 0 ? 'zero' : 'grid'} />
        ))}
        {SERIES.map(({ key, color }) => (
          <polyline
            key={key}
            fill="none"
            stroke={color}
            points={points.map((p) => `${x(p.t).toFixed(1)},${y(p[key]).toFixed(1)}`).join(' ')}
          />
        ))}
        {hover !== null && <line x1={x(at.t)} x2={x(at.t)} y1="0" y2={HEIGHT} className="cursor" />}
      </svg>
    </>
  )
}

interface BarProps {
  id: string
  label: string
  value: string
  share: number
  status: string
  selected: boolean
  onSelect: (id: string) => void
}

function Bar({ id, label, value, share, status, selected, onSelect }: BarProps) {
  return (
    <button type="button" className={`scada-bar-col ${selected ? 'selected' : ''}`} onClick={() => onSelect(id)}>
      <div className="scada-bar-track">
        <div className={`scada-bar-fill ${status}`} style={{ height: `${Math.min(100, Math.max(0, share * 100))}%` }} />
      </div>
      <span className="scada-bar-val">{value}</span>
      <span className="scada-bar-lbl">{label}</span>
    </button>
  )
}

export function DatacenterBar({
  telemetry,
  state,
  selectedId,
  onSelectEquipment,
}: {
  telemetry: TelemetryFrame
  state: DatacenterState
  selectedId: string | null
  onSelectEquipment: (id: string) => void
}) {
  const points = usePowerHistory()
  const rows = state.ssts.flatMap(({ sst }) => [1, 2, 3, 4].map((n) => (sst - 1) * 4 + n))
  const bar = (id: string, label: string, value: string, share: number) => (
    <Bar
      key={id}
      id={id}
      label={label}
      value={value}
      share={share}
      status={telemetry.equipment[id]?.status ?? 'nominal'}
      selected={selectedId === id}
      onSelect={onSelectEquipment}
    />
  )
  return (
    <footer className="scada-bar">
      <div className="scada-card">
        <div className="scada-header">
          <Activity size={13} />
          <span>Power, Last {SPAN_SEC} s (grid lines every 10 MW)</span>
        </div>
        <PowerChart points={points} />
      </div>

      <div className="scada-card">
        <div className="scada-header">
          <Gauge size={13} />
          <span>Rack Rows (MW)</span>
          <small style={{ marginLeft: 'auto' }}>{state.load_mw.toFixed(2)} MW</small>
        </div>
        <div className="scada-bars" style={{ gridTemplateColumns: `repeat(${rows.length}, 1fr)` }}>
          {rows.map((row) => {
            const mw = (telemetry.equipment[`dc_feeder_${row}`]?.power_kw ?? 0) / 1000
            return bar(`dc_feeder_${row}`, `${row}`, mw.toFixed(1), mw / 2.43)
          })}
        </div>
      </div>

      <div className="scada-card">
        <div className="scada-header">
          <Thermometer size={13} />
          <span>Coolant Return by Row, hotter CDU (°C)</span>
          <small style={{ marginLeft: 'auto' }}>supply {telemetry.equipment.cdu_1_a?.supply_c?.toFixed(0) ?? '–'} °C</small>
        </div>
        <div className="scada-bars" style={{ gridTemplateColumns: `repeat(${rows.length}, 1fr)` }}>
          {rows.map((row) => {
            const [a, b] = ['a', 'b'].map((side) => telemetry.equipment[`cdu_${row}_${side}`]?.temp_c ?? 0)
            return bar(`cdu_${row}_${b > a ? 'b' : 'a'}`, `${row}`, Math.max(a, b).toFixed(0), (Math.max(a, b) - 30) / 35)
          })}
        </div>
      </div>
    </footer>
  )
}
