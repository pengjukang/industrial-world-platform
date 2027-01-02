import assert from 'node:assert/strict'
import fs from 'node:fs'
import http from 'node:http'
import type { AddressInfo } from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { after, test } from 'node:test'
import Anthropic from '@anthropic-ai/sdk'
import { Conversation, SYSTEM, type AgentEvent, type Deps } from './conversation.js'
import { claudeModel, estimateTokens, localModel, type Model, type StepInput } from './models.js'
import { Spend, messageCost } from './spend.js'
import { coordinatorTools, SPECIALISTS } from './specialists.js'
import { needsApproval, openToolbox, type ToolResult } from './tools.js'

const root = fs.mkdtempSync(path.join(os.tmpdir(), 'forgeworld-agent-'))
after(() => fs.rmSync(root, { recursive: true, force: true }))

const usage = { input_tokens: 1000, output_tokens: 100 }
const message = (stop_reason: string, ...content: unknown[]) =>
  ({ role: 'assistant', model: 'claude-opus-5-6', stop_reason, content, usage }) as any
const text = (t: string) => ({ type: 'text', text: t })
const call = (name: string, input = {}, id = 'same_id') => ({ type: 'tool_use', id, name, input })
const tick = () => new Promise((resolve) => setTimeout(resolve, 5))

const TOOLS = ['get_sim_state', 'move_equipment', 'reset_simulation', 'viewer_capture_screenshot', 'analyze_microgrid', 'set_microgrid_controls', 'microgrid_handbook', 'plot_data', 'write_report']

/** A chat with a scripted model and tools that only record what ran. */
function chat(answers: any[], { vision = true, result = '{"ok":true}' as ToolResult['content'], noLog = false } = {}) {
  const events: AgentEvent[] = []
  const seen: StepInput['messages'][] = []
  const given: StepInput[] = []
  const ran: unknown[] = []
  let closed = 0
  const model: Model = {
    vision,
    async step(step, _onText, signal) {
      given.push(step)
      seen.push(structuredClone(step.messages))
      const next = answers.shift()
      if (next instanceof Error) throw next
      if (next === 'hang') {
        await new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason)))
      }
      return { message: next, costUsd: 0.01 }
    },
  }
  const log: any[] = []
  const deps: Deps = {
    log: async (entry) => {
      if (noLog) throw new Error('no log')
      log.push(entry)
      return entry.id ?? 'a1'
    },
    openModel: async () => model,
    openToolbox: async () => ({
      definitions: TOOLS.map((name) => ({ name, description: '', input_schema: { type: 'object' } })),
      run: async (name, input) => {
        ran.push([name, input])
        return { content: result, isError: false }
      },
      close: async () => void closed++,
    }),
  }
  const conversation = new Conversation((e) => events.push(e), deps)
  const request = () => events.filter((e) => e.type === 'tool').at(-1) as any
  return { log, conversation, events, seen, given, ran, request, closed: () => closed }
}

test('every tool that can change something needs approval', async () => {
  const toolbox = await openToolbox()
  try {
    const free = toolbox.definitions.map((t) => t.name).filter((n) => !needsApproval(n))
    assert.deepEqual(free.sort(), [
      'analyze_microgrid', 'analyze_signal', 'analyze_sst_test', 'compare_ems_options', 'compare_sst_tests', 'detect_faults',
      'estimate_parameters', 'estimate_wear', 'get_action_log', 'get_agent_limits', 'get_coil', 'get_fault_detector', 'get_jobs', 'get_sim_state', 'get_sst_tuning', 'get_stability_result', 'get_world_summary',
      'inspect_components', 'list_coils', 'list_sst_tests', 'list_system_tests', 'list_work_orders', 'list_worlds', 'measure_microgrid', 'microgrid_handbook',
      'plot_data', 'read_sst_library', 'search_sst_library', 'trace_in_code', 'validate_world', 'viewer_capture_screenshot', 'viewer_set_camera', 'viewer_set_overlays', 'wait_for_sst_tests', 'write_report',
    ])
    assert.equal(toolbox.definitions.length, 62)
    const names = new Set(toolbox.definitions.map((t) => t.name))
    for (const [id, { tools }] of Object.entries(SPECIALISTS)) {
      assert.deepEqual(tools.filter((t) => !names.has(t)), [], `${id} has tools that do not exist`)
    }
    // With its tools, each agent must leave most of a small model's memory free.
    assert.ok(estimateTokens({ system: SYSTEM, tools: coordinatorTools(toolbox.definitions), messages: [] }) < 11_000)
    for (const { input_schema } of toolbox.definitions) {
      assert.ok(!Object.values(input_schema).includes(null)) // LM Studio refuses those
    }
    assert.equal((await toolbox.run('no_such_tool', {})).isError, true)
    assert.equal((await toolbox.run('move_equipment', { id: 5 })).isError, true)
  } finally {
    await toolbox.close()
  }
})

test('a change runs only after it is allowed, and reading runs at once', async () => {
  const c = chat([
    message('tool_use', call('get_sim_state'), call('move_equipment', { id: 'a', x: 1 })),
    message('end_turn', text('Moved.')),
  ])
  const done = c.conversation.ask('move a', 'claude')
  await tick()
  assert.deepEqual(c.ran, [['get_sim_state', {}]])
  c.conversation.decide('same_id', true) // the model's own id is not an approval
  await tick()
  assert.equal(c.ran.length, 1)
  c.conversation.decide(c.request().id, true)
  await done
  assert.deepEqual(c.ran[1], ['move_equipment', { id: 'a', x: 1 }])
  assert.deepEqual(c.events.at(-1), { type: 'finished', costUsd: 0.02, stopped: false, error: undefined })
  assert.equal(c.closed(), 1)
})

test('a declined change does not run, and the model is told', async () => {
  const c = chat([message('tool_use', call('reset_simulation')), message('end_turn', text('OK.'))])
  const done = c.conversation.ask('reset', 'claude')
  await tick()
  c.conversation.decide(c.request().id, false)
  await done
  assert.deepEqual(c.ran, [])
  const [result] = c.seen[1].at(-1)!.content as any[]
  assert.equal(result.is_error, true)
  assert.match(result.content, /^DECLINED/)
})

test('every change is recorded from the proposal to the end, and reading is not', async () => {
  const c = chat([
    message('tool_use', call('get_sim_state'), call('reset_simulation')),
    message('tool_use', call('move_equipment', { id: 'a' })),
    message('end_turn', text('Done.')),
  ])
  const done = c.conversation.ask('reset and move', 'claude')
  await tick()
  c.conversation.decide(c.request().id, false)
  await tick()
  c.conversation.decide(c.request().id, true)
  await done
  assert.deepEqual(c.log.map((e) => [e.kind, e.action]), [
    ['proposed', 'reset_simulation'], ['declined', 'reset_simulation'],
    ['proposed', 'move_equipment'], ['approved', 'move_equipment'], ['done', 'move_equipment'],
  ])
  assert.equal(c.log[0].question, 'reset and move')
  assert.equal(c.log[3].id, 'a1')
})

test('without the record nothing is changed, but reading still works', async () => {
  const c = chat([message('tool_use', call('get_sim_state'), call('reset_simulation')), message('end_turn', text('It was not recorded.'))], { noLog: true })
  await c.conversation.ask('reset', 'claude')
  assert.deepEqual(c.ran.map((r: any) => r[0]), ['get_sim_state'])
  assert.match(JSON.stringify(c.seen[1].at(-1)), /NOT RUN/)
})

test('stopping declines what waits, runs nothing more, and the chat can go on', async () => {
  const c = chat([
    message('tool_use', call('reset_simulation', {}, 'one'), call('get_sim_state', {}, 'two')),
    message('end_turn', text('Hello.')),
  ])
  const done = c.conversation.ask('reset', 'claude')
  await tick()
  c.conversation.stop()
  await done
  assert.deepEqual(c.ran, [])
  assert.equal((c.events.at(-1) as any).stopped, true)

  await c.conversation.ask('hello', 'claude')
  const sent = c.seen[1]
  assert.deepEqual(sent.map((m) => m.role), ['user', 'assistant', 'user'])
  // Every tool call has its result, followed by the new question.
  assert.deepEqual((sent[2].content as any[]).map((b) => b.tool_use_id ?? b.text), ['one', 'two', 'hello'])
})

test('a running answer can be stopped', async () => {
  const c = chat(['hang'])
  const done = c.conversation.ask('hi', 'claude')
  await tick()
  await assert.rejects(c.conversation.ask('again', 'claude'), /still running/)
  c.conversation.stop()
  await done
  assert.equal((c.events.at(-1) as any).stopped, true)
})

test('tool calls of an answer that was cut off do not run', async () => {
  const c = chat([message('max_tokens', call('get_sim_state'))])
  await c.conversation.ask('hi', 'claude')
  assert.deepEqual(c.ran, [])
  assert.match((c.events.at(-1) as any).error, /cut off/)
})

test('switching the model starts a new conversation', async () => {
  const c = chat([message('end_turn', text('1')), message('end_turn', text('2')), message('end_turn', text('3'))])
  await c.conversation.ask('secret plant data', 'lmstudio:x')
  await c.conversation.ask('more', 'lmstudio:x')
  assert.equal(c.seen[1].length, 3)
  await c.conversation.ask('hello', 'claude')
  assert.doesNotMatch(JSON.stringify(c.seen[2]), /secret/)
})

test('a request the model refuses is forgotten', async () => {
  const c = chat([message('refusal'), message('end_turn', text('Hi'))])
  await c.conversation.ask('bad', 'claude')
  assert.match((c.events.at(-1) as any).error, /declined/)
  await c.conversation.ask('good', 'claude')
  assert.deepEqual(c.seen[1], [{ role: 'user', content: [text('good')] }])
})

test('a tool that reports {"ok": false} counts as failed', async () => {
  const c = chat([message('tool_use', call('get_sim_state')), message('end_turn', text('Off.'))], {
    result: '{"ok": false, "error": "not running"}',
  })
  await c.conversation.ask('state?', 'claude')
  assert.equal((c.events.find((e) => e.type === 'tool_done') as any).outcome, 'failed')
  assert.equal((c.seen[1].at(-1)!.content as any[])[0].is_error, true)
})

test('a model without vision gets no pictures', async () => {
  const picture = [{ type: 'image', source: { type: 'base64', media_type: 'image/png', data: 'AAAA' } }]
  const c = chat([message('tool_use', call('viewer_capture_screenshot')), message('end_turn', text('OK'))], {
    vision: false,
    result: picture as any,
  })
  await c.conversation.ask('look', 'lmstudio:x')
  assert.doesNotMatch(JSON.stringify(c.seen[1]), /AAAA/)
})

test('a specialist works on its own, and only its report comes back', async () => {
  const c = chat([
    message('tool_use', call('ask_specialist', { specialist: 'ems', task: 'Lower the peak' })),
    message('tool_use', call('analyze_microgrid'), call('move_equipment')),
    message('tool_use', call('set_microgrid_controls', { ems_mode: 'limit_grid' })),
    message('end_turn', text('Peak is 8 MW now.')),
    message('end_turn', text('Done.')),
  ])
  const done = c.conversation.ask('less peak please', 'claude')
  await tick()
  // Its tools are its own, and its changes wait like any other.
  assert.deepEqual(c.ran, [['analyze_microgrid', {}]])
  assert.equal(c.request().by, 'Energy management')
  assert.equal(c.request().approval, true)
  c.conversation.decide(c.request().id, true)
  await done
  assert.equal(c.ran.length, 2)
  assert.deepEqual(c.given[1].tools.map((t) => t.name).sort(), ['analyze_microgrid', 'get_sim_state', 'microgrid_handbook', 'plot_data', 'set_microgrid_controls'])
  assert.match(JSON.stringify(c.seen[1]), /person asked: less peak please.*coordinator put it: Lower the peak/)
  const last = c.seen.at(-1)!
  assert.equal(last.length, 3)
  assert.match((last[2].content as any[])[0].content, /^Peak is 8 MW now\.\n\nLog .*\ndone: set_microgrid_controls \{"ems_mode":"limit_grid"\}$/s)
  assert.ok(c.events.some((e) => e.type === 'tool_done' && e.report === 'Peak is 8 MW now.'))
  assert.equal((c.events.at(-1) as any).costUsd, 0.05)
})

test('a specialist can be asked directly, and the coordinator remembers it', async () => {
  const c = chat([
    message('end_turn', text('The bus is at 800 V.')),
    message('tool_use', call('analyze_microgrid')),
    message('end_turn', text('SST 2 is fine.')),
    message('end_turn', text('As said, fine.')),
  ])
  await c.conversation.ask('how is the bus?', 'claude')
  await c.conversation.ask('and SST 2?', 'claude', 'monitoring')
  // Only the specialist worked, it knows what was said before, and its report is the answer.
  assert.equal(c.given.length, 3)
  assert.match(JSON.stringify(c.seen[1]), /and SST 2\?.*how is the bus.*800 V/)
  const tools = c.events.filter((e) => e.type === 'tool') as any[]
  assert.deepEqual(tools.map((e) => [e.name, e.to, e.by]), [
    ['ask_specialist', 'Condition monitoring', undefined],
    ['analyze_microgrid', undefined, 'Condition monitoring'],
  ])
  assert.equal((c.events.filter((e) => e.type === 'text').at(-1) as any)?.text, 'SST 2 is fine.')
  await c.conversation.ask('sure?', 'claude')
  assert.deepEqual(c.seen[3].map((m) => m.role), ['user', 'assistant', 'user', 'assistant', 'user'])
  assert.match(JSON.stringify(c.seen[3]), /Condition monitoring specialist directly.*SST 2 is fine/)
  await assert.rejects(c.conversation.ask('x', 'claude', 'constructor'), /no such specialist/)
})

test('a specialist asked directly passes on what is not its field', async () => {
  const c = chat([
    message('tool_use', call('pass_to_main_agent', { reason: 'A short circuit is a test case.' })),
    message('tool_use', call('ask_specialist', { specialist: 'rca', task: 'Run and explain DC_SHORT_FULL' })),
    message('tool_use', call('analyze_microgrid')),
    message('end_turn', text('The fuse cleared it.')),
    message('end_turn', text('The fuse cleared the short circuit.')),
  ])
  await c.conversation.ask('run the DC short circuit at full load and explain it', 'claude', 'stability')
  assert.deepEqual(c.ran.map((r: any) => r[0]), ['analyze_microgrid'])
  assert.equal(c.events.filter((e) => e.type === 'passed_on').length, 1)
  const tools = c.events.filter((e) => e.type === 'tool') as any[]
  assert.deepEqual(tools.map((e) => [e.name, e.to]), [['ask_specialist', 'Stability'], ['ask_specialist', 'Root cause analysis'], ['analyze_microgrid', undefined]])
  assert.match(JSON.stringify(c.seen[1]), /did not answer this.*A short circuit is a test case/)
  assert.equal(c.events.some((e) => e.type === 'text'), false) // the hand-over itself is not an answer
  // Only one that was asked directly can pass a question on.
  assert.equal((c.events.at(-1) as any).error, undefined)
  const other = chat([
    message('tool_use', call('ask_specialist', { specialist: 'rca', task: 'x' })),
    message('tool_use', call('pass_to_main_agent', { reason: 'no' })),
    message('end_turn', text('Done.')),
    message('end_turn', text('Done.')),
  ])
  await other.conversation.ask('why?', 'claude')
  assert.equal(other.events.some((e) => e.type === 'passed_on'), false)
})

test('a model that repeats itself is stopped', async () => {
  const again = () => message('tool_use', call('get_sim_state'))
  const c = chat([again(), again(), again(), again(), message('end_turn', text('It still runs.'))])
  await c.conversation.ask('ready?', 'claude')
  assert.equal(c.ran.length, 3)
  assert.match(JSON.stringify(c.seen.at(-1)!.at(-1)), /same input several times/)
  assert.equal((c.events.at(-1) as any).error, undefined)
})

test('a specialist that looked nothing up is sent back once', async () => {
  const c = chat([
    message('end_turn', text('From memory.')),
    message('tool_use', call('microgrid_handbook')),
    message('end_turn', text('From the handbook.')),
  ])
  await c.conversation.ask('how does it work?', 'claude', 'ems')
  assert.equal(c.ran.length, 1)
  assert.match(JSON.stringify(c.seen[1].at(-1)), /not used any tool/)
  assert.deepEqual(c.events.filter((e) => e.type === 'text').map((e: any) => e.text), ['From the handbook.'])
})

test('a specialist that fails when asked directly is shown as an error', async () => {
  const c = chat([new Error('no model')])
  await c.conversation.ask('x', 'claude', 'ems')
  assert.match((c.events.at(-1) as any).error, /could not finish: no model/)
})

test('plots of a tool reach the chat even when the model forgets them', async () => {
  const result = JSON.stringify({ ok: true, plots_shown: 'Shown:\n```plot\ndata/20270101-140000-1\n```' })
  const plotted = (answer: string) =>
    chat([message('tool_use', call('plot_data')), message('end_turn', text(answer))], { result })
  const c = plotted('Here it is.')
  await c.conversation.ask('plot the power', 'claude')
  const shown = c.events.filter((e) => e.type === 'text').map((e: any) => e.text).join('')
  assert.match(shown, /```plot\ndata\/20270101-140000-1\n```/)
  const twice = plotted('```plot\ndata/20270101-140000-1\n```')
  await twice.conversation.ask('plot the power', 'claude')
  assert.ok(!twice.events.some((e) => e.type === 'text' && e.text.includes('```plot')))
})

test('a report gets the plots of the chat, and its file appears in the chat', async () => {
  const c = chat(
    [
      message('tool_use', call('plot_data')),
      message('tool_use', call('write_report', { title: 'Power', text: 'All well.' })),
      message('end_turn', text('The report is ready.')),
    ],
    { result: JSON.stringify({ ok: true, plots_shown: '```plot\ndata/20270101-140000-1\nreport/20270101-140000-power.pdf\n```' }) }
  )
  await c.conversation.ask('write a report', 'claude')
  assert.deepEqual(c.ran[1], ['write_report', { title: 'Power', text: 'All well.', plots: ['data/20270101-140000-1'] }])
  const shown = c.events.filter((e) => e.type === 'text').map((e: any) => e.text).join('')
  assert.match(shown, /report\/20270101-140000-power\.pdf/)
})

test('a specialist that fails or does not exist is reported to the coordinator', async () => {
  const c = chat([
    message('tool_use', call('ask_specialist', { specialist: 'constructor', task: 'x' })),
    message('tool_use', call('ask_specialist', { specialist: 'rca', task: 'x' })),
    message('refusal'),
    message('end_turn', text('It could not be found out.')),
  ])
  await c.conversation.ask('why?', 'claude')
  const results = c.seen.at(-1)!.flatMap((m) => m.content as any[]).filter((b) => b.type === 'tool_result')
  assert.deepEqual(results.map((r) => r.is_error), [true, true])
  assert.match(results[1].content, /declined/)
  assert.equal((c.events.at(-1) as any).error, undefined)
})

test('cost follows the price list, also when another model answers after a refusal', () => {
  const million = { input_tokens: 1e6, output_tokens: 1e6, cache_read_input_tokens: 1e6, cache_creation_input_tokens: 1e6 }
  assert.equal(messageCost({ model: 'claude-opus-5-6', usage: million as any }), 4 + 20 + 0.2 + 5)
  const iterations = [
    { type: 'message', model: 'claude-opus-5-6', input_tokens: 1e6, output_tokens: 0 },
    { type: 'fallback_message', model: 'claude-other', input_tokens: 1e6, output_tokens: 0 },
  ]
  assert.equal(messageCost({ model: 'claude-other', usage: { ...million, iterations } as any }), 4 + 10)
})

test('the daily limit survives a restart, ends with the day, and fails closed', () => {
  const file = path.join(root, 'limit', 'spend.json')
  let day = '2026-12-31'
  new Spend(file, 2, () => day).add(1.5)
  const spend = new Spend(file, 2, () => day)
  spend.assertAllowed()
  spend.add(0.6)
  assert.throws(() => spend.assertAllowed(), /limit of \$2\.00/)
  day = '2027-01-01'
  spend.assertAllowed()
  fs.writeFileSync(file, '{}')
  assert.throws(() => spend.assertAllowed(), /damaged/)
})

/** Answers like the Messages API, and records what it was sent. */
async function fakeApi(hang = false) {
  const requests: { headers: http.IncomingHttpHeaders; body: any }[] = []
  const server = http.createServer(async (req, res) => {
    let body = ''
    for await (const chunk of req) body += chunk
    requests.push({ headers: req.headers, body: JSON.parse(body) })
    const send = (data: any) => res.write(`event: ${data.type}\ndata: ${JSON.stringify(data)}\n\n`)
    res.writeHead(200, { 'Content-Type': 'text/event-stream' })
    send({ type: 'message_start', message: { ...message(''), id: 'm', type: 'message', stop_reason: null, content: [], usage: { input_tokens: 1000, output_tokens: 1 } } })
    send({ type: 'content_block_start', index: 0, content_block: { type: 'text', text: '' } })
    send({ type: 'content_block_delta', index: 0, delta: { type: 'text_delta', text: 'Hello' } })
    if (hang) return
    send({ type: 'content_block_stop', index: 0 })
    send({ type: 'message_delta', delta: { stop_reason: 'end_turn' }, usage: { output_tokens: 100 } })
    send({ type: 'message_stop' })
    res.end()
  })
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve))
  after(() => (server.closeAllConnections(), server.close()))
  const baseURL = `http://127.0.0.1:${(server.address() as AddressInfo).port}`
  return { requests, client: new Anthropic({ baseURL, apiKey: 'test', authToken: null, maxRetries: 0 }) }
}

const input: StepInput = { system: 'S', tools: [], messages: [{ role: 'user', content: 'hi' }] }

test('Claude is asked with a fallback, and stops at the daily limit', async () => {
  const api = await fakeApi()
  const spend = new Spend(path.join(root, 'claude.json'), 0.005)
  const model = claudeModel(api.client, spend)
  let shown = ''
  const { costUsd } = await model.step(input, (t) => (shown += t), new AbortController().signal)
  assert.equal(shown, 'Hello')
  assert.equal(costUsd, 0.006)
  const { body, headers } = api.requests[0]
  assert.equal(body.model, 'claude-opus-5-6')
  assert.equal(body.fallbacks, 'default')
  assert.match(String(headers['anthropic-beta']), /server-side-fallback/)
  await assert.rejects(model.step(input, () => {}, new AbortController().signal), /limit/)
  assert.equal(api.requests.length, 1)
})

test('an answer that is stopped halfway still counts towards the limit', async () => {
  const api = await fakeApi(true)
  const spend = new Spend(path.join(root, 'stopped.json'), 1)
  const abort = new AbortController()
  await assert.rejects(claudeModel(api.client, spend).step(input, () => abort.abort(), abort.signal))
  assert.ok(spend.spentToday() >= 0.004)
})

test('a local model is not sent more than fits', async () => {
  const api = await fakeApi()
  const model = localModel(api.client, 'gemma', 16_384, true)
  await model.step(input, () => {}, new AbortController().signal)
  assert.equal(api.requests[0].body.fallbacks, undefined)
  const long = { ...input, messages: [{ role: 'user' as const, content: 'x'.repeat(60_000) }] }
  await assert.rejects(model.step(long, () => {}, new AbortController().signal), /too long/)
  assert.equal(api.requests.length, 1)
  const picture = { type: 'image', source: { type: 'base64', media_type: 'image/png', data: 'A'.repeat(1e6) } }
  assert.ok(estimateTokens({ ...input, messages: [{ role: 'user', content: [picture as any] }] }) < 2000)
})
