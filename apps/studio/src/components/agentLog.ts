/** What services/agent reports; see AgentEvent there. */
export type AgentEvent =
  | { type: 'started' }
  | { type: 'text'; text: string }
  | { type: 'tool'; id: string; name: string; input: Record<string, unknown> | null; approval: boolean; by?: string; to?: string }
  | { type: 'tool_done'; id: string; outcome: 'done' | 'failed' | 'declined'; detail?: string; report?: string }
  | { type: 'passed_on' }
  | { type: 'finished'; costUsd: number; stopped?: boolean; error?: string }

export type ToolState = 'waiting' | 'running' | 'done' | 'failed' | 'declined'

export type LogItem =
  | {
      kind: 'question' | 'answer' | 'note' | 'error'
      text: string
      /** When it began, in ms. */
      at?: number
      /** The specialist that was asked directly. */
      to?: string
    }
  | {
      kind: 'tool'
      id: string
      name: string
      input: Record<string, unknown>
      state: ToolState
      detail?: string
      /** What a specialist agent reported. */
      report?: string
      /** The specialist agent that uses this tool; nothing for the coordinator. */
      by?: string
      /** The specialist agent that gets this task. */
      to?: string
      at?: number
      endedAt?: number
    }

/** The chat after one more event. */
export function addEvent(log: LogItem[], event: AgentEvent, now = Date.now()): LogItem[] {
  switch (event.type) {
    case 'text': {
      const last = log.at(-1)
      return last?.kind === 'answer'
        ? [...log.slice(0, -1), { ...last, text: last.text + event.text }]
        : [...log, { kind: 'answer', text: event.text, at: now }]
    }
    case 'tool': {
      const { id, name, input, approval, by, to } = event
      return [...log, { kind: 'tool', id, name, input: input ?? {}, state: approval ? 'waiting' : 'running', by, to, at: now }]
    }
    case 'tool_done':
      return log.map((item) =>
        item.kind === 'tool' && item.id === event.id
          ? { ...item, state: event.outcome, detail: event.detail, report: event.report, endedAt: now }
          : item
      )
    // From here on it is as if the main agent had been asked.
    case 'passed_on': {
      const at = log.findLastIndex((i) => i.kind === 'question')
      return log.map((item, i) => (i === at && item.kind === 'question' ? { ...item, to: undefined } : item))
    }
    case 'finished': {
      const next = log.slice()
      if (event.error) next.push({ kind: 'error', text: event.error, at: now })
      else if (event.stopped) next.push({ kind: 'note', text: 'Stopped.' })
      if (event.costUsd > 0) next.push({ kind: 'note', text: `Cost: ${formatCost(event.costUsd)}` })
      return next
    }
    default:
      return log
  }
}

const WAITING = new Set(['get_stability_result', 'wait_for_sst_tests'])

/** Whether the next step is the same waiting once more, so that one line is enough for both. */
export function waitsAgain(log: LogItem[], index: number): boolean {
  const [item, next] = [log[index], log[index + 1]]
  return item.kind === 'tool' && next?.kind === 'tool' && item.state === 'done' && WAITING.has(item.name) && next.name === item.name && next.by === item.by
}

/** An allowed change runs from now on; the service reports only when it is done. */
export function allowed(log: LogItem[], id: string): LogItem[] {
  return log.map((item) => (item.kind === 'tool' && item.id === id ? { ...item, state: 'running' } : item))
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
  get_sim_state: 'Read the live values',
  list_coils: 'Read the coil history',
  get_coil: 'Read a coil',
  viewer_set_camera: 'Move the camera',
  viewer_set_overlays: 'Change the view',
  viewer_capture_screenshot: 'Look at the 3D view',
  load_world: 'Open another world',
  set_sim_controls: 'Change the controls',
  set_microgrid_controls: 'Change the microgrid',
  inject_disturbance: 'Cause a fault or disturbance',
  select_sim_world: 'Switch the simulation',
  microgrid_handbook: 'Read the handbook',
  analyze_microgrid: 'Analyse the live microgrid',
  inspect_components: 'Inspect converters, BMS or coolant units',
  search_sst_library: 'Search the specifications and control code',
  read_sst_library: 'Read in the specifications and control code',
  trace_in_code: 'Trace a name through the control code',
  measure_microgrid: 'Measure the effect',
  analyze_signal: 'Analyse a signal',
  plot_data: 'Plot the data',
  detect_faults: 'Ask the fault detector',
  estimate_wear: 'Estimate the wear',
  estimate_parameters: 'Estimate plant parameters',
  compare_ems_options: 'Compare battery settings',
  write_report: 'Write a report',
  get_fault_detector: 'Read the fault detectors',
  train_fault_detector: 'Train a fault detector',
  search_sst_tuning: 'Search better controller gains',
  get_sst_tuning: 'Read the tuning result',
  run_stability_sweep: 'Sweep the frequencies at the 35 kV connection',
  get_stability_result: 'Read the stability margins',
  list_sst_tests: 'List the SST tests',
  list_system_tests: 'List the system tests',
  run_system_tests: 'Run system tests',
  play_system_test: 'Play a system test in 3D',
  run_sst_tests: 'Run SST tests and play them in 3D',
  wait_for_sst_tests: 'Wait for the SST tests',
  analyze_sst_test: 'Analyse an SST test',
  compare_sst_tests: 'Compare the SST tests',
  play_sst_test: 'Play an SST test in 3D',
  stop_sst_tests: 'Stop the SST tests',
  list_work_orders: 'Read the work orders',
  create_work_order: 'Write a work order',
  close_work_order: 'Close a work order',
}

export function toolTitle(name: string, to?: string): string {
  if (name === 'ask_specialist') return `${to ?? 'Specialist'} agent`
  const words = name.replace(/_/g, ' ')
  return TITLES[name] ?? words[0].toUpperCase() + words.slice(1)
}

/** The values the agent filled in, all of them, so an approval hides nothing. */
export function inputLines(input: Record<string, unknown>): [string, string][] {
  return Object.entries(input)
    .filter(([, value]) => value !== null && value !== undefined)
    .map(([key, value]) => [key, typeof value === 'string' ? value : JSON.stringify(value)])
}
