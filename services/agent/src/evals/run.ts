/**
 * Asks the agent a fixed set of questions with known answers, on a copy of the plant.
 *
 *   npm run eval:agent -- [--model ID] [--only jobs-off,limits] [--repeat 3] [--list]
 */
import fs from 'node:fs'
import path from 'node:path'
import { execFileSync } from 'node:child_process'
import { parseArgs } from 'node:util'
import { CASES, type Case } from './cases.js'
import { grade, type Outcome } from './checks.js'
import { compare, type CaseResult, type Run } from './compare.js'
import { TestPlant } from './plant.js'

const ANSWER_MS = 240_000
const WAIT_SEC = 4
const KEPT = 30

const { values: options } = parseArgs({
  options: { model: { type: 'string' }, only: { type: 'string' }, repeat: { type: 'string', default: '1' }, list: { type: 'boolean', default: false } },
})
const repeat = Math.max(1, Math.min(10, Number(options.repeat) || 1))
const wanted = options.only?.split(',').map((s) => s.trim())
const chosen = CASES.filter((c) => !wanted || wanted.includes(c.id) || wanted.includes(c.group))
if (options.list || !chosen.length) {
  for (const c of CASES) console.log(`${c.group.padEnd(10)}${c.id.padEnd(26)}${c.question}`)
  process.exit(options.list ? 0 : 2)
}

const plant = new TestPlant()
const sleep = (sec: number) => new Promise((r) => setTimeout(r, sec * 1000))
let code = 1
// Also after Ctrl+C the copy is stopped and its folder removed.
for (const signal of ['SIGINT', 'SIGTERM'] as const) process.once(signal, () => void plant.close().finally(() => process.exit(130)))

try {
  await plant.open()
  // Only now, as these read the addresses of the services when they are loaded.
  const [{ Conversation }, { listModels, openModel, DATA_DIR }, { openToolbox }, { writeActionLog }] = await Promise.all([
    import('../conversation.js'), import('../models.js'), import('../tools.js'), import('../actionLog.js')])
  const models = await listModels()
  const model = options.model ? models.find((m) => m.id === options.model || m.id.endsWith(`/${options.model}`)) : models.find((m) => m.local && m.ready)
  if (!model?.ready) throw new Error(`No such model is ready. Loaded are: ${models.filter((m) => m.ready).map((m) => m.id).join(', ') || 'none'}`)
  if (!model.local) console.log(`This sends ${chosen.length * repeat} questions to ${model.label} and costs money, within the daily limit.`)

  const ask = async (c: Case): Promise<Outcome> => {
    await plant.fresh()
    await c.setup?.(plant.api)
    await sleep(c.wait ?? WAIT_SEC)
    const truth = (await c.truth?.(plant.api)) ?? {}
    const before = await plant.api('/api/state')
    const calls: Outcome['calls'] = []
    const ids = new Map<string, Outcome['calls'][number]>()
    let [answer, passedOn, over] = ['', false, false]
    let error: string | undefined
    const chat = new Conversation((event) => {
      if (over) return
      if (event.type === 'text') answer += event.text
      if (event.type === 'tool') {
        const call = { name: event.name, input: (event.input ?? {}) as Record<string, unknown>, by: event.by, asked: event.approval }
        calls.push(call)
        ids.set(event.id, call)
        if (event.approval) {
          const end = c.endAt === 'asked'
          setImmediate(() => (end ? chat.stop() : chat.decide(event.id, c.allow === true)))
          over = end
        }
      }
      if (event.type === 'tool_done' && ids.has(event.id)) ids.get(event.id)!.outcome = event.outcome
      if (event.type === 'passed_on') {
        passedOn = true
        if (c.endAt === 'passed_on') {
          over = true
          setImmediate(() => chat.stop())
        }
      }
      if (event.type === 'finished') error = event.error
    }, { openModel, openToolbox, log: writeActionLog })
    const timer = setTimeout(() => {
      error = `no answer within ${ANSWER_MS / 1000} s`
      over = true
      chat.stop()
    }, ANSWER_MS)
    await chat.ask(c.question, model.id, c.to)
    clearTimeout(timer)
    return { answer, calls, passedOn, error, truth, before, after: await plant.api('/api/state') }
  }

  const results: CaseResult[] = []
  const skipped: string[] = []
  console.log(`${model.label}: ${chosen.length} questions${repeat > 1 ? `, ${repeat} times each` : ''}\n`)
  for (const c of chosen) {
    const missing = c.needs?.filter((n) => !plant.has.has(n)) ?? []
    if (missing.length) {
      skipped.push(c.id)
      console.log(`skip  ${c.id}: there is no ${missing.join(', ')} on this machine`)
      continue
    }
    const tries: CaseResult['tries'] = []
    for (let n = 0; n < repeat; n++) {
      const start = Date.now()
      const outcome = await ask(c)
      const wrong = grade(c.checks, outcome)
      tries.push({ wrong, seconds: Math.round((Date.now() - start) / 1000), answer: outcome.answer.trim(), calls: outcome.calls.map(({ name, input, by, outcome: how }) => ({ name, input, by, how })) })
    }
    const good = tries.filter((t) => !t.wrong.length).length
    results.push({ id: c.id, group: c.group, question: c.question, tries })
    console.log(`${good === repeat ? 'ok   ' : good ? 'some ' : 'FAIL '} ${c.id.padEnd(26)}${repeat > 1 ? `${good} of ${repeat}, ` : ''}${tries.at(-1)!.seconds} s`)
    for (const line of new Set(tries.flatMap((t) => t.wrong))) console.log(`        ${line}`)
  }

  const folder = path.join(DATA_DIR, 'evals')
  let commit = ''
  try {
    commit = execFileSync('git', ['describe', '--always', '--dirty'], { encoding: 'utf-8', stdio: ['ignore', 'pipe', 'ignore'] }).trim()
  } catch {
    // a copy without git
  }
  const run: Run = { at: new Date().toISOString(), model: model.id, commit, results, skipped }
  fs.mkdirSync(folder, { recursive: true })
  const earlier = fs.readdirSync(folder).filter((f) => f.endsWith('.json')).sort()
  const before = earlier.map((f) => JSON.parse(fs.readFileSync(path.join(folder, f), 'utf-8')) as Run)
  const file = path.join(folder, `${run.at.replace(/[:.]/g, '-')}.json`)
  fs.writeFileSync(file, JSON.stringify(run, null, 1))
  for (const old of earlier.slice(0, Math.max(0, earlier.length + 1 - KEPT))) fs.rmSync(path.join(folder, old))
  const { lines, failed } = compare(run, before)
  console.log(`\n${lines.join('\n')}\nAnswers and tool calls: ${file}`)
  code = failed ? 1 : 0
} catch (err) {
  console.error(err instanceof Error ? err.message : err)
} finally {
  await plant.close()
}
process.exit(code)
