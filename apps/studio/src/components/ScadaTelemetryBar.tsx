import { Activity, Flame, Gauge } from 'lucide-react'
import { useTelemetry, useTelemetryHistory } from '../live/telemetryStore'
import { DatacenterBar } from './DatacenterBar'
import { MillStatus } from './MillStatus'

interface ScadaTelemetryBarProps {
  selectedId: string | null
  onSelectEquipment: (id: string) => void
}

const TCM_STAND_IDS = ['stand_1', 'stand_2', 'stand_3', 'stand_4', 'stand_5']
const HSM_STAND_IDS = ['hsm_f1', 'hsm_f2', 'hsm_f3', 'hsm_f4', 'hsm_f5', 'hsm_f6', 'hsm_f7']

export function ScadaTelemetryBar({
  selectedId,
  onSelectEquipment,
}: ScadaTelemetryBarProps) {
  const telemetry = useTelemetry((f) => f)
  const history = useTelemetryHistory()
  if (!telemetry) return null
  if (telemetry.datacenter) {
    return (
      <DatacenterBar
        telemetry={telemetry}
        state={telemetry.datacenter}
        selectedId={selectedId}
        onSelectEquipment={onSelectEquipment}
      />
    )
  }

  const isHsm = Boolean(telemetry.equipment['hsm_f1'])
  const standIds = isHsm ? HSM_STAND_IDS : TCM_STAND_IDS
  const maxForceKn = isHsm ? 35000 : 20000
  const standPrefix = isHsm ? 'F' : 'S'

  const sparkPoints = history
    .map((pt, idx) => {
      const x = (idx / Math.max(1, history.length - 1)) * 280
      const clamped = Math.max(-25, Math.min(25, pt.exitGaugeErrorUm))
      const y = 32 - (clamped / 25) * 26
      return `${x.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')

  const gaugeErr = telemetry.summary.exit_gauge_error_um
  const sparkColor =
    Math.abs(gaugeErr ?? 0) > 15 ? '#ef4444' : Math.abs(gaugeErr ?? 0) > 8 ? '#f59e0b' : '#38bdf8'

  return (
    <footer className="scada-bar">
      {telemetry.process && <MillStatus process={telemetry.process} />}

      {/* 1. Exit Gauge Deviation Sparkline */}
      <div className="scada-card">
        <div className="scada-header">
          <Activity size={13} />
          <span>Exit Gauge Deviation (±25 µm)</span>
          <strong style={{ color: sparkColor, marginLeft: 'auto' }}>
            {gaugeErr === null ? 'no strip' : `${gaugeErr >= 0 ? '+' : ''}${gaugeErr.toFixed(1)} µm`}
          </strong>
        </div>
        <svg viewBox="0 0 280 64" className="scada-spark" aria-label="Exit gauge deviation">
          <line x1="0" y1="32" x2="280" y2="32" stroke="#334155" strokeDasharray="3 3" />
          <line x1="0" y1="21.6" x2="280" y2="21.6" stroke="rgba(56,189,248,0.18)" />
          <line x1="0" y1="42.4" x2="280" y2="42.4" stroke="rgba(56,189,248,0.18)" />
          {sparkPoints && (
            <polyline
              fill="none"
              stroke={sparkColor}
              strokeWidth="2"
              strokeLinejoin="round"
              points={sparkPoints}
            />
          )}
        </svg>
      </div>

      {/* 2. Stand Rolling Force Profile (S1-S5) */}
      <div className="scada-card">
        <div className="scada-header">
          <Gauge size={13} />
          <span>Rolling Force Profile (MN)</span>
          <small style={{ marginLeft: 'auto', color: 'var(--muted)' }}>
            {telemetry.summary.total_power_mw?.toFixed(2) ?? '–'} MW
          </small>
        </div>
        <div
          className="scada-bars"
          style={{ gridTemplateColumns: `repeat(${standIds.length}, 1fr)` }}
        >
          {standIds.map((id, idx) => {
            const eq = telemetry.equipment[id]
            const forceKn = eq?.force_kn ?? 0
            const pct = Math.min(100, (forceKn / maxForceKn) * 100)
            const status = eq?.status ?? 'nominal'
            return (
              <button
                key={id}
                type="button"
                className={`scada-bar-col ${selectedId === id ? 'selected' : ''}`}
                onClick={() => onSelectEquipment(id)}
              >
                <div className="scada-bar-track">
                  <div className={`scada-bar-fill ${status}`} style={{ height: `${pct}%` }} />
                </div>
                <span className="scada-bar-val">{eq?.force_kn === undefined ? '–' : (forceKn / 1000).toFixed(1)}</span>
                <span className="scada-bar-lbl">
                  {standPrefix}
                  {idx + 1}
                </span>
              </button>
            )
          })}
        </div>
      </div>

      {/* 3. Inter-Stand Tension / Temperature Profile */}
      <div className="scada-card">
        <div className="scada-header">
          <Flame size={13} />
          <span>{isHsm ? 'Finishing Stand Temps (°C)' : 'Inter-Stand Tension (MPa)'}</span>
          <small style={{ marginLeft: 'auto', color: '#fb923c' }}>
            {isHsm
              ? telemetry.equipment['hsm_f7']?.temp_c
                ? `FDT ${telemetry.equipment['hsm_f7'].temp_c.toFixed(0)}°C`
                : 'no strip'
              : `Furnace ${telemetry.summary.furnace_temp_c?.toFixed(0) ?? '–'} °C`}
          </small>
        </div>
        <div
          className="scada-bars"
          style={{ gridTemplateColumns: `repeat(${standIds.length}, 1fr)` }}
        >
          {standIds.map((id, idx) => {
            const eq = telemetry.equipment[id]
            const val = isHsm ? (eq?.temp_c ?? 0) : (eq?.tension_mpa ?? 0)
            const pct = !val
              ? 0
              : isHsm
              ? Math.min(100, Math.max(10, ((val - 750) / 320) * 100))
              : Math.min(100, (val / 200) * 100)
            return (
              <button
                key={id}
                type="button"
                className={`scada-bar-col ${selectedId === id ? 'selected' : ''}`}
                onClick={() => onSelectEquipment(id)}
              >
                <div className="scada-bar-track">
                  <div
                    className={`scada-bar-fill ${isHsm ? 'warning' : 'tension'}`}
                    style={{ height: `${pct}%` }}
                  />
                </div>
                <span className="scada-bar-val">{val ? val.toFixed(0) : '–'}</span>
                <span className="scada-bar-lbl">
                  {isHsm ? `F${idx + 1}` : `T${idx + 1}`}
                </span>
              </button>
            )
          })}
        </div>
      </div>
    </footer>
  )
}
