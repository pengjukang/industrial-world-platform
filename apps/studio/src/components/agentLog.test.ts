import assert from 'node:assert/strict'
import { test } from 'node:test'
import { addEvent, formatCost, inputLines, toolTitle, type AgentEvent, type LogItem } from './agentLog.ts'

const play = (...events: AgentEvent[]) => events.reduce(addEvent, [] as LogItem[])

test('streamed text joins into one answer until a tool runs', () => {
  const log = play(
    { type: 'text', text: 'Let me ' },
    { type: 'text', text: 'look.' },
    { type: 'tool', id: '1', name: 'get_sim_state', input: null, approval: false },
    { type: 'tool_done', id: '1', outcome: 'done' },
    { type: 'text', text: 'It runs.' }
  )
  assert.deepEqual(log.map((i) => (i.kind === 'tool' ? i.state : i.text)), ['Let me look.', 'done', 'It runs.'])
})

test('a change waits, and only its own answer settles it', () => {
  const waiting: AgentEvent = { type: 'tool', id: 'b', name: 'move_equipment', input: { x: 1 }, approval: true }
  const log = play({ ...waiting, id: 'a' }, waiting, { type: 'tool_done', id: 'a', outcome: 'declined' })
  assert.deepEqual(log.map((i) => i.kind === 'tool' && i.state), ['declined', 'waiting'])
})

test('the end shows errors and cost', () => {
  assert.deepEqual(play({ type: 'finished', costUsd: 0 }), [])
  assert.deepEqual(
    play({ type: 'finished', costUsd: 0.052, error: 'No key' }).map((i) => 'text' in i && i.text),
    ['No key', 'Cost: 5.2 cents']
  )
  assert.equal(formatCost(1.5), '$1.50')
})

test('an approval shows every value', () => {
  assert.deepEqual(inputLines({ id: 'a', x: 0, overwrite: false, y: null, tags: ['b'] }), [
    ['id', 'a'],
    ['x', '0'],
    ['overwrite', 'false'],
    ['tags', '["b"]'],
  ])
  assert.equal(toolTitle('remove_equipment'), 'Remove equipment')
})
