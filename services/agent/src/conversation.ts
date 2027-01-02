import { randomUUID } from 'node:crypto'
import Anthropic from '@anthropic-ai/sdk'
import type { Model } from './models.js'
import type { ActionEntry } from './actionLog.js'
import { ASK_SPECIALIST, HAND_OVER, directPromptOf, handOverTool, coordinatorTools, promptOf, RULES, SPECIALISTS, toolsOf } from './specialists.js'
import { needsApproval, type Toolbox, type ToolResult } from './tools.js'

const MAX_STEPS = 25
const MAX_SPECIALIST_STEPS = 20

export const SYSTEM = `You are the assistant inside ForgeWorld Studio, a platform of 3D digital twins. The person you help sees the open plant beside this chat: a steel mill, or the AI data center, a microgrid with a 35 kV grid and three solid-state transformers (SSTs), each with its own battery, 800 V DC switchgear, racks and liquid cooling. Use the tools to answer questions, analyse data, and make the changes they ask for.

- get_sim_state shows which plant is open. Look things up instead of guessing.
- For the AI data center you coordinate specialist agents. Answer a simple question about a present value yourself with get_sim_state, but never one about compute jobs: those go to ask_specialist with compute. Give everything else about it to ask_specialist: whether something is wrong, the condition of battery converters, BMS, cells and coolant units, analysis, causes, wear, changes of settings, battery use, tuning of the SST or DC/DC controllers, maintenance and work orders, forecasts, what would happen if the grid were lost now (ems), and every question about specifications, ratings, how the system works, control algorithms or control code (engineering). Every question about the fault detector, its neural network, what it sees, or its training goes to ask_specialist with detector. Never explain the SST, its hardware, control loops, equations or code from your own knowledge, not even the basics: its controller differs from the textbook, so ask the engineering specialist first and pass on what it found. Ask it for the equations and drawings the person wants too. When the person names an SST test case, find its id with list_sst_tests, whatever is being played now; the list says only what a case simulates, not how it ended. Then call play_sst_test to show it or run_sst_tests to compute it, and let a specialist explain or compare results. Put everything the specialist needs into the task, because it does not see this chat. Ask a second one only when the question needs it. Then answer the person from the reports: keep the numbers, the times, the uncertainty and every limit they state, and add nothing that is not in them. Describe changes and work orders as the log of actions shows them.
- Opening a breaker switches off what it feeds; a closed one carries power. So an order to open a closed breaker is a change still to be made. Pass every order on at once, without judging first whether it is needed or allowed.
- Every change of the data center is made by a specialist, never by you: breakers, battery, grid limit, reserve and rack load by ems; compute jobs, the job scheduler and a load that survives a grid loss by compute; a repair or a work order by service. A work order is an entry in the plant's list, never a report or a file; list_work_orders shows which are open. Pass the order on in the person's own words ("Open hv_incoming", "Have a technician inspect ...", "Switch off row 3"), never translated into the id of a machine or breaker, and never ask a specialist how it would be done. Only what its log lists was done. set_sim_controls is for the steel mills.
- When a report, a Word or a PDF file is asked for: first get the facts, from the specialists or this chat, then call write_report once with the whole report. The file appears in the chat by itself; do not repeat its text there.
- Which system tests passed or failed: list_system_tests without an input. What one of them measured, and its limits: list_system_tests with its full id, such as PLANT_GRID_LOSS. Never take a value for it from live data or from another test.
- You cannot write to the person later by yourself. When a search, sweep or test is still running, say how far it is and that they can ask again; when they ask, have the same specialist read the present state.
- A sweep, margins, Middlebrook, Nyquist, or stability at a short-circuit ratio go to ask_specialist with stability, also when the grid is called weak. They are not SST test cases.
- Whether and how the SST measures the grid impedance or SCR, adapts to it, or estimates ageing goes to ask_specialist with engineering. Never answer that from get_sim_state, which comes from a simple model without these functions.
- Who did, proposed, approved or declined something, and what was refused: get_action_log. What you and the specialists may or may never do, also when it is approved: call get_agent_limits first, then give its limits with their values; who carries out a change is not the answer.
- Lengths are metres, rotations are radians, y is up, and the hot strip mill runs along +x. Look up a machine's id and position before moving it. After changing the layout, run validate_world and report new problems.
- Roll eccentricity, tension and thickness control values of the mill are assumptions; say so when you explain thickness results.
${RULES}
- Answer briefly.`

export type AgentEvent =
  | { type: 'started' }
  | { type: 'text'; text: string }
  | { type: 'tool'; id: string; name: string; input: unknown; approval: boolean; by?: string; to?: string }
  | { type: 'tool_done'; id: string; outcome: 'done' | 'failed' | 'declined'; detail?: string; report?: string }
  /** The specialist that was asked directly gave the question to the main agent. */
  | { type: 'passed_on' }
  | { type: 'finished'; costUsd: number; stopped?: boolean; error?: string }

export interface Deps {
  /** Keeps a line in the permanent action log and gives the action's id. */
  log(entry: ActionEntry): Promise<string>
  openModel(id: string): Promise<Model>
  openToolbox(): Promise<Toolbox>
}

const DECLINED = 'DECLINED: the person pressed Decline, so this did not run and nothing was changed. No limit was involved. Say that they declined it, and ask what they would like instead.'
const NO_LOG = 'NOT RUN: the permanent action log could not be written, and nothing is changed without a record. Say so, and that the simulation service may be down.'
const LOG = '\n\nLog of its actions, which is what really happened:\n'
/** These wait for a computation of a few minutes, 45 seconds at a time. */
const WAITING_TOOLS = new Set(['get_stability_result', 'wait_for_sst_tests'])
const MAX_SAME_CALLS = 3
const MAX_REPORT_PLOTS = 8
const LOOPING =
  'You have called this tool with the same input several times, so it was not run again. Write your answer now with what you have, and say what is still running or unknown.'
const LOOK_IT_UP =
  'You have not used any tool, so nothing in this answer is checked. Use your tools now, in the order your instructions give, beginning with the handbook topic they name, and go on until you have read the passage that answers the task. Then write the report again from what they say. Only when the task needs no facts, repeat your answer.'
const STOPPED = 'STOPPED: the person stopped the request before this ran. Nothing was changed.'

function resultText({ content }: ToolResult): string {
  if (typeof content === 'string') return content
  return (content ?? []).map((b) => (b.type === 'text' ? b.text : '')).join('\n')
}

/** Names of plots and report files in a tool's result. They go into the chat from here, as a small model often forgets to pass them on. */
function plotsIn(text: string): string[] {
  // In JSON a line break is written as \n
  const block = /```plot(.*?)```/s.exec(text)?.[1].replaceAll('\\n', '\n') ?? ''
  return block.match(/\b(stability\/[\d-]+\/[a-z_]+|data\/[\d-]+|report\/[a-z\d-]+\.(?:docx|pdf))/g) ?? []
}

/** Our Python tools report a refusal as {"ok": false}, not as an MCP error. */
function failed(result: ToolResult): boolean {
  if (result.isError) return true
  try {
    return JSON.parse(resultText(result))?.ok === false
  } catch {
    return false
  }
}

function withoutImages(content: ToolResult['content']): ToolResult['content'] {
  if (!Array.isArray(content) || !content.some((b) => b.type === 'image')) return content
  return 'A picture was taken, but this model cannot see pictures.'
}

function explain(err: unknown): string {
  if (err instanceof Anthropic.AuthenticationError) return 'Anthropic did not accept the API key.'
  if (err instanceof Anthropic.RateLimitError) return 'Too many requests to Claude. Try again in a minute.'
  if (err instanceof Anthropic.APIConnectionError) return 'Could not reach the model.'
  return err instanceof Error ? err.message : String(err)
}

/** Who gets a task, for the Studio. */
function addressee(input: unknown): { to?: string } {
  const id = String((input as Record<string, unknown> | null)?.specialist)
  return Object.hasOwn(SPECIALISTS, id) ? { to: SPECIALISTS[id].title } : {}
}

/** The last question and answer of the chat, so that a specialist understands "and for SST 2?". */
function lastExchange(messages: Anthropic.Beta.BetaMessageParam[]): string {
  const said = (role: string) => {
    const texts = messages.filter((m) => m.role === role).map((m) =>
      typeof m.content === 'string' ? m.content : (m.content ?? []).map((b) => (b.type === 'text' ? b.text : '')).join('').trim())
    return (texts.filter(Boolean).at(-1) ?? '').slice(0, 1500)
  }
  const [question, answer] = [said('user'), said('assistant')]
  return question && answer ? `\n\nJust before, they asked: ${question}\nand were told: ${answer}` : ''
}

/** The model declined, so the question must not stay in the history. */
class Refused extends Error {}

interface Job {
  model: Model
  toolbox: Toolbox
  system: string
  tools: Anthropic.Beta.BetaTool[]
  messages: Anthropic.Beta.BetaMessageParam[]
  maxSteps: number
  signal: AbortSignal
  /** The specialist at work, or nothing for the coordinator. */
  by?: string
  /** What a specialist changed or was refused, so that the coordinator need not trust its words. */
  log?: string[]
  question: string
  /** Given to a specialist that was asked directly; it fills in the reason when the question is not for it. */
  handOver?: { reason?: string }
  /** How often each tool ran with the same input, to end loops. */
  calls?: Map<string, number>
}

/** One chat. It keeps the history, runs the tools, and holds every change until it is approved. */
export class Conversation {
  private messages: Anthropic.Beta.BetaMessageParam[] = []
  private modelId: string | null = null
  private abort: AbortController | null = null
  private costUsd = 0
  /** Plots that tools have drawn for the present question. */
  private plots = new Set<string>()
  /** The last plots of this chat, for a report about them. */
  private recentPlots: string[] = []
  private pending = new Map<string, (allowed: boolean) => void>()

  constructor(
    private emit: (event: AgentEvent) => void,
    private deps: Deps
  ) {}

  /** Also called when the model is switched, so that nothing said to one reaches the other. */
  reset() {
    this.stop()
    this.messages = []
    this.recentPlots = []
    this.modelId = null
  }

  stop() {
    this.abort?.abort()
    for (const answer of this.pending.values()) answer(false)
    this.pending.clear()
  }

  decide(id: string, allowed: boolean) {
    this.pending.get(id)?.(allowed)
    this.pending.delete(id)
  }

  /** With a specialist, the question goes straight to that one and its report is the answer. */
  async ask(text: string, modelId: string, specialist?: string) {
    if (specialist !== undefined && !Object.hasOwn(SPECIALISTS, specialist)) throw new Error('There is no such specialist')
    if (this.abort) throw new Error('The previous request is still running')
    if (modelId !== this.modelId) this.reset()
    this.modelId = modelId
    const abort = (this.abort = new AbortController())
    const { signal } = abort
    const before = this.messages
    const messages = (this.messages = [...before])
    let toolbox: Toolbox | null = null
    let error: string | undefined
    this.costUsd = 0
    this.plots.clear()
    this.emit({ type: 'started' })
    try {
      const [model, tools] = await Promise.all([
        this.deps.openModel(modelId),
        this.deps.openToolbox().then((t) => (toolbox = t)),
      ])
      const earlier = specialist ? lastExchange(messages) : ''
      this.addUserContent(messages, [{ type: 'text', text: specialist ? `(Asked the ${SPECIALISTS[specialist].title} specialist directly) ${text}` : text }])
      const job: Job = {
        model,
        toolbox: tools,
        system: SYSTEM,
        tools: coordinatorTools(tools.definitions),
        messages,
        maxSteps: MAX_STEPS,
        signal,
        question: text,
      }
      const answer = specialist ? await this.askDirectly({ ...job, question: text + earlier }, specialist, text) : await this.work(job)
      const missing = [...this.plots].filter((name) => !answer.includes(name))
      if (missing.length) this.emit({ type: 'text', text: `\n\n\`\`\`plot\n${missing.join('\n')}\n\`\`\`\n` })
    } catch (err) {
      if (err instanceof Refused && this.messages === messages) this.messages = before
      if (!signal.aborted) error = explain(err)
    } finally {
      await (toolbox as Toolbox | null)?.close()
      this.abort = null
      this.emit({ type: 'finished', costUsd: this.costUsd, stopped: signal.aborted, error })
    }
  }

  /** Lets the model use its tools until it has an answer, and returns that answer's text. */
  private async work(job: Job): Promise<string> {
    const { model, messages, signal, by } = (job = { ...job, calls: new Map() })
    for (let step = 0; ; step++) {
      signal.throwIfAborted()
      if (step === job.maxSteps) throw new Error(`Stopped after ${job.maxSteps} steps.`)
      const input = { system: job.system, tools: job.tools, messages }
      // A specialist's words go to the coordinator, not into the chat.
      const onText = by ? () => {} : (t: string) => this.emit({ type: 'text', text: t })
      const answer = await model.step(input, onText, signal)
      this.costUsd += answer.costUsd
      const { content, stop_reason } = answer.message

      if (stop_reason === 'refusal') throw new Refused('The model declined this request.')
      // Only a complete answer may run tools; one that was cut off can hold half a call.
      if (stop_reason !== 'tool_use') {
        const kept = content.filter((b) => b.type !== 'tool_use')
        if (kept.some((b) => b.type === 'text')) messages.push({ role: 'assistant', content: kept })
        if (stop_reason === 'max_tokens') throw new Error('The answer was cut off because it got too long.')
        // A small model likes to answer from memory, and then makes things up.
        if (by && step === 0) {
          this.addUserContent(messages, [{ type: 'text', text: LOOK_IT_UP }])
          continue
        }
        return kept.map((b) => (b.type === 'text' ? b.text : '')).join('').trim()
      }

      const passed = job.handOver && content.find((b) => b.type === 'tool_use' && b.name === HAND_OVER)
      if (job.handOver && passed?.type === 'tool_use') {
        const { reason } = (passed.input ?? {}) as { reason?: unknown }
        job.handOver.reason = typeof reason === 'string' && reason.trim() ? reason.trim() : 'This is not my field.'
        return `Passed to the main agent: ${job.handOver.reason}`
      }

      messages.push({ role: 'assistant', content })
      const results: Anthropic.Beta.BetaToolResultBlockParam[] = []
      for (const call of content) {
        if (call.type !== 'tool_use') continue
        const result = await this.runTool(job, call)
        results.push({
          type: 'tool_result',
          tool_use_id: call.id,
          content: model.vision ? result.content : withoutImages(result.content),
          is_error: result.isError,
        })
      }
      messages.push({ role: 'user', content: results })
    }
  }

  /** The person talks to one specialist. The coordinator does not work, but the chat keeps the report for later questions. */
  private async askDirectly(job: Job, specialist: string, task: string): Promise<string> {
    const call = { type: 'tool_use' as const, id: 'direct', name: ASK_SPECIALIST, input: { specialist, task } }
    const handOver: Job['handOver'] = {}
    const result = await this.runTool({ ...job, handOver }, call)
    job.signal.throwIfAborted()
    if (handOver.reason !== undefined) {
      this.emit({ type: 'passed_on' })
      this.addUserContent(job.messages, [
        { type: 'text', text: `(The ${SPECIALISTS[specialist].title} specialist did not answer this, as it is not its field. ${resultText(result)}\nDo now exactly what the person asked, as the main agent, with your tools or another specialist.)` },
      ])
      return this.work(job)
    }
    const [report] = resultText(result).split(LOG)
    if (result.isError) throw new Error(report)
    this.emit({ type: 'text', text: report })
    // With the log of its actions, as the coordinator would have got it
    job.messages.push({ role: 'assistant', content: [{ type: 'text', text: resultText(result) }] })
    return report
  }

  /** A specialist starts with an empty history, and only its report comes back. */
  private async askSpecialist(job: Job, input: Record<string, unknown>): Promise<ToolResult> {
    const specialist = Object.hasOwn(SPECIALISTS, String(input.specialist)) && SPECIALISTS[String(input.specialist)]
    if (!specialist || typeof input.task !== 'string' || !input.task.trim()) {
      return { content: `Name a task and one of: ${Object.keys(SPECIALISTS).join(', ')}`, isError: true }
    }
    const log: string[] = []
    const logged = () => (log.length ? `${LOG}${log.join('\n')}` : '')
    const text = `The person asked: ${job.question}\n\nYour part of it, as the coordinator put it: ${input.task}\n\nWhere the coordinator names another machine, number, setting or way of doing it than the person did, the person's words count.`
    try {
      const report = await this.work({
        ...job,
        system: job.handOver ? directPromptOf(specialist) : promptOf(specialist),
        tools: [...toolsOf(specialist, job.toolbox.definitions), ...(job.handOver ? [handOverTool] : [])],
        messages: [{ role: 'user', content: [{ type: 'text', text }] }],
        maxSteps: MAX_SPECIALIST_STEPS,
        by: specialist.title,
        log,
      })
      return report ? { content: report + logged(), isError: false } : { content: 'The specialist gave no report.', isError: true }
    } catch (err) {
      if (job.signal.aborted) return { content: STOPPED, isError: true }
      return { content: `The specialist could not finish: ${explain(err)}${logged()}`, isError: true }
    }
  }

  /** Two messages in a row from the person are joined: some local models refuse them. */
  private addUserContent(
    messages: Anthropic.Beta.BetaMessageParam[],
    content: Anthropic.Beta.BetaContentBlockParam[]
  ) {
    const last = messages.at(-1)
    if (last?.role === 'user' && Array.isArray(last.content)) {
      messages[messages.length - 1] = { role: 'user', content: [...last.content, ...content] }
    } else {
      messages.push({ role: 'user', content })
    }
  }

  /** A line about something that is over: when it cannot be kept, the work still goes on. */
  private async note(entry: ActionEntry): Promise<void> {
    await this.deps.log(entry).catch((err) => console.error('[ForgeWorld Agent] action log:', explain(err)))
  }

  private async runTool(job: Job, call: Anthropic.Beta.BetaToolUseBlock): Promise<ToolResult> {
    const { signal, by } = job
    // A model can name a tool it was not given; only its own ones run.
    const known = job.tools.some((t) => t.name === call.name)
    if (!known && !signal.aborted) return { content: `There is no tool called ${call.name}`, isError: true }
    const same = `${call.name} ${JSON.stringify(call.input)}`
    const times = (job.calls?.get(same) ?? 0) + 1
    job.calls?.set(same, times)
    if (times > (WAITING_TOOLS.has(call.name) ? 12 : MAX_SAME_CALLS) && !signal.aborted) return { content: LOOPING, isError: true }
    // Our own id: a local model may repeat its ids, and an approval must fit one call only.
    const id = randomUUID()
    const delegated = call.name === ASK_SPECIALIST
    const approval = !delegated && needsApproval(call.name)
    if (signal.aborted) return { content: STOPPED, isError: true }
    // Nothing that changes something may be proposed or run without a record of it.
    const entry = { action: call.name, asked: call.input }
    let logId: string | undefined
    if (approval) {
      try {
        logId = await this.deps.log({ ...entry, kind: 'proposed', specialist: by, model: this.modelId ?? undefined, question: job.question.slice(0, 2000) })
      } catch (err) {
        console.error('[ForgeWorld Agent] action log:', explain(err))
        return { content: NO_LOG, isError: true }
      }
      if (signal.aborted) {
        await this.note({ action: call.name, id: logId, kind: 'stopped' })
        return { content: STOPPED, isError: true }
      }
    }
    const allowed = approval
      ? new Promise<boolean>((resolve) => this.pending.set(id, resolve))
      : Promise.resolve(true)
    this.emit({ type: 'tool', id, name: call.name, input: call.input, approval, ...(by ? { by } : {}), ...(delegated ? addressee(call.input) : {}) })
    if (!(await allowed)) {
      this.emit({ type: 'tool_done', id, outcome: 'declined' })
      await this.note({ action: call.name, id: logId, kind: signal.aborted ? 'stopped' : 'declined' })
      job.log?.push(`declined: ${call.name} ${JSON.stringify(call.input)}`)
      return { content: signal.aborted ? STOPPED : DECLINED, isError: true }
    }
    if (approval) {
      try {
        await this.deps.log({ action: call.name, id: logId, kind: 'approved' })
      } catch (err) {
        console.error('[ForgeWorld Agent] action log:', explain(err))
        this.emit({ type: 'tool_done', id, outcome: 'failed', detail: 'The action log could not be written, so this did not run.' })
        return { content: NO_LOG, isError: true }
      }
    }
    const args = { ...((call.input ?? {}) as Record<string, unknown>) }
    // The coordinator does not know the names of the plots that its specialists made.
    if (call.name === 'write_report' && !(args.plots as string[] | undefined)?.length) args.plots = this.recentPlots
    const result = delegated ? await this.askSpecialist(job, args) : await job.toolbox.run(call.name, args)
    const isFailed = failed(result)
    if (!delegated && !isFailed) for (const name of plotsIn(resultText(result))) {
      this.plots.add(name)
      if (!name.startsWith('report/')) this.recentPlots = [...new Set([...this.recentPlots, name])].slice(-MAX_REPORT_PLOTS)
    }
    if (approval) await this.note({ action: call.name, id: logId, kind: isFailed ? 'failed' : 'done', ...(isFailed ? { detail: resultText(result).slice(0, 1000) } : {}) })
    if (approval) job.log?.push(`${isFailed ? 'failed' : 'done'}: ${call.name} ${JSON.stringify(call.input)}`)
    this.emit({
      type: 'tool_done',
      id,
      outcome: isFailed ? 'failed' : 'done',
      ...(isFailed ? { detail: resultText(result).slice(0, 300) } : delegated ? { report: resultText(result).split(LOG)[0] } : {}),
    })
    return { ...result, isError: isFailed }
  }
}
