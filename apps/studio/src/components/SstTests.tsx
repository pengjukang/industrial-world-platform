import { useCallback, useEffect, useRef, useState } from 'react'
import { CheckCircle2, Circle, Clock, Loader, Play, Radio, RotateCw, Square, X, XCircle } from 'lucide-react'
import { canOperate } from '../live/access'
import { SIGNALS, VIEWS, useSstColumns, useSstOverview, type SstCase } from '../live/sstTests'
import { useTelemetry } from '../live/telemetryStore'
import { LINK_RANGE_V, LINK_V, MODULE_COLORS, MODULES_PER_PHASE, moduleColor } from '../scene/moduleColors'
import { SstChart } from './SstChart'

function Result({ test }: { test: SstCase }) {
  const [Icon, name, kind] =
    test.status === 'computing'
      ? ([Loader, 'Computing', 'busy'] as const)
      : test.status === 'queued'
        ? ([Clock, 'Waiting', ''] as const)
        : test.status === 'failed'
          ? ([XCircle, 'Could not run', 'err'] as const)
          : test.passed === null
            ? ([Circle, 'Not run', ''] as const)
            : test.passed
              ? ([CheckCircle2, 'Passed', 'ok'] as const)
              : ([XCircle, 'Failed', 'err'] as const)
  return (
    <span className={`sst-result ${kind}`}>
      <Icon size={13} /> {name}
    </span>
  )
}

/** The 72 modules, as in the 3D view. */
function ModuleMap() {
  const test = useTelemetry((f) => f?.sst_test)
  if (!test?.link || !test.bypass) return null
  const { link, bypass } = test
  return (
    <div className="sst-modules">
      {['A', 'B', 'C'].map((phase, p) => (
        <div key={phase}>
          <span>{phase}</span>
          {Array.from({ length: MODULES_PER_PHASE }, (_, n) => {
            const i = p * MODULES_PER_PHASE + n
            const off = Boolean(bypass[i])
            return (
              <i
                key={n}
                style={{ background: moduleColor(link[i], off) }}
                title={`Phase ${phase}, module ${n + 1}: ${off ? 'bypassed' : `${link[i].toFixed(0)} V`}`}
              />
            )
          })}
        </div>
      ))}
      <p>
        Link voltage: <i style={{ background: MODULE_COLORS.low }} /> {LINK_V - LINK_RANGE_V} V{' '}
        <i style={{ background: MODULE_COLORS.normal }} /> {LINK_V} V <i style={{ background: MODULE_COLORS.high }} />{' '}
        {LINK_V + LINK_RANGE_V} V <i style={{ background: MODULE_COLORS.empty }} /> empty{' '}
        <i style={{ background: MODULE_COLORS.bypassed }} /> bypassed
      </p>
    </div>
  )
}

function Charts({ test, onSeek }: { test: SstCase; onSeek?: (t: number) => void }) {
  const box = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  const [chosen, setChosen] = useState('')
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)))
    observer.observe(box.current!)
    return () => observer.disconnect()
  }, [])
  const shown = chosen ? [chosen] : test.views
  const keys = [...new Set(shown.flatMap((v) => VIEWS[v].panels.flatMap((p) => p.keys)))].join()
  const data = useSstColumns(test.id, keys)
  const ready = data && data.cols.t?.length > 1 && keys.split(',').some((k) => data.cols[k])
  const groups = [...new Set(Object.values(VIEWS).map((v) => v.group))]
  return (
    <div ref={box}>
      <label className="sst-pick">
        Charts{' '}
        <select value={chosen} onChange={(e) => setChosen(e.target.value)}>
          <option value="">Chosen for this case</option>
          {groups.map((group) => (
            <optgroup key={group} label={group}>
              {Object.entries(VIEWS)
                .filter(([, v]) => v.group === group)
                .map(([id, v]) => (
                  <option key={id} value={id}>
                    {v.title}
                  </option>
                ))}
            </optgroup>
          ))}
        </select>
        <span className="muted">Time in ms{onSeek && '. Click a chart to go there'}</span>
      </label>
      {!ready && <p className="muted">{test.status === 'not run' ? 'Run this case to see its curves.' : 'No values yet.'}</p>}
      {ready &&
        width > 0 &&
        shown.map((v) => (
          <section key={v}>
            <h3>{VIEWS[v].title}</h3>
            {VIEWS[v].panels
              .filter((p) => p.keys.every((k) => SIGNALS[k] && data.cols[k]))
              .map((p) => (
                <SstChart key={p.title} panel={p} data={data} end={test.t_end} width={width} onSeek={onSeek} />
              ))}
          </section>
        ))}
    </div>
  )
}

/** The test cases of the SST dashboard: run them, see their results, and play them through the 3D view. */
export function SstTests({ send, onClose }: { send: (msg: unknown) => void; onClose: () => void }) {
  const { overview, error } = useSstOverview()
  const playing = useTelemetry((f) => f?.sst_test?.case ?? null)
  const progress = useTelemetry((f) => f?.sst_tests)
  const speed = useTelemetry((f) => f?.sst_test?.speed ?? null)
  const [picked, setPicked] = useState<string | null>(null)
  const [setSpeed, setSetSpeed] = useState(0.02)
  useEffect(() => {
    if (speed !== null) setSetSpeed(speed)
  }, [speed])
  // The charts go along with the 3D view until another case is picked, and stay when the live values return.
  const last = useRef<string | null>(null)
  useEffect(() => {
    const before = last.current
    if (playing) setPicked(null)
    else if (before) setPicked((p) => p ?? before)
    last.current = playing
  }, [playing])
  const command = (action: string, more = {}) => send({ type: 'sst_test', action, ...more })
  const seek = useCallback((t: number) => send({ type: 'sst_test', action: 'seek', t }), [send])

  const cases = overview?.cases ?? []
  const shown = cases.find((c) => c.id === (picked ?? playing)) ?? cases[0]
  const groups = [...new Set(cases.map((c) => c.group))]
  const busy = Boolean(progress && progress.done < progress.total)
  const results = cases.filter((c) => c.passed !== null)
  return (
    <aside className="side-panel coil-panel sst-panel scroller" aria-label="SST test cases">
      <header>
        <h2>SST test cases</h2>
        <button type="button" className="btn" onClick={onClose} aria-label="Close the SST test cases">
          <X size={14} />
        </button>
      </header>
      {error && <p className="err">Could not load the test cases: {error}</p>}
      {overview && shown && (
        <>
          <p className="muted">
            The {cases.length} cases of the SST dashboard, computed by its own model of a {overview.model.kv} kV,{' '}
            {overview.model.f} Hz, {overview.model.mw.toFixed(1)} MW transformer. The live data center is a separate 60 Hz, 9.7 MW
            model, and waits while a case is played.
          </p>
          <div className="coil-actions">
            {canOperate && (
              <>
                <button type="button" className="btn primary" disabled={busy} onClick={() => command('run')}>
                  <Play size={13} /> Run all {cases.length}
                </button>
                {busy && (
                  <button type="button" className="btn" onClick={() => command('stop')}>
                    <Square size={13} /> Stop computing
                  </button>
                )}
                {playing && (
                  <button type="button" className="btn" onClick={() => command('leave')}>
                    <Radio size={13} /> Back to live values
                  </button>
                )}
                <label>
                  Speed{' '}
                  <select
                    value={setSpeed}
                    onChange={(e) => {
                      setSetSpeed(Number(e.target.value))
                      command('speed', { speed: Number(e.target.value) })
                    }}
                  >
                    {overview.speeds.map((s) => (
                      <option key={s} value={s}>
                        1/{Math.round(1 / s)} of real
                      </option>
                    ))}
                  </select>
                </label>
              </>
            )}
            <strong className="sst-score">
              {busy
                ? `${progress!.done} of ${progress!.total} computed, ${progress!.passed} passed`
                : `${results.filter((c) => c.passed).length} of ${cases.length} passed`}
            </strong>
          </div>

          <section className="sst-shown">
            <div className="sst-head">
              <h3>{shown.title}</h3>
              <Result test={shown} />
            </div>
            <p>{shown.note}</p>
            {canOperate && (
              <div className="coil-actions">
                <button type="button" className="btn" onClick={() => command('run', { cases: [shown.id] })} disabled={busy}>
                  <RotateCw size={13} /> {shown.passed === null ? 'Run' : 'Run again'}
                </button>
                {shown.passed !== null && !busy && (
                  <button type="button" className="btn" onClick={() => command('play', { case: shown.id })}>
                    <Play size={13} /> {playing === shown.id ? 'Play from the start' : 'Play in 3D'}
                  </button>
                )}
              </div>
            )}
            {playing === shown.id && <ModuleMap />}
            {shown.check && (
              <ul className="sst-checks">
                {shown.check.map(([ok, text]) => (
                  <li key={text}>
                    {ok ? <CheckCircle2 size={13} className="ok" /> : <XCircle size={13} className="err" />} {text}
                  </li>
                ))}
              </ul>
            )}
            <Charts key={shown.id} test={shown} onSeek={canOperate && playing === shown.id ? seek : undefined} />
          </section>

          {groups.map((group) => (
            <section key={group}>
              <h3>{group}</h3>
              <ul className="sst-list">
                {cases
                  .filter((c) => c.group === group)
                  .map((c) => (
                    <li key={c.id}>
                      <button type="button" aria-current={c.id === shown.id} onClick={() => setPicked(c.id)}>
                        <span>{c.title}</span>
                        <Result test={c} />
                      </button>
                    </li>
                  ))}
              </ul>
            </section>
          ))}
        </>
      )}
    </aside>
  )
}
