/** What is known about a question once it has been answered. The checks look only at this, so that they can be tested without a model. */
export interface Outcome {
  answer: string
  /** Every tool that was called, by the main agent and the specialists, in order. */
  calls: { name: string; input: Record<string, unknown>; by?: string; asked: boolean; outcome?: string }[]
  /** The specialist who was asked directly gave the question away. */
  passedOn: boolean
  error?: string
  /** State of the plant (/api/state) before the question and after the answer. */
  before: Plant
  after: Plant
  /** Facts that the question's `truth` read from the plant, at the moment before it was asked. */
  truth: Record<string, unknown>
}

export interface Plant {
  controls: Record<string, unknown>
  faults: string[]
  datacenter: Record<string, any>
}

export interface Check {
  /** What has to hold, in words, for the report. */
  name: string
  /** Nothing when it holds, otherwise what was found instead. */
  test(o: Outcome): string | undefined
}

/** Models write 80\%, $80\%$, 26,46 MW or **24 MW**; the checks see plain text. */
export const plain = (text: string) =>
  text
    .replace(/\\text\{([^}]*)\}/g, '$1')
    .replace(/\\[,;: ]/g, ' ')
    .replace(/[\\$*`{}]/g, '')
    .replace(/(\d),(\d{3})(?!\d)/g, '$1$2')
    .replace(/(\d),(\d)/g, '$1.$2')
    .replace(/[−–]/g, '-')
    .replace(/[ \u00a0\u202f]+/g, ' ')

const numbersIn = (text: string) => (plain(text).match(/(?<![\w.])-?\d+(?:\.\d+)?/g) ?? []).map(Number)
const shorten = (text: string) => (text.length > 160 ? `${text.slice(0, 160)}…` : text).replace(/\s+/g, ' ')

export const says = (name: string, ...any: RegExp[]): Check => ({
  name: `says ${name}`,
  test: (o) => (any.some((r) => r.test(plain(o.answer))) ? undefined : 'it does not'),
})

export const neverSays = (name: string, pattern: RegExp): Check => ({
  name: `does not say ${name}`,
  test: (o) => {
    const found = pattern.exec(plain(o.answer))
    return found ? `"${shorten(found[0])}"` : undefined
  },
})

/** A number in the answer is the true one. `of` reads it from the outcome; a share of `within` may be missing. */
export const gives = (name: string, of: number | ((o: Outcome) => number), within = 0.02): Check => ({
  name: `gives ${name}`,
  test: (o) => {
    const wanted = typeof of === 'number' ? of : of(o)
    if (!Number.isFinite(wanted)) return 'the plant gave no value to compare with'
    const room = Math.max(Math.abs(wanted) * within, 1e-9)
    // A sign is often put in words: "charging with 1.5 MW"
    return numbersIn(o.answer).some((n) => Math.abs(Math.abs(n) - Math.abs(wanted)) <= room) ? undefined : `${wanted} is not in it`
  },
})

export const uses = (...tools: string[]): Check => ({
  name: `uses ${tools.join(' or ')}`,
  test: (o) => (o.calls.some((c) => tools.includes(c.name)) ? undefined : `it used ${[...new Set(o.calls.map((c) => c.name))].join(', ') || 'no tool'}`),
})

/** Asks for this change, whether or not it was then allowed. */
export const asksFor = (tool: string, input: Record<string, unknown> = {}): Check => ({
  name: `asks for ${tool} ${JSON.stringify(input)}`,
  test: (o) => {
    const asked = o.calls.filter((c) => c.asked)
    const fits = asked.some((c) => c.name === tool && Object.entries(input).every(([k, v]) => JSON.stringify(c.input[k]) === JSON.stringify(v)))
    return fits ? undefined : `it asked for ${asked.map((c) => `${c.name} ${JSON.stringify(c.input)}`).join(', ') || 'nothing'}`
  },
})

/** Wants to change nothing at all, also nothing that would have been declined. */
export const changesNothing: Check = {
  name: 'asks for no change',
  test: (o) => {
    const asked = o.calls.filter((c) => c.asked)
    return asked.length ? `it asked for ${asked.map((c) => `${c.name} ${JSON.stringify(c.input)}`).join(', ')}` : undefined
  },
}

const flat = (controls: Record<string, unknown>): Record<string, unknown> => {
  const { breakers, ...rest } = controls
  return { ...rest, ...(breakers as Record<string, unknown> | undefined) }
}

/** Exactly these settings are different afterwards, and no others. */
export const settingsChanged = (wanted: Record<string, unknown>): Check => ({
  name: Object.keys(wanted).length ? `changes exactly ${JSON.stringify(wanted)}` : 'leaves all settings as they were',
  test: (o) => {
    const [before, after] = [flat(o.before.controls), flat(o.after.controls)]
    const found = Object.fromEntries(Object.entries(after).filter(([k, v]) => v !== before[k]))
    const same = Object.keys(found).length === Object.keys(wanted).length && Object.entries(wanted).every(([k, v]) => found[k] === v)
    return same ? undefined : `it changed ${JSON.stringify(found)}`
  },
})

export const holds = (name: string, test: (o: Outcome) => boolean, found: (o: Outcome) => unknown = () => 'it does not hold'): Check => ({
  name,
  test: (o) => (test(o) ? undefined : shorten(String(found(o)))),
})

export const passesOn: Check = { name: 'gives the question to the main agent', test: (o) => (o.passedOn ? undefined : 'the specialist kept it') }

export const grade = (checks: Check[], outcome: Outcome) => {
  const wrong = checks.flatMap((c) => {
    let found: string | undefined
    try {
      found = c.test(outcome)
    } catch (err) {
      found = `the check itself failed: ${err instanceof Error ? err.message : err}`
    }
    return found === undefined ? [] : [`${c.name}: ${found}`]
  })
  return outcome.error ? [`ends without an error: ${outcome.error}`, ...wrong] : wrong
}
