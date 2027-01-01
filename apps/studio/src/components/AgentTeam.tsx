import { useEffect, useState, type ReactNode } from 'react'
import { ArrowRight, MessageSquare } from 'lucide-react'
import { toolTitle, type LogItem } from './agentLog'
import { MAIN, mainState, memberState, messages, seconds, type Member, type MemberState, type Message } from './teamLog'

const STATE_TEXT = { idle: 'Idle', working: 'Working', waiting: 'Waiting for you', done: 'Done', failed: 'Not finished' }

function status(s: MemberState, now: number): string {
  const time = s.state === 'idle' ? '' : seconds(s.startedAt, s.endedAt ?? now)
  return [STATE_TEXT[s.state], time].filter(Boolean).join(', ')
}

function MessageRow({ message, open, children }: { message: Message; open: boolean; children: ReactNode }) {
  const { from, to, at, kind, text, state } = message
  const line = (
    <>
      <time>{at ? new Date(at).toLocaleTimeString([], { hour12: false }) : ''}</time>
      <span>
        <strong>{from}</strong> <ArrowRight size={11} aria-label="to" /> {kind === 'tool' ? to : <strong>{to}</strong>}
        {kind === 'tool' && state !== 'done' && <em> {state === 'waiting' ? 'waits for you' : state === 'running' ? 'running' : state}</em>}
        {text && <span className="team-first">{text.replace(/```[\s\S]*?(```|$)/g, '[drawing]').replace(/[*#`|$]/g, '').slice(0, 140)}</span>}
      </span>
    </>
  )
  if (!text) return <div className="team-message of-tool">{line}</div>
  return (
    <details className={`team-message ${kind === 'tool' ? 'of-tool' : ''} ${kind === 'error' ? 'of-error' : ''}`} open={open}>
      <summary>{line}</summary>
      {children}
    </details>
  )
}

/** Who the specialists are, who works, and what they pass to each other, all from this chat. */
export function AgentTeam({
  team,
  log,
  busy,
  available,
  canSend,
  addressee,
  onAddress,
  onAsk,
  renderText,
}: {
  team: Member[]
  log: LogItem[]
  busy: boolean
  /** The specialists only know the AI data center. */
  available: boolean
  canSend: boolean
  addressee: string | null
  onAddress: (id: string | null) => void
  onAsk: (question: string, specialist: string) => void
  renderText: (text: string) => ReactNode
}) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (!busy) return
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [busy])

  const main = mainState(log, busy)
  const states = new Map(team.map((m) => [m.id, memberState(log, m.title)]))
  const passed = messages(log)
  const chosen = team.find((m) => m.id === addressee)
  const chosenState = chosen && states.get(chosen.id)

  return (
    <div className="team">
      {!available && <p className="warn-text">The specialists work on the AI data center. Open that world to use them.</p>}
      <div className="team-map">
        <div className={`team-tile main is-${main.state}`}>
          <strong>{MAIN}</strong>
          <span>{main.doing ?? 'Passes your question to the right specialist'}</span>
        </div>
        {team.map((m) => {
          const s = states.get(m.id)!
          return (
            <button
              key={m.id}
              type="button"
              className={`team-tile is-${s.state}`}
              aria-pressed={m.id === addressee}
              onClick={() => onAddress(m.id === addressee ? null : m.id)}
            >
              <strong>{m.title}</strong>
              <span>{status(s, now)}</span>
              {s.doing && <span className="team-doing">{s.doing}</span>}
            </button>
          )
        })}
      </div>
      {chosen && chosenState ? (
        <section className="team-card" aria-label={chosen.title}>
          <h3>{chosen.title}</h3>
          <p>{chosen.about}</p>
          <p className="muted">Ask it directly below, or try:</p>
          {chosen.examples.map((example) => (
            <button key={example} type="button" className="chip" disabled={!canSend || !available} onClick={() => onAsk(example, chosen.id)}>
              {example}
            </button>
          ))}
          <details>
            <summary>What it can use ({chosen.tools.length})</summary>
            <p className="muted">{chosen.tools.map((t) => toolTitle(t)).join(' · ')}</p>
          </details>
          {chosenState.report && (
            <details>
              <summary>Its last report</summary>
              {renderText(chosenState.report)}
            </details>
          )}
        </section>
      ) : (
        <p className="muted">
          Choose a specialist to see what it does or to ask it directly. They share one model, so they work one after the other, and they
          report to the main agent, not to each other.
        </p>
      )}
      <h3>
        <MessageSquare size={13} aria-hidden /> Messages in this chat
      </h3>
      {passed.length === 0 && <p className="muted">None yet. Ask something, and watch who does what.</p>}
      {passed.map((m, i) => (
        <MessageRow key={i} message={m} open={!busy && i === passed.length - 1}>
          {renderText(m.text)}
        </MessageRow>
      ))}
    </div>
  )
}
