import { useEffect, useState } from 'react'
import { AlertTriangle, CheckCircle2, GraduationCap, Square, Undo2, X } from 'lucide-react'
import { canOperate } from '../live/access'
import { HMI_URL } from '../live/useSimulation'

type Network = 'plant' | 'sst_cases'
type Total = { faults: number; named_right: number; false_alarms: number; healthy_checks: number } | null
interface Training {
  state: 'not run' | 'waiting' | 'simulating' | 'learning' | 'comparing' | 'done' | 'failed' | 'stopped'
  network?: Network
  runs?: 'existing' | 'new'
  problem?: string
  error?: string
  pass?: number
  passes?: number
  curve?: [pass: number, error: number][]
  parts?: [fromPass: number, name: string][]
  runs_done?: number
  runs_total?: number
  minutes_so_far?: number
}
interface NetworkInfo {
  about: string
  trained: boolean
  from: string
  can_go_back: boolean
  candidate?: {
    id: string
    trained_at: string
    better: boolean
    verdict: string
    test_plants: number
    new: Total
    in_use: Total
    fixed_rules?: Total
    by_kind: Record<'new' | 'in_use', Record<string, [named: number, of: number]>>
  }
}
interface State {
  live: { state: string; found: { id: string; name: string; probability: number }[]; about: string }
  training: Training
  networks: Record<Network, NetworkInfo>
  about: string
}

const NAMES: Record<Network, string> = { plant: 'Live data center', sst_cases: 'SST test cases' }
const PARTS: Record<string, string> = { sst: 'SST', dcdc: 'battery converter', bms: 'battery', cdu: 'coolant unit' }
const FAULTS: Record<string, string> = {
  'sst.cooling': 'SST cooled badly', 'dcdc.module': 'Converter module stopped', 'dcdc.cooling': 'Converter cooled badly',
  'bms.cell': 'Weak cell', 'bms.cooling': 'Battery cooling lost', 'cdu.pump': 'Coolant pump stopped', 'cdu.strainer': 'Strainer clogging',
  sag: 'Grid voltage sag', unbalance: 'Unbalanced grid', harmonics: 'Grid harmonics', weak_grid: 'Weak grid', frequency: 'Grid frequency moving',
  grid_open: 'Grid disconnected', earth: 'Earth fault, 800 V', bus_short: 'Short circuit on the bus', bus_fault: 'Short circuit, main bus',
  feeder_short: 'Short circuit on a feeder', battery_short: 'Short circuit at the battery', battery_off: 'Battery lost',
}
const BUSY = ['waiting', 'simulating', 'learning', 'comparing']

/** The error on plants the network does not learn from, pass by pass. Each part of the network has its own line. */
function Curve({ curve, parts, passes }: { curve: [number, number][]; parts: [number, string][]; passes: number }) {
  const [W, H, left, bottom] = [360, 120, 34, 18]
  if (curve.length < 2) return null
  const top = Math.max(...curve.map(([, e]) => e)) * 1.05
  const x = (pass: number) => left + ((W - left - 6) * pass) / passes
  const y = (error: number) => 6 + (H - bottom - 6) * (1 - error / top)
  const pieces = (parts.length ? parts : [[0, ''] as [number, string]]).map(([from, name], n, all) => ({
    name, from, points: curve.filter(([p]) => p > from && p <= (all[n + 1]?.[0] ?? passes)),
  }))
  return (
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Error after ${curve.at(-1)![0]} passes: ${curve.at(-1)![1]}`} style={{ width: '100%' }}>
      {[0, top / 2, top].map((v) => (
        <g key={v}>
          <line x1={left} x2={W - 6} y1={y(v)} y2={y(v)} className="grid" />
          <text x={left - 4} y={y(v) + 3} textAnchor="end">{v.toFixed(2)}</text>
        </g>
      ))}
      {pieces.map(({ name, from, points }) => (
        <g key={`${name}${from}`}>
          <polyline points={points.map(([p, e]) => `${x(p)},${y(e)}`).join(' ')} fill="none" className="detector-line">
            <title>{points.length ? `${PARTS[name] ?? 'Error'}: now ${points.at(-1)![1].toFixed(3)}` : ''}</title>
          </polyline>
          {name && <text x={x(from) + 3} y={H - 5}>{PARTS[name] ?? name}</text>}
        </g>
      ))}
      {!parts.length && <text x={W - 6} y={H - 5} textAnchor="end">pass {curve.at(-1)![0]} of {passes}</text>}
    </svg>
  )
}

function Progress({ training }: { training: Training }) {
  const { state, network, pass = 0, passes = 0, curve = [], parts = [], runs_done = 0, runs_total = 0, minutes_so_far } = training
  const [done, total] = state === 'simulating' ? [runs_done, runs_total] : [pass, passes]
  const text = {
    waiting: 'Waiting for the training worker',
    simulating: `Simulating plants to learn from: ${runs_done} of ${runs_total}`,
    learning: `Learning: pass ${pass} of ${passes}`,
    comparing: 'Comparing the new network with the one in use, on plants neither has seen',
    failed: `The training failed: ${training.error}`,
    stopped: 'The training was stopped',
    done: 'The training is finished',
    'not run': '',
  }[state]
  if (!text) return null
  return (
    <div className="sst-chart" aria-live="polite">
      <p><strong>{network && NAMES[network]}</strong>: {text}{minutes_so_far !== undefined && `, ${minutes_so_far} min so far`}</p>
      {training.problem && <p className="sst-checks"><span className="err">{training.problem}</span></p>}
      {(state === 'simulating' || state === 'learning') && <progress value={done} max={total || 1} style={{ width: '100%' }} />}
      {curve.length > 1 && (
        <>
          <Curve curve={curve} parts={parts} passes={passes} />
          <small>Error on plants it does not learn from, after each pass. Lower is better.</small>
        </>
      )}
    </div>
  )
}

function Comparison({ info }: { info: NonNullable<NetworkInfo['candidate']> }) {
  const columns = ([['New', info.new], ['In use', info.in_use], ['Fixed rules', info.fixed_rules]] as [string, Total | undefined][]).filter(([, t]) => t)
  const kinds = Object.keys(info.by_kind.new)
  return (
    <>
      <p className="sst-result" style={{ whiteSpace: 'normal' }}>
        {info.better ? <CheckCircle2 size={13} className="ok" /> : <AlertTriangle size={13} />} {info.verdict}.
      </p>
      <table className="detector-table">
        <thead><tr><th>On {info.test_plants} virtual plants</th>{columns.map(([name]) => <th key={name}>{name}</th>)}</tr></thead>
        <tbody>
          <tr><td>Faults named right</td>{columns.map(([name, t]) => <td key={name}>{t!.named_right} of {t!.faults}</td>)}</tr>
          <tr><td>False alarms</td>{columns.map(([name, t]) => <td key={name}>{t!.false_alarms} of {t!.healthy_checks}</td>)}</tr>
        </tbody>
      </table>
      <details>
        <summary>Fault by fault</summary>
        <table className="detector-table">
          <thead><tr><th>Named right</th><th>New</th><th>In use</th></tr></thead>
          <tbody>
            {kinds.map((kind) => {
              const old = info.by_kind.in_use[kind]
              return <tr key={kind}><td>{FAULTS[kind] ?? kind}</td><td>{info.by_kind.new[kind].join(' of ')}</td><td>{old ? old.join(' of ') : 'none'}</td></tr>
            })}
          </tbody>
        </table>
      </details>
    </>
  )
}

/** The two neural fault detectors: what the live one sees, how a training goes, and whether a new network goes into use. */
export function FaultDetector({ onClose }: { onClose: () => void }) {
  const [state, setState] = useState<State | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const [network, setNetwork] = useState<Network>('plant')
  const [runs, setRuns] = useState<'existing' | 'new'>('existing')
  const url = new URL('/api/detector', HMI_URL)
  useEffect(() => {
    let wanted = true
    const read = () =>
      fetch(url).then((r) => (r.ok ? r.json() : Promise.reject(new Error(`The simulation answered ${r.status}`)))).then(
        (found) => wanted && (setState(found), setProblem(null)),
        (e) => wanted && setProblem(String(e.message ?? e)),
      )
    void read()
    const timer = setInterval(read, 2000)
    return () => {
      wanted = false
      clearInterval(timer)
    }
  }, [url.href])
  async function command(body: Record<string, string>) {
    try {
      const response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      const found = await response.json()
      if (!response.ok) throw new Error(found.detail ?? `The simulation answered ${response.status}`)
      setState((s) => s && { ...s, ...found })
      setProblem(null)
    } catch (e) {
      setProblem((e as Error).message)
    }
  }
  const busy = state ? BUSY.includes(state.training.state) : true
  const info = state?.networks[network]
  return (
    <aside className="side-panel coil-panel sst-panel" aria-label="Fault detector">
      <header className="coil-header">
        <h2>Fault Detector</h2>
        <button type="button" className="icon-btn" onClick={onClose} aria-label="Close"><X size={16} /></button>
      </header>
      {problem && <p className="sst-checks"><span className="err">{problem}</span></p>}
      {state && info && (
        <>
          <h3>Live data center now</h3>
          {state.live.state === 'watching' ? (
            state.live.found.length ? (
              <ul className="sst-checks">
                {state.live.found.map((f) => (
                  <li key={f.id} className="err"><AlertTriangle size={13} /> {f.id}: {f.name} ({Math.round(f.probability * 100)} %)</li>
                ))}
              </ul>
            ) : <p className="sst-result ok"><CheckCircle2 size={13} /> No fault seen</p>
          ) : <p>{state.live.state === 'not trained' ? 'This network has not been trained yet.' : 'It needs two minutes of live values first.'}</p>}

          <h3>Training</h3>
          <div className="chip-grid" role="group" aria-label="Which network">
            {(Object.keys(NAMES) as Network[]).map((n) => (
              <button key={n} type="button" className={`chip ${n === network ? 'active' : ''}`} aria-pressed={n === network} onClick={() => setNetwork(n)}>{NAMES[n]}</button>
            ))}
          </div>
          <p>{info.about}. In use: {info.trained ? `the network that ${info.from === 'trained here' ? 'was trained here' : 'came with the software'}` : 'none yet'}.</p>
          {canOperate && (
            <div className="coil-actions">
              <select aria-label="Runs to learn from" value={runs} onChange={(e) => setRuns(e.target.value as typeof runs)} disabled={busy}>
                <option value="existing">Existing simulated runs</option>
                <option value="new">Simulate all runs again (slow)</option>
              </select>
              {busy && state.training.state !== 'comparing' ? (
                <button type="button" className="btn" onClick={() => void command({ action: 'stop' })}><Square size={13} /> Stop training</button>
              ) : (
                <button type="button" className="btn" disabled={busy} onClick={() => void command({ action: 'start', network, runs })}><GraduationCap size={14} /> Train</button>
              )}
            </div>
          )}
          <Progress training={state.training} />
          {info.candidate && (
            <>
              <h3>New network, {new Date(info.candidate.trained_at).toLocaleString()}</h3>
              <Comparison info={info.candidate} />
            </>
          )}
          {canOperate && (
            <div className="coil-actions">
              {info.candidate && <button type="button" className="btn" disabled={busy} onClick={() => void command({ action: 'use', network, candidate: info.candidate!.id })}><CheckCircle2 size={14} /> Put the new network into use</button>}
              {info.can_go_back && <button type="button" className="btn" disabled={busy} onClick={() => void command({ action: 'back', network })}><Undo2 size={14} /> Go back to the one before</button>}
            </div>
          )}
          <p className="muted">{state.about}</p>
        </>
      )}
    </aside>
  )
}
