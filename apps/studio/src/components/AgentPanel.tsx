import { lazy, Suspense, useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { Ban, Check, Loader2, Plus, Send, Square, X, XCircle } from 'lucide-react'
import { serviceUrl } from '../live/access'
import { useSocket } from '../live/useSocket'
import { addEvent, allowed, inputLines, toolTitle, type LogItem, type ToolState } from './agentLog'

// With the formula fonts and the Markdown reader, loaded with the first answer.
const RichText = lazy(() => import('./RichText'))

const AGENT_URL = `${serviceUrl(import.meta.env.VITE_AGENT_URL ?? 'ws://127.0.0.1:4300').replace(/^http/, 'ws')}/ws/agent`
const MODEL_KEY = 'forgeworld.agentModel'
const MODELS_EVERY_MS = 5000
const MILL_EXAMPLES = [
  'What is the mill doing now?',
  'How good was the thickness of the last coils?',
  'Show me the finishing mill.',
]
const DATACENTER_EXAMPLES = [
  'Is anything abnormal in the microgrid?',
  'Run the DC short circuit at full load and explain it.',
  'How do the training swings wear the SiC modules?',
  'Plot grid, load and battery power of the last 5 minutes.',
  'Lower the grid peak with the battery.',
  'Why did the bus voltage dip in the deep sag test?',
  'What should maintenance look at this week?',
  'Can the SST controller gains be tuned better?',
  'How stable are the grid and the SSTs together? Show the plots.',
]

interface ModelInfo {
  id: string
  label: string
  local: boolean
  ready: boolean
  note: string
}

const STATE_TEXT: Record<ToolState, string> = {
  waiting: 'Waiting for you',
  running: 'Running',
  done: 'Done',
  failed: 'Failed',
  declined: 'Not done',
}

function StateIcon({ state }: { state: ToolState }) {
  if (state === 'running') return <Loader2 size={12} className="spin" aria-hidden />
  if (state === 'done') return <Check size={12} className="ok" aria-hidden />
  if (state === 'failed') return <XCircle size={12} className="err" aria-hidden />
  return <Ban size={12} aria-hidden />
}

function Answer({ text, finished }: { text: string; finished: boolean }) {
  return (
    <div className="agent-rich">
      <Suspense fallback={<p>{text}</p>}>
        <RichText text={text} finished={finished} />
      </Suspense>
    </div>
  )
}

function ToolStep({
  item,
  onDecide,
}: {
  item: Extract<LogItem, { kind: 'tool' }>
  onDecide: (allowed: boolean) => void
}) {
  const lines = inputLines(item.input)
  const values = lines.length > 0 && (
    <dl>
      {lines.map(([key, value]) => (
        <div key={key}>
          <dt>{key}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  )
  if (item.state === 'waiting') {
    return (
      <div className="agent-approval" role="group" aria-label={`Approve: ${toolTitle(item.name, item.input)}`}>
        {item.by && <span className="muted">{item.by} agent asks: </span>}
        <strong>{toolTitle(item.name, item.input)}?</strong>
        {values}
        <div className="agent-buttons">
          <button type="button" className="btn primary" onClick={() => onDecide(true)}>
            Allow
          </button>
          <button type="button" className="btn" onClick={() => onDecide(false)}>
            Decline
          </button>
        </div>
      </div>
    )
  }
  return (
    <details className={`agent-step ${item.by ? 'of-specialist' : ''}`}>
      <summary>
        <StateIcon state={item.state} /> {toolTitle(item.name, item.input)}
        <span className="muted">{STATE_TEXT[item.state]}</span>
      </summary>
      {values}
      {item.report && <Answer text={item.report} finished />}
      {item.detail && <p className="err">{item.detail}</p>}
    </details>
  )
}

/** Chat with an AI model that uses ForgeWorld's own agent tools. Changes wait for approval here. */
export function AgentPanel({
  hidden,
  datacenter,
  onClose,
}: {
  hidden: boolean
  /** Whether the AI data center is open, for questions that fit it. */
  datacenter: boolean
  onClose: () => void
}) {
  const [log, setLog] = useState<LogItem[]>([])
  const [busy, setBusy] = useState(false)
  const [text, setText] = useState('')
  const [models, setModels] = useState<ModelInfo[]>([])
  const [picked, setPicked] = useState(() => localStorage.getItem(MODEL_KEY))
  const logRef = useRef<HTMLDivElement>(null)
  const askedModel = useRef<string | null>(null)

  const { connected, send } = useSocket(AGENT_URL, (msg) => {
    if (msg.type === 'models') setModels(msg.models)
    else if (msg.type === 'error') setLog((prev) => [...prev, { kind: 'error', text: msg.message }])
    else {
      if (msg.type === 'started') setBusy(true)
      if (msg.type === 'finished') setBusy(false)
      setLog((prev) => addEvent(prev, msg))
    }
  })

  // The chat lives in the connection, so without it nothing can be continued or approved.
  const wasConnected = useRef(false)
  useEffect(() => {
    if (wasConnected.current && !connected) {
      setBusy(false)
      setModels([])
      setLog((prev) =>
        prev.length === 0
          ? prev
          : [
              ...prev.map((i) =>
                i.kind === 'tool' && (i.state === 'waiting' || i.state === 'running')
                  ? { ...i, state: 'failed' as const, detail: 'The connection was lost.' }
                  : i
              ),
              { kind: 'note', text: 'The connection was lost. Your next question starts a new conversation.' },
            ]
      )
    }
    wasConnected.current = connected
  }, [connected])

  // Loading a model in LM Studio or adding the key shows up without reopening the panel.
  useEffect(() => {
    if (!connected || hidden) return
    send({ type: 'models' })
    const timer = window.setInterval(() => send({ type: 'models' }), MODELS_EVERY_MS)
    return () => window.clearInterval(timer)
  }, [connected, hidden, send])

  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight })
  }, [log, busy, hidden])

  // Claude is used only when picked: when a local model goes away, plant data must not go out.
  const model =
    models.find((m) => m.id === picked) ?? models.find((m) => m.local && m.ready) ?? models[0]
  const waiting = log.some((i) => i.kind === 'tool' && i.state === 'waiting')
  const canSend = Boolean(connected && model?.ready && !busy)

  const reset = () => {
    send({ type: 'reset' })
    setLog([])
  }
  const pickModel = (id: string) => {
    localStorage.setItem(MODEL_KEY, id)
    setPicked(id)
    // The service does the same: nothing said to one model reaches another.
    reset()
  }
  const ask = (question: string) => {
    if (!canSend || !question.trim()) return
    if (send({ type: 'ask', text: question, model: model!.id })) {
      setBusy(true)
      const goesOn = askedModel.current === model!.id
      askedModel.current = model!.id
      setLog((prev) => [...(goesOn ? prev : []), { kind: 'question', text: question.trim() }])
      setText('')
    }
  }
  const submit = (e: FormEvent) => {
    e.preventDefault()
    ask(text)
  }
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault()
      ask(text)
    }
  }

  return (
    <aside className="side-panel agent-panel" aria-label="Agent" hidden={hidden}>
      <header>
        <h2>Agent</h2>
        <button type="button" className="btn" onClick={reset} disabled={busy || log.length === 0}>
          <Plus size={14} /> New
        </button>
        <button type="button" className="btn" onClick={onClose} aria-label="Close the agent">
          <X size={14} />
        </button>
      </header>
      {connected && model ? (
        <div className="agent-model">
          <select
            aria-label="Model"
            value={model.id}
            disabled={busy}
            onChange={(e) => pickModel(e.target.value)}
          >
            {models.map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}
              </option>
            ))}
          </select>
          <p className={model.ready ? 'muted' : 'warn-text'}>{model.note}</p>
        </div>
      ) : (
        <p className="warn-text">
          {connected ? 'Looking for models…' : 'The agent service is not running. It starts with npm start or npm run dev:agent.'}
        </p>
      )}
      <div className="agent-log scroller" ref={logRef} role="log">
        {log.length === 0 && (
          <div className="agent-empty">
            <p className="muted">
              Ask about the plant, or ask for a change. It waits for your approval before changing the layout or
              the plant.
            </p>
            {(datacenter ? DATACENTER_EXAMPLES : MILL_EXAMPLES).map((example) => (
              <button key={example} type="button" className="chip" disabled={!canSend} onClick={() => ask(example)}>
                {example}
              </button>
            ))}
          </div>
        )}
        {log.map((item, i) =>
          item.kind === 'tool' ? (
            <ToolStep
              key={i}
              item={item}
              onDecide={(yes) => {
                if (send({ type: 'decide', id: item.id, allowed: yes }) && yes) setLog((prev) => allowed(prev, item.id))
              }}
            />
          ) : item.kind === 'answer' ? (
            <div key={i} className="agent-answer">
              <Answer text={item.text} finished={!busy || i < log.length - 1} />
            </div>
          ) : (
            <p key={i} className={`agent-${item.kind}`}>
              {item.text}
            </p>
          )
        )}
        {busy && !waiting && (
          <p className="agent-note">
            <Loader2 size={12} className="spin" aria-hidden /> Working…
          </p>
        )}
      </div>
      <form onSubmit={submit}>
        <textarea
          className="scroller"
          aria-label="Your request"
          placeholder="Ask or request a change…"
          rows={3}
          maxLength={8000}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKeyDown}
        />
        {busy ? (
          <button type="button" className="btn" onClick={() => send({ type: 'stop' })}>
            <Square size={14} /> Stop
          </button>
        ) : (
          <button type="submit" className="btn primary" disabled={!canSend || !text.trim()}>
            <Send size={14} /> Send
          </button>
        )}
      </form>
    </aside>
  )
}
