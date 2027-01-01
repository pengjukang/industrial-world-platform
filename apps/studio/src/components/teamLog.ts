import { toolTitle, waitsAgain, type LogItem, type ToolState } from './agentLog.ts'

/** A specialist agent, as services/agent describes it. */
export interface Member {
  id: string
  title: string
  about: string
  examples: string[]
  tools: string[]
}

export type Working = 'idle' | 'working' | 'waiting' | 'done' | 'failed'

export interface MemberState {
  state: Working
  /** What it is doing now. */
  doing?: string
  task?: string
  report?: string
  startedAt?: number
  endedAt?: number
}

export interface Message {
  from: string
  to: string
  text: string
  at?: number
  kind: 'message' | 'tool' | 'error'
  state?: ToolState
}

export const YOU = 'You'
export const MAIN = 'Main agent'

type Step = Extract<LogItem, { kind: 'tool' }>

const isOpen = (i: Step) => i.state === 'running' || i.state === 'waiting'

/** Who does what, from the chat alone. "Done" holds until the next question; the last report stays longer. */
export function memberState(log: LogItem[], title: string): MemberState {
  const from = log.findLastIndex((i) => i.kind === 'question')
  const index = log.findLastIndex((i) => i.kind === 'tool' && i.to === title)
  if (index < 0) return { state: 'idle' }
  const job = log[index] as Step
  const about = { task: taskOf(job), report: job.report ?? job.detail, startedAt: job.at, endedAt: job.endedAt }
  if (!isOpen(job)) return { ...about, state: index < from ? 'idle' : job.state === 'done' ? 'done' : 'failed' }
  const now = log.slice(index).findLast((i): i is Step => i.kind === 'tool' && i.by === title && isOpen(i))
  return { ...about, state: now?.state === 'waiting' ? 'waiting' : 'working', doing: now ? toolTitle(now.name) : 'Thinking' }
}

/** The main agent, and whom it waits for. It does not work when a specialist was asked directly. */
export function mainState(log: LogItem[], busy: boolean): MemberState {
  const from = log.findLastIndex((i) => i.kind === 'question')
  const question = log[from]
  if (!busy || (question?.kind === 'question' && question.to)) return { state: 'idle' }
  const steps = log.slice(from + 1).filter((i): i is Step => i.kind === 'tool' && !i.by && isOpen(i))
  const at = steps.at(-1)
  if (at?.state === 'waiting') return { state: 'waiting', doing: toolTitle(at.name) }
  return { state: 'working', doing: at?.to ? `Waits for ${at.to}` : at ? toolTitle(at.name) : 'Thinking' }
}

function taskOf(item: Step): string {
  return typeof item.input.task === 'string' ? item.input.task : ''
}

/** Everything that was passed on, in the order of time. Specialists never talk to each other. */
export function messages(log: LogItem[]): Message[] {
  const found: Message[] = []
  let asked: string | undefined
  for (const [index, item] of log.entries()) {
    if (waitsAgain(log, index)) continue
    if (item.kind === 'question') {
      asked = item.to
      found.push({ from: YOU, to: asked ?? MAIN, text: item.text, at: item.at, kind: 'message' })
    } else if (item.kind === 'answer') {
      if (item.text.trim()) found.push({ from: asked ?? MAIN, to: YOU, text: item.text, at: item.at, kind: 'message' })
    } else if (item.kind === 'error') {
      found.push({ from: asked ?? MAIN, to: YOU, text: item.text, at: item.at, kind: 'error' })
    } else if (item.kind === 'tool') {
      if (!item.to) {
        found.push({ from: item.by ?? MAIN, to: toolTitle(item.name), text: item.detail ?? '', at: item.at, kind: 'tool', state: item.state })
      } else if (!asked) {
        // Asked directly, the question and the answer already say the same.
        found.push({ from: MAIN, to: item.to, text: taskOf(item), at: item.at, kind: 'message' })
        const text = item.report ?? item.detail
        if (text) found.push({ from: item.to, to: MAIN, text, at: item.endedAt, kind: item.state === 'done' ? 'message' : 'error' })
      }
    }
  }
  // A report comes after the steps that led to it. Items without a time stay where they are.
  let last = 0
  const timed = found.map((message) => ({ message, at: (last = message.at ?? last) }))
  return timed.sort((a, b) => a.at - b.at).map((t) => t.message)
}

export function seconds(from?: number, to?: number): string {
  if (from === undefined || to === undefined) return ''
  const s = Math.max(0, Math.round((to - from) / 1000))
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`
}
