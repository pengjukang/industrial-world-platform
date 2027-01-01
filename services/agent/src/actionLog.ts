const SIM_URL = process.env.FORGEWORLD_SIM_URL || 'http://127.0.0.1:4200'
const TIMEOUT_MS = 5000

export interface ActionEntry {
  kind: 'proposed' | 'approved' | 'declined' | 'stopped' | 'done' | 'failed'
  action: string
  /** Joins the lines of one action; the first line has none. */
  id?: string
  asked?: unknown
  specialist?: string
  model?: string
  question?: string
  detail?: string
}

/** Adds a line to the permanent action log of the simulation service and gives the action's id. Throws when it was not kept. */
export async function writeActionLog(entry: ActionEntry): Promise<string> {
  const res = await fetch(`${SIM_URL}/api/action-log`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(entry),
    signal: AbortSignal.timeout(TIMEOUT_MS),
  })
  if (!res.ok) throw new Error(`The action log answered ${res.status}`)
  return ((await res.json()) as { id: string }).id
}
