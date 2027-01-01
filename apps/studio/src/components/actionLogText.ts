export type ActionKind = 'proposed' | 'approved' | 'declined' | 'stopped' | 'done' | 'failed' | 'refused' | 'command'

export interface LoggedAction {
  id: string
  at: string
  by: 'agent' | 'person'
  action: string
  asked?: Record<string, unknown> | string
  specialist?: string
  question?: string
  result: ActionKind
  steps: { at: string; kind: ActionKind; detail?: string }[]
}

/** How an action ended, and the color of its edge. */
export const RESULT: Record<ActionKind, [text: string, tone: 'ok' | 'warn' | 'err' | '']> = {
  proposed: ['not answered', 'warn'],
  approved: ['approved, no result', 'warn'],
  declined: ['declined', ''],
  stopped: ['stopped', ''],
  done: ['approved and done', 'ok'],
  failed: ['failed', 'err'],
  refused: ['refused by a limit', 'err'],
  command: ['done', 'ok'],
}

/** What was asked for, in one line: "reserve_pct 60, breakers hv_sst_1 off". */
export function askedLine(asked: Record<string, unknown> | string): string {
  if (typeof asked === 'string') return asked
  const say = (value: unknown): string =>
    typeof value === 'boolean'
      ? value ? 'on' : 'off'
      : value && typeof value === 'object'
        ? Object.entries(value).map(([k, v]) => `${k} ${say(v)}`).join(', ')
        : String(value)
  return Object.entries(asked)
    .filter(([, value]) => value !== null)
    .map(([key, value]) => `${key} ${say(value)}`)
    .join(', ')
}
