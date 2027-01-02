import { useState } from 'react'
import { Activity, PlugZap } from 'lucide-react'
import { canOperate } from '../live/access'
import type { DatacenterState, TelemetryFrame } from '../types/telemetry'

interface DatacenterCardProps {
  telemetry: TelemetryFrame
  state: DatacenterState
  /** Left out where nothing may be changed, as on a phone. */
  setControls?: (patch: Partial<TelemetryFrame['controls']>) => void
  send?: (msg: unknown) => void
}

/** The breakers of the plant, or of one SST with its four rows. */
const breakersOf = (sst: number): [id: string, name: string][] =>
  sst === 0
    ? [['hv_incoming', '35 kV incoming'], ...[1, 2, 3].map((n): [string, string] => [`hv_sst_${n}`, `SST ${n}`])]
    : [
        [`hv_sst_${sst}`, '35 kV'],
        ...[1, 2, 3, 4].map((n) => (sst - 1) * 4 + n).map((row): [string, string] => [`dc_feeder_${row}`, `Row ${row}`]),
        [`dc_battery_${sst}`, 'Battery'],
      ]
const BATTERY_SETTINGS = [-7.5, -3, 0, 3, 7.5]
/** Faults at the battery and the cooling of an SST: machine and kind. */
const practiceFaults = (sst: number): [id: string, name: string][] => [
  [`cdu_${sst * 4 - 2}_b:pump`, `Coolant pump of row ${sst * 4 - 2} stops`],
  [`cdu_${sst * 4 - 3}_a:strainer`, `Coolant strainer of row ${sst * 4 - 3} clogs`],
  [`sst_${sst}:cooling`, `SST ${sst} is cooled badly`],
  [`ess_dcdc_${sst}:module`, 'Battery converter loses a power module'],
  [`ess_dcdc_${sst}:cooling`, 'Battery converter is cooled badly'],
  [`ess_${sst * 2 - 1}:cell`, `Weak cell in battery container ${sst * 2 - 1}`],
  [`ess_${sst * 2}:cooling`, `Battery container ${sst * 2} loses its cooling`],
]
const LOAD_SETTINGS = [100, 75, 50, 25, 0]

const batteryText = (mw: number) =>
  Math.abs(mw) < 0.02 ? 'Standing by' : `${mw > 0 ? 'Gives' : 'Takes'} ${Math.abs(mw).toFixed(2)} MW`

export function DatacenterCard({ telemetry, state: plant, setControls, send }: DatacenterCardProps) {
  const { controls, faults, alarms, sst_test: test, system_test: played } = telemetry
  const [chosen, setChosen] = useState(0)
  const shown = test ? 0 : chosen
  const state = { ...plant, ...plant.ssts.find((s) => s.sst === shown) }
  const supply =
    state.restart_sec !== null
      ? `SST restarts in ${state.restart_sec.toFixed(0)} s`
      : { grid: 'Grid through the SST', battery: 'Battery only', off: 'None', mixed: 'Not all from the grid' }[state.state]
  const values: [name: string, value: string][] = [
    ['800 V Supply', supply],
    ['Load Served', `${state.served_pct} %`],
    [shown ? 'From the Grid' : 'Grid Power', `${state.grid_mw.toFixed(2)} MW`],
    ['Grid Voltage', state.grid_hz === null ? 'lost' : `${state.grid_kv.toFixed(1)} kV, ${state.grid_hz.toFixed(test ? 2 : 0)} Hz`],
    ['Racks', `${state.racks_mw.toFixed(2)} MW`],
    ['SST Losses', `${state.loss_kw.toFixed(0)} kW`],
    ['800 V Bus', `${state.bus_v.toFixed(0)} V`],
    ['Bus, Last 0.1 s', `${state.bus_min_v.toFixed(0)}–${state.bus_max_v.toFixed(0)} V`],
    ['Module Links', `${state.link_v.toFixed(0)} V`],
    ['Hottest Junction', `${state.junction_c.toFixed(0)} °C`],
    ['Battery', batteryText(state.battery_mw)],
    ['Battery Charge', `${state.soc_pct.toFixed(1)} %${state.battery_min === null ? '' : `, ${state.battery_min.toFixed(0)} min`}`],
  ]
  return (
    <section className="card">
      <div className="card-title">
        <Activity size={14} className="ok" />
        <span>{test ? 'SST Test Case (played, not live)' : played ? 'System Test (played, not live)' : 'Live Power Flow (simulation)'}</span>
      </div>
      {!test && (
        <div className="chip-grid" role="group" aria-label="Show the whole plant or one SST" style={{ marginBottom: 8 }}>
          {[0, ...plant.ssts.map((s) => s.sst)].map((n) => {
            const one = plant.ssts.find((s) => s.sst === n)
            const trouble = one && (one.state !== 'grid' || one.served_pct < 100)
            return (
              <button
                key={n}
                type="button"
                className={`chip ${chosen === n ? 'active' : ''}`}
                aria-pressed={chosen === n}
                onClick={() => setChosen(n)}
              >
                {n === 0 ? 'Whole plant' : `SST ${n}${trouble ? ' (!)' : ''}`}
              </button>
            )
          })}
        </div>
      )}
      <div className="kv-grid" style={{ marginBottom: 8 }}>
        {values.map(([name, value]) => (
          <div key={name}>
            <span>{name}</span>
            <strong>{value}</strong>
          </div>
        ))}
      </div>
      {canOperate && setControls && send && !test && !played && (
        <>
          <div className="chip-grid">
            <select
              className="chip"
              aria-label="Load profile"
              value={controls.load_profile}
              onChange={(e) => setControls({ load_profile: e.target.value })}
              title="What the racks do over time. Training: every 2 s all racks drop to 40 % for a moment. With the job scheduler on, the rows follow their jobs instead"
            >
              {(plant.load_profiles ?? ['training', 'steady']).map((name) => (
                <option key={name} value={name}>
                  Load: {{ training: 'training swings', steady: 'constant' }[name] ?? name}
                </option>
              ))}
            </select>
            <select
              className="chip"
              aria-label="Rack load"
              value={controls.rack_load_pct}
              onChange={(e) => setControls({ rack_load_pct: Number(e.target.value) })}
            >
              {[...new Set([controls.rack_load_pct ?? 100, ...LOAD_SETTINGS])]
                .sort((a, b) => b - a)
                .map((pct) => (
                  <option key={pct} value={pct}>
                    Racks {pct} %
                  </option>
                ))}
            </select>
            <select
              className="chip"
              aria-label="Energy management"
              value={controls.ems_mode}
              onChange={(e) => setControls({ ems_mode: e.target.value as typeof controls.ems_mode })}
              title="What the batteries of all SSTs do while the grid is there"
            >
              <option value="manual">Energy: by hand</option>
              <option value="smooth">Energy: smooth the swings</option>
              <option value="limit_grid">Energy: grid below {controls.grid_limit_mw} MW</option>
              <option value="reserve">Energy: charge to {controls.reserve_pct} %</option>
            </select>
            <select
              className="chip"
              aria-label="Job scheduler"
              value={controls.scheduler ?? 'off'}
              onChange={(e) => setControls({ scheduler: e.target.value as typeof controls.scheduler })}
              title="How compute jobs and power are planned together"
            >
              <option value="off">Jobs: no scheduler</option>
              <option value="priority">Jobs: shift swings, important first</option>
              <option value="budget">Jobs: also survive a grid loss</option>
            </select>
            {controls.ems_mode === 'manual' && (
              <select
                className="chip"
                aria-label="Battery power"
                value={controls.battery_mw}
                onChange={(e) => setControls({ battery_mw: Number(e.target.value) })}
              >
                {[...new Set([controls.battery_mw ?? 0, ...BATTERY_SETTINGS])]
                  .sort((a, b) => a - b)
                  .map((mw) => (
                    <option key={mw} value={mw}>
                      Batteries: {mw === 0 ? 'stand by' : `${mw > 0 ? 'discharge' : 'charge'} ${Math.abs(mw)} MW`}
                    </option>
                  ))}
              </select>
            )}
            {faults.includes('grid_line') || (
              <button
                type="button"
                className="chip"
                onClick={() => send({ type: 'disturbance', delta_mm: 0, equipment_id: 'grid_line' })}
                title="The 35 kV supply fails until you clear the faults"
              >
                <PlugZap size={11} style={{ marginRight: 3 }} />
                Lose the grid
              </button>
            )}
            <select
              className="chip"
              aria-label="Practise a fault"
              title={`Cause a fault at SST ${shown || 1} to practise. It stays until you clear the faults`}
              value=""
              onChange={(e) => {
                const [equipment_id, kind] = e.target.value.split(':')
                send({ type: 'disturbance', delta_mm: 0, equipment_id, kind })
              }}
            >
              <option value="">Practise a fault at SST {shown || 1}…</option>
              {practiceFaults(shown || 1).map(([id, name]) => (
                <option key={id} value={id}>
                  {name}
                </option>
              ))}
            </select>
            {faults.length > 0 && (
              <button type="button" className="chip" onClick={() => send({ type: 'clear_faults' })}>
                Clear faults
              </button>
            )}
          </div>
          <p className="muted" style={{ margin: '8px 0 4px' }}>
            Breakers{shown ? ` of SST ${shown}` : ''}: click to open or close
          </p>
          <div className="chip-grid">
            {breakersOf(shown).map(([id, name]) => {
              const closed = controls.breakers?.[id] ?? true
              return (
                <button
                  key={id}
                  type="button"
                  className={`chip ${closed ? 'active' : ''}`}
                  aria-pressed={closed}
                  onClick={() => setControls({ breakers: { [id]: !closed } })}
                >
                  {name}: {closed ? 'closed' : faults.includes(id) ? 'tripped' : 'open'}
                </button>
              )
            })}
          </div>
        </>
      )}
      {alarms.length > 0 && (
        <ul className="issue-list" style={{ marginTop: 8 }}>
          {alarms.map((a) => (
            <li key={`${a.equipmentId}:${a.message}`} className={a.severity === 'alarm' ? 'error' : 'warning'}>
              <strong>{a.severity.toUpperCase()}</strong>: {a.message}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
