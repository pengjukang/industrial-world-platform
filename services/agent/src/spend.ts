import fs from 'node:fs'
import path from 'node:path'
import type Anthropic from '@anthropic-ai/sdk'

interface Price {
  input: number
  output: number
  cacheRead: number
  cacheWrite: number
}

// US dollars per million tokens, from https://platform.claude.com/docs/en/about-claude/pricing
const OPUS: Price = { input: 4, output: 20, cacheRead: 0.2, cacheWrite: 5 }
const PRICES: Record<string, Price> = { 'claude-opus-5-6': OPUS, 'claude-opus-5-5': OPUS }
/** For any other model that answers after a refusal: the highest current price, never too low. */
const HIGHEST: Price = { input: 10, output: 50, cacheRead: 1, cacheWrite: 12.5 }

type Tokens = Pick<Anthropic.Beta.BetaUsage, 'input_tokens' | 'output_tokens'> &
  Partial<Pick<Anthropic.Beta.BetaUsage, 'cache_read_input_tokens' | 'cache_creation_input_tokens'>>

function tokenCost(model: string, t: Tokens): number {
  const p = PRICES[model] ?? HIGHEST
  return (
    (t.input_tokens * p.input +
      t.output_tokens * p.output +
      (t.cache_read_input_tokens ?? 0) * p.cacheRead +
      (t.cache_creation_input_tokens ?? 0) * p.cacheWrite) /
    1e6
  )
}

/** What one answer cost. After a refusal several models may have run, each listed on its own. */
export function messageCost(message: Pick<Anthropic.Beta.BetaMessage, 'model' | 'usage'>): number {
  const parts = message.usage.iterations ?? []
  if (parts.length > 1) {
    return parts.reduce(
      (sum, p) => sum + tokenCost(('model' in p && p.model) || 'unknown', p as Tokens),
      0
    )
  }
  return tokenCost(message.model, message.usage)
}

/** Counts what Claude cost today, also across restarts, and refuses more above the limit. */
export class Spend {
  constructor(
    private file: string,
    readonly limitUsd: number,
    private today = () => new Date().toLocaleDateString('sv')
  ) {}

  /** An unreadable file throws: guessing "nothing spent" would switch the limit off. */
  spentToday(): number {
    if (!fs.existsSync(this.file)) return 0
    const { date, usd } = JSON.parse(fs.readFileSync(this.file, 'utf-8'))
    if (typeof usd !== 'number') throw new Error(`${this.file} is damaged; delete it to start over`)
    return date === this.today() ? usd : 0
  }

  add(usd: number) {
    const total = this.spentToday() + usd
    fs.mkdirSync(path.dirname(this.file), { recursive: true, mode: 0o700 })
    fs.writeFileSync(`${this.file}.tmp`, JSON.stringify({ date: this.today(), usd: total }))
    fs.renameSync(`${this.file}.tmp`, this.file)
  }

  assertAllowed() {
    if (this.spentToday() >= this.limitUsd) {
      throw new Error(
        `Claude has used today's limit of $${this.limitUsd.toFixed(2)}. It works again tomorrow; a local model still works now.`
      )
    }
  }
}
