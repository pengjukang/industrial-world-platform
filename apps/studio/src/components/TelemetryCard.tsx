import { Activity, Zap } from 'lucide-react'
import { useTelemetry, useWaitingMessage } from '../live/telemetryStore'
import type { TelemetryFrame } from '../types/telemetry'

interface TelemetryCardProps {
  setControls: (patch: Partial<TelemetryFrame['controls']>) => void
  send: (msg: unknown) => void
}

/** Same choices as the speed menu in the mill HMI. */
const SIM_SPEEDS = [1, 2, 5, 10, 20, 60, 100, 200]

const clock = (sec: number) =>
  [sec / 3600, (sec / 60) % 60, sec % 60].map((v) => String(Math.floor(v)).padStart(2, '0')).join(':')

export function TelemetryCard({ setControls, send }: TelemetryCardProps) {
  const telemetry = useTelemetry((f) => f)
  const waiting = useWaitingMessage()
  if (!telemetry) {
    return waiting ? (
      <section className="card">
        <div className="card-title">
          <Activity size={14} />
          <span>Live Plant Telemetry</span>
        </div>
        <p className="muted">{waiting}</p>
      </section>
    ) : null
  }
  const { summary, controls, alarms, faults, process } = telemetry
  const error = summary.exit_gauge_error_um

  return (
    <section className="card">
      <div className="card-title">
        <Activity size={14} className="ok" />
        <span>Live Plant Telemetry</span>
      </div>
      <div className="kv-grid" style={{ marginBottom: 8 }}>
        <div>
          <span>Exit Gauge</span>
          <strong>{summary.exit_gauge_mm === null ? '–' : `${summary.exit_gauge_mm.toFixed(3)} mm`}</strong>
        </div>
        <div>
          <span>Gauge Err</span>
          <strong>
            {error === null ? '–' : `${error >= 0 ? '+' : ''}${error.toFixed(1)} µm`}
          </strong>
        </div>
        <div>
          <span>Line Speed</span>
          <strong>{summary.line_speed_ms.toFixed(1)} m/s</strong>
        </div>
        <div>
          <span>{process ? 'Rolling Power (schedule)' : 'Total Power'}</span>
          <strong>{summary.total_power_mw.toFixed(2)} MW</strong>
        </div>
        {process && (
          <>
            <div>
              <span>Process Time</span>
              <strong>{clock(telemetry.time_sec)}</strong>
            </div>
            <div>
              <span>Controlled From</span>
              <strong>{telemetry.source === 'hmi' ? 'HMI window' : 'Background'}</strong>
            </div>
          </>
        )}
      </div>
      <div className="chip-grid">
        {controls.sim_speed !== undefined && (
          <select
            className="chip"
            aria-label="Simulation speed"
            value={controls.sim_speed}
            onChange={(e) => setControls({ sim_speed: Number(e.target.value) })}
          >
            {SIM_SPEEDS.map((speed) => (
              <option key={speed} value={speed}>
                Speed {speed}×
              </option>
            ))}
          </select>
        )}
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
