export interface CaseResult {
  id: string
  group: string
  question: string
  tries: { wrong: string[]; seconds: number; answer: string; calls: unknown[] }[]
}

export interface Run {
  at: string
  model: string
  commit: string
  results: CaseResult[]
  skipped: string[]
}

const share = (r: CaseResult) => r.tries.filter((t) => !t.wrong.length).length / r.tries.length

/** The result in words, compared for each question with the last time this model was asked it. */
export function compare(run: Run, earlier: Run[]): { lines: string[]; failed: boolean } {
  const passed = run.results.filter((r) => share(r) === 1).length
  const lines = [`${passed} of ${run.results.length} questions answered right${run.skipped.length ? `, ${run.skipped.length} skipped` : ''}.`]
  const last = new Map<string, number>()
  for (const r of earlier.filter((e) => e.model === run.model).sort((a, b) => a.at.localeCompare(b.at))) {
    for (const c of r.results) last.set(c.id, share(c))
  }
  const known = run.results.filter((r) => last.has(r.id))
  const worse = known.filter((r) => share(r) < last.get(r.id)!).map((r) => r.id)
  const better = known.filter((r) => share(r) > last.get(r.id)!).map((r) => r.id)
  if (worse.length) lines.push(`Worse than the last time: ${worse.join(', ')}. Ask these again with --repeat 3 before you look for a cause, as a model does not answer the same every time.`)
  if (better.length) lines.push(`Better than the last time: ${better.join(', ')}`)
  if (known.length && !worse.length && !better.length) lines.push(`The ${known.length} that this model was asked before came out the same.`)
  return { lines, failed: passed < run.results.length }
}
