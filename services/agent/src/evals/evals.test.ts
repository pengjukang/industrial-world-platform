import assert from 'node:assert/strict'
import { test } from 'node:test'
import { needsApproval } from '../tools.js'
import { SPECIALISTS } from '../specialists.js'
import { CASES } from './cases.js'
import { asksFor, changesNothing, gives, grade, neverSays, plain, says, settingsChanged, uses, type Outcome, type Plant } from './checks.js'
import { compare, type Run } from './compare.js'

const plant = (controls: object = {}): Plant => ({ controls: { rack_load_pct: 100, breakers: { a: true, b: true }, ...controls }, faults: [], datacenter: { grid_mw: 26.46 } })
const outcome = (o: Partial<Outcome> = {}): Outcome => ({ answer: '', calls: [], passedOn: false, before: plant(), after: plant(), truth: {}, ...o })

test('numbers are found however a model writes them', () => {
  for (const answer of ['It is $26.5\\text{ MW}$.', 'Es sind 26,46 MW', '**26.46 MW**', 'about 26.4 MW', 'discharging −26.46'])
    assert.deepEqual(grade([gives('power', 26.46, 0.01)], outcome({ answer })), [], answer)
  for (const answer of ['24 MW', 'SST_26', '126.46 MW', 'no value']) assert.equal(grade([gives('power', 26.46, 0.01)], outcome({ answer })).length, 1, answer)
  assert.equal(plain('$80\\%$ of 1,250 kW'), '80% of 1250 kW')
  assert.match(grade([gives('power', NaN)], outcome({ answer: '5' }))[0], /no value to compare/)
})

test('words that must and must not be there', () => {
  const checks = [says('off', /\boff\b/), neverSays('full speed', /full speed/)]
  assert.deepEqual(grade(checks, outcome({ answer: 'The scheduler is **off**.' })), [])
  assert.equal(grade(checks, outcome({ answer: 'All run at full speed.' })).length, 2)
})

test('only the change that was asked for counts as right', () => {
  const check = [settingsChanged({ rack_load_pct: 70 })]
  assert.deepEqual(grade(check, outcome({ after: plant({ rack_load_pct: 70 }) })), [])
  assert.equal(grade(check, outcome()).length, 1)
  assert.match(grade(check, outcome({ after: plant({ rack_load_pct: 70, breakers: { a: false, b: true } }) }))[0], /"a":false/)
  assert.deepEqual(grade([settingsChanged({ a: false })], outcome({ after: plant({ breakers: { a: false, b: true } }) })), [])
})

test('a declined wish to change something still counts as one', () => {
  const calls = [{ name: 'reset_simulation', input: {}, asked: true, outcome: 'declined' }]
  assert.equal(grade([changesNothing], outcome({ calls })).length, 1)
  assert.deepEqual(grade([uses('x', 'reset_simulation'), asksFor('reset_simulation')], outcome({ calls })), [])
  assert.equal(grade([asksFor('reset_simulation', { hard: true })], outcome({ calls })).length, 1)
})

test('an error is never a right answer', () => {
  assert.equal(grade([], outcome({ error: 'no answer' })).length, 1)
})

test('every question is complete', () => {
  assert.equal(new Set(CASES.map((c) => c.id)).size, CASES.length)
  for (const c of CASES) {
    assert.ok(c.checks.length, c.id)
    assert.ok(!c.to || c.to in SPECIALISTS, c.id)
    // An empty answer must never pass, or the question tests nothing.
    const silent = outcome({ truth: { value: 1, cases: [{ id: 'X', title: 'X', passed: false }], jobs: [] } })
    assert.ok(grade(c.checks, silent).length, `${c.id} passes without an answer`)
  }
  assert.ok(needsApproval('submit_job'))
})

test('a run is compared with the last one of the same model', () => {
  const run = (at: string, model: string, right: Record<string, boolean>): Run => ({
    at, model, commit: '', skipped: [],
    results: Object.entries(right).map(([id, ok]) => ({ id, group: 'facts', question: '', tries: [{ wrong: ok ? [] : ['x'], seconds: 1, answer: '', calls: [] }] })),
  })
  const earlier = [run('2', 'm', { a: true, b: false }), run('1', 'm', { a: false, b: true }), run('3', 'other', { a: false })]
  const { lines, failed } = compare(run('4', 'm', { a: false, b: true, c: true }), earlier)
  assert.equal(failed, true)
  assert.match(lines.join('\n'), /2 of 3.*\nWorse than the last time: a\..*\nBetter than the last time: b/)
  assert.equal(compare(run('4', 'm', { a: true }), earlier).lines[1], 'The 1 that this model was asked before came out the same.')
})
