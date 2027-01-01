import { useEffect, useState } from 'react'
import { HMI_URL } from '../live/useSimulation'
import { toolTitle } from './agentLog'
import { askedLine, RESULT, type LoggedAction } from './actionLogText'

const EVERY_MS = 5000
const COUNT = 60

/** The permanent record of what agents and people changed, and the limits that hold for agents. Nothing here can be edited. */
export function ActionLog() {
  const [actions, setActions] = useState<LoggedAction[]>()
  const [intact, setIntact] = useState<{ ok: boolean; lines: number; first_bad_line?: number }>()
  const [limits, setLimits] = useState<string[]>([])
  const [who, setWho] = useState<'' | 'agent' | 'person'>('')
  const [error, setError] = useState('')
  const base = new URL(HMI_URL).origin

  useEffect(() => {
    let over = false
    const load = async () => {
      try {
        const res = await fetch(`${base}/api/action-log?count=${COUNT}${who && `&by=${who}`}`)
        if (!res.ok) throw new Error()
        const found = await res.json()
        if (over) return
        setActions(found.actions)
        setIntact(found.intact)
        setError('')
      } catch {
        if (!over) setError('The action log cannot be read. Is the simulation service running?')
      }
    }
    void load()
    const timer = window.setInterval(() => void load(), EVERY_MS)
    return () => {
      over = true
      window.clearInterval(timer)
    }
  }, [base, who])

  useEffect(() => {
    fetch(`${base}/api/agent-limits`)
      .then((res) => (res.ok ? res.json() : { limits: [] }))
      .then((found) => setLimits(found.limits))
      .catch(() => {}) // the line above already says so
  }, [base])

  return (
    <>
      {error && <p className="err">{error}</p>}
      {intact && !intact.ok && <p className="err">The record was changed from outside, at line {intact.first_bad_line} or before it.</p>}
      {limits.length > 0 && (
        <details>
          <summary>What an agent may never do in the data center</summary>
          <ul className="agent-limits">
            {limits.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </details>
      )}
      <div className="chip-grid" role="group" aria-label="Whose actions">
        {([['', 'All'], ['agent', 'Agent'], ['person', 'People']] as const).map(([id, name]) => (
          <button key={id} type="button" className={`chip ${who === id ? 'active' : ''}`} aria-pressed={who === id} onClick={() => setWho(id)}>
            {name}
          </button>
        ))}
      </div>
      {actions?.length === 0 && <p className="muted">Nothing was changed yet.</p>}
      <ul className="action-log">
        {actions?.map((a) => {
          const [text, tone] = RESULT[a.result]
          const detail = a.steps.at(-1)?.detail
          return (
            <li key={a.id} className={tone}>
              <p>
                <strong>{toolTitle(a.action)}</strong> <span className="action-result">{text}</span>
              </p>
              <p className="muted">
                {new Date(a.at).toLocaleString()}, {a.by === 'agent' ? (a.specialist ?? 'agent') : 'a person in the Studio'}
              </p>
              {a.asked && <p>{askedLine(a.asked)}</p>}
              {a.question && <p className="muted">Asked: {a.question}</p>}
              {detail && <p>{detail}</p>}
            </li>
          )
        })}
      </ul>
    </>
  )
}
