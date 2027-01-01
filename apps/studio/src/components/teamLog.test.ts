import assert from 'node:assert/strict'
import { test } from 'node:test'
import { addEvent, allowed, type AgentEvent, type LogItem } from './agentLog.ts'
import { mainState, memberState, messages, seconds } from './teamLog.ts'

const EMS = 'Energy management'
const question: LogItem = { kind: 'question', text: 'less peak', at: 0 }
const play = (log: LogItem[], ...events: AgentEvent[]) =>
  events.reduce((l, e) => addEvent(l, e, (l.length + 1) * 1000), log)
const task: AgentEvent = { type: 'tool', id: 'a', name: 'ask_specialist', input: { specialist: 'ems', task: 'Lower it' }, approval: false, to: EMS }
const look: AgentEvent = { type: 'tool', id: 'b', name: 'analyze_microgrid', input: {}, approval: false, by: EMS }
const change: AgentEvent = { type: 'tool', id: 'c', name: 'set_microgrid_controls', input: {}, approval: true, by: EMS }

test('a specialist thinks, works, waits for the person, and is done until the next question', () => {
  let log = play([question], task)
  assert.deepEqual([memberState(log, EMS).state, memberState(log, EMS).doing], ['working', 'Thinking'])
  assert.equal(mainState(log, true).doing, `Waits for ${EMS}`)
  assert.equal(memberState(log, 'Stability').state, 'idle')
  log = play(log, look)
  assert.equal(memberState(log, EMS).doing, 'Analyse the live microgrid')
  log = play(log, { type: 'tool_done', id: 'b', outcome: 'done' }, change)
  assert.equal(memberState(log, EMS).state, 'waiting')
  log = allowed(log, 'c')
  assert.equal(memberState(log, EMS).state, 'working')
  log = play(log, { type: 'tool_done', id: 'c', outcome: 'done' }, { type: 'tool_done', id: 'a', outcome: 'done', report: 'Peak is 8 MW.' })
  assert.deepEqual([memberState(log, EMS).state, memberState(log, EMS).report], ['done', 'Peak is 8 MW.'])
  assert.equal(mainState(log, false).state, 'idle')
  log = [...log, { kind: 'question', text: 'thanks', at: 9000 }]
  assert.deepEqual([memberState(log, EMS).state, memberState(log, EMS).report], ['idle', 'Peak is 8 MW.'])
})

test('messages are in the order of time, with the report after the steps', () => {
  const log = play([question], task, look, { type: 'tool_done', id: 'b', outcome: 'done' }, { type: 'tool_done', id: 'a', outcome: 'done', report: 'Done so.' }, { type: 'text', text: 'It is lower.' })
  assert.deepEqual(messages(log).map((m) => `${m.from} > ${m.to}: ${m.text}`), [
    'You > Main agent: less peak',
    `Main agent > ${EMS}: Lower it`,
    `${EMS} > Analyse the live microgrid: `,
    `${EMS} > Main agent: Done so.`,
    'Main agent > You: It is lower.',
  ])
})

test('asked directly, the main agent stays out of it', () => {
  const log = play([{ ...question, to: EMS } as LogItem], task, look)
  assert.equal(mainState(log, true).state, 'idle')
  assert.equal(memberState(log, EMS).state, 'working')
  const done = play(log, { type: 'tool_done', id: 'a', outcome: 'done', report: 'Yes.' }, { type: 'text', text: 'Yes.' })
  assert.deepEqual(messages(done).map((m) => `${m.from} > ${m.to}`), [`You > ${EMS}`, `${EMS} > Analyse the live microgrid`, `${EMS} > You`])
})

test('a question that is passed on counts as asked to the main agent', () => {
  const log = play([{ ...question, to: EMS } as LogItem], task, { type: 'tool_done', id: 'a', outcome: 'done', report: 'Passed to the main agent' }, { type: 'passed_on' })
  assert.equal(mainState(log, true).state, 'working')
  assert.equal(messages(log)[0].to, 'Main agent')
})

test('waiting for a long computation is one line', () => {
  const wait = (id: string): AgentEvent => ({ type: 'tool', id, name: 'get_stability_result', input: {}, approval: false, by: 'Stability' })
  const log = play([question], wait('1'), { type: 'tool_done', id: '1', outcome: 'done' }, wait('2'))
  assert.deepEqual(messages(log).map((m) => m.state), [undefined, 'running'])
})

test('a failed task shows its reason', () => {
  const log = play([question], task, { type: 'tool_done', id: 'a', outcome: 'failed', detail: 'No model' })
  assert.equal(memberState(log, EMS).state, 'failed')
  assert.deepEqual(messages(log).at(-1)?.kind, 'error')
  assert.deepEqual([seconds(0, 14200), seconds(0, 75000), seconds()], ['14 s', '1 min 15 s', ''])
})
