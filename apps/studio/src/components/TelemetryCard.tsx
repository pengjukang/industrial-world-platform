import { Activity, Zap } from 'lucide-react'
import { canOperate } from '../live/access'
import { useLiveSource, useTelemetry, useWaitingMessage } from '../live/telemetryStore'
import type { TelemetryFrame } from '../types/telemetry'
import { DatacenterCard } from './DatacenterCard'
import { JobsCard } from './JobsCard'
import { WorkOrders } from './WorkOrders'

type TelemetryCardProps =
  | {
      readOnly?: false
      setControls: (patch: Partial<TelemetryFrame['controls']>) => void
      send: (msg: unknown) => void
    }
  | { readOnly: true }

/** Same choices as the speed menu in the mill HMI. */
const SIM_SPEEDS = [1, 2, 5, 10, 20, 60, 100, 200]

const clock = (sec: number) =>
  [sec / 3600, (sec / 60) % 60, sec % 60].map((v) => String(Math.floor(v)).padStart(2, '0')).join(':')

export function TelemetryCard(props: TelemetryCardProps) {
  const telemetry = useTelemetry((f) => f)
  const waiting = useWaitingMessage()
  const isPlant = useLiveSource() === 'plant'
  const title = !isPlant ? 'Live Plant Telemetry' : telemetry?.simulated_plc ? 'Simulated PLC (view only)' : 'Real Plant (view only)'
  if (!telemetry) {
    return waiting ? (
      <section className="card">
        <div className="card-title">
          <Activity size={14} />
          <span>{title}</span>
        </div>
        <p className="muted">{waiting}</p>
      </section>
    ) : null
  }
  if (telemetry.datacenter) {
    const operate = props.readOnly ? {} : { setControls: props.setControls, send: props.send }
    return (
      <>
        <DatacenterCard telemetry={telemetry} state={telemetry.datacenter} {...operate} />
        {telemetry.datacenter.jobs && !telemetry.sst_test && (
          <JobsCard jobs={telemetry.datacenter.jobs} send={telemetry.system_test ? undefined : operate.send} />
        )}
        <WorkOrders />
      </>
    )
  }
  const { summary, controls, alarms, faults, process, signals } = telemetry
  const missing = Object.entries(signals?.missing ?? {})
  const error = summary.exit_gauge_error_um

  return (
    <section className="card">
      <div className="card-title">
        <Activity size={14} className="ok" />
        <span>{title}</span>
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
          <strong>{summary.line_speed_ms?.toFixed(1) ?? '–'} m/s</strong>
        </div>
        <div>
          <span>{process && !isPlant ? 'Rolling Power (schedule)' : 'Total Power'}</span>
          <strong>{summary.total_power_mw?.toFixed(2) ?? '–'} MW</strong>
        </div>
        {signals && (
          <div>
            <span>Usable Signals</span>
            <strong>
              {signals.good} of {signals.total}
            </strong>
          </div>
        )}
        {process && !isPlant && (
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
      {isPlant && (
        <>
          <p className="muted">
            The strip&apos;s position is estimated from speeds. Thickness between F1 and F6 is calculated.
          </p>
          {missing.length > 0 && (
            <details className="muted">
              <summary>Missing signals ({missing.length})</summary>
              <ul className="issue-list">
                {missing.map(([tag, reason]) => (
                  <li key={tag} className="warning">
                    <strong>{tag}</strong>: {reason}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
      {!isPlant && canOperate && !props.readOnly && <div className="chip-grid">
        {controls.sim_speed !== undefined && (
          <select
            className="chip"
            aria-label="Simulation speed"
            value={controls.sim_speed}
            onChange={(e) => props.setControls({ sim_speed: Number(e.target.value) })}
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
          onClick={() => props.setControls({ agc_enabled: !controls.agc_enabled })}
        >
          AGC: {controls.agc_enabled ? 'ON' : 'OFF'}
        </button>
        <button
          type="button"
          className="chip"
          onClick={() => props.send({ type: 'disturbance', delta_mm: 0.3 })}
        >
          <Zap size={11} style={{ marginRight: 3 }} />
          Disturbance
        </button>
        {faults.length > 0 && (
          <button type="button" className="chip" onClick={() => props.send({ type: 'clear_faults' })}>
            Clear faults
          </button>
        )}
      </div>}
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
