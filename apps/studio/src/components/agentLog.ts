/** What services/agent reports; see AgentEvent there. */
export type AgentEvent =
  | { type: 'started' }
  | { type: 'text'; text: string }
  | { type: 'tool'; id: string; name: string; input: Record<string, unknown> | null; approval: boolean }
  | { type: 'tool_done'; id: string; outcome: 'done' | 'failed' | 'declined'; detail?: string }
  | { type: 'finished'; costUsd: number; stopped?: boolean; error?: string }

export type ToolState = 'waiting' | 'running' | 'done' | 'failed' | 'declined'

export type LogItem =
  | { kind: 'question' | 'answer' | 'note' | 'error'; text: string }
  | { kind: 'tool'; id: string; name: string; input: Record<string, unknown>; state: ToolState; detail?: string }

/** The chat after one more event. */
export function addEvent(log: LogItem[], event: AgentEvent): LogItem[] {
  switch (event.type) {
    case 'text': {
      const last = log.at(-1)
      return last?.kind === 'answer'
        ? [...log.slice(0, -1), { ...last, text: last.text + event.text }]
        : [...log, { kind: 'answer', text: event.text }]
    }
    case 'tool': {
      const { id, name, input, approval } = event
      return [...log, { kind: 'tool', id, name, input: input ?? {}, state: approval ? 'waiting' : 'running' }]
    }
    case 'tool_done':
      return log.map((item) =>
        item.kind === 'tool' && item.id === event.id
          ? { ...item, state: event.outcome, detail: event.detail }
          : item
      )
    case 'finished': {
      const next = log.slice()
      if (event.error) next.push({ kind: 'error', text: event.error })
      else if (event.stopped) next.push({ kind: 'note', text: 'Stopped.' })
      if (event.costUsd > 0) next.push({ kind: 'note', text: `Cost: ${formatCost(event.costUsd)}` })
      return next
    }
    default:
      return log
  }
}

export function formatCost(usd: number): string {
  const cents = usd * 100
  if (cents < 0.1) return 'less than 0.1 cents'
  return usd >= 1 ? `$${usd.toFixed(2)}` : `${cents.toFixed(1)} cents`
}

const TITLES: Record<string, string> = {
  list_worlds: 'List the worlds',
  get_world_summary: 'Read the layout',
  validate_world: 'Check the layout',
  get_sim_state: 'Read the mill',
  list_coils: 'Read the coil history',
  get_coil: 'Read a coil',
  viewer_set_camera: 'Move the camera',
  viewer_set_overlays: 'Change the view',
  viewer_capture_screenshot: 'Look at the 3D view',
  load_world: 'Open another world',
  set_sim_controls: 'Change the mill controls',
  inject_disturbance: 'Disturb the mill',
  select_sim_world: 'Switch the simulation',
}

export function toolTitle(name: string): string {
  const words = name.replace(/_/g, ' ')
  return TITLES[name] ?? words[0].toUpperCase() + words.slice(1)
}

/** The values the agent filled in, all of them, so an approval hides nothing. */
export function inputLines(input: Record<string, unknown>): [string, string][] {
  return Object.entries(input)
    .filter(([, value]) => value !== null && value !== undefined)
    .map(([key, value]) => [key, typeof value === 'string' ? value : JSON.stringify(value)])
}
