import { Activity, Zap } from 'lucide-react'
import { useTelemetry } from '../live/telemetryStore'
import type { TelemetryFrame } from '../types/telemetry'

interface TelemetryCardProps {
  setControls: (patch: Partial<TelemetryFrame['controls']>) => void
  send: (msg: unknown) => void
}

export function TelemetryCard({ setControls, send }: TelemetryCardProps) {
  const telemetry = useTelemetry((f) => f)
  if (!telemetry) return null
  const { summary, controls, alarms, faults } = telemetry

  return (
    <section className="card">
      <div className="card-title">
        <Activity size={14} className="ok" />
        <span>Live Plant Telemetry</span>
      </div>
      <div className="kv-grid" style={{ marginBottom: 8 }}>
        <div>
          <span>Exit Gauge</span>
          <strong>{summary.exit_gauge_mm.toFixed(3)} mm</strong>
        </div>
        <div>
          <span>Gauge Err</span>
          <strong>
            {summary.exit_gauge_error_um >= 0 ? '+' : ''}
            {summary.exit_gauge_error_um.toFixed(1)} µm
          </strong>
        </div>
        <div>
          <span>Line Speed</span>
          <strong>{summary.line_speed_ms.toFixed(1)} m/s</strong>
        </div>
        <div>
          <span>Total Power</span>
          <strong>{summary.total_power_mw.toFixed(2)} MW</strong>
        </div>
      </div>
      <div className="chip-grid">
        <button
          type="button"
          className={`chip ${controls.agc_enabled ? 'active' : ''}`}
          onClick={() => setControls({ agc_enabled: !controls.agc_enabled })}
        >
          AGC: {controls.agc_enabled ? 'ON' : 'OFF'}
        </button>
        <button
          type="button"
          className="chip"
          onClick={() => send({ type: 'disturbance', delta_mm: 0.3 })}
        >
          <Zap size={11} style={{ marginRight: 3 }} />
          Disturbance
        </button>
        {faults.length > 0 && (
          <button type="button" className="chip" onClick={() => send({ type: 'clear_faults' })}>
            Clear faults
          </button>
        )}
      </div>
      {alarms.length > 0 && (
        <ul className="issue-list" style={{ marginTop: 8 }}>
          {alarms.map((a) => (
            <li
              key={`${a.equipmentId}:${a.message}`}
              className={a.severity === 'alarm' ? 'error' : 'warning'}
            >
              <strong>{a.severity.toUpperCase()}</strong>: {a.message}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
