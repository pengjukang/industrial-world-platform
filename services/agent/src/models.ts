import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import Anthropic from '@anthropic-ai/sdk'
import { Spend, messageCost } from './spend.js'

export const DATA_DIR =
  process.env.FORGEWORLD_AGENT_DATA_DIR ||
  path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'data')
const KEY_FILE = path.join(DATA_DIR, 'claude_api_key')
const LMSTUDIO_URL = process.env.FORGEWORLD_LMSTUDIO_URL || 'http://127.0.0.1:1234'
const CLAUDE_MODEL = 'claude-opus-5-6'
/** The tools and one look at the mill already take about 10,000 tokens. */
const MIN_CONTEXT = 16_384
/** Text is counted as 3 characters per token, which is on the high side for tool data. */
const CHARS_PER_TOKEN = 3
const TOKENS_PER_IMAGE = 1_500

export const spend = new Spend(
  path.join(DATA_DIR, 'spend.json'),
  Number(process.env.FORGEWORLD_AGENT_DAILY_USD || 2)
)

export interface ModelInfo {
  id: string
  label: string
  /** Whether requests and plant data stay on this machine. */
  local: boolean
  ready: boolean
  note: string
}

export interface StepInput {
  system: string
  tools: Anthropic.Beta.BetaTool[]
  messages: Anthropic.Beta.BetaMessageParam[]
}

export interface Model {
  vision: boolean
  /** One answer of the model: text, tool calls, or both. */
  step(
    input: StepInput,
    onText: (text: string) => void,
    signal: AbortSignal
  ): Promise<{ message: Anthropic.Beta.BetaMessage; costUsd: number }>
}

function readKey(): string {
  try {
    return fs.readFileSync(KEY_FILE, 'utf-8').trim()
  } catch {
    return ''
  }
}

interface LocalModel {
  id: string
  type: string
  state: string
  loaded_context_length?: number
}

async function loadedLocalModels(): Promise<LocalModel[] | null> {
  try {
    const res = await fetch(`${LMSTUDIO_URL}/api/v0/models`, { signal: AbortSignal.timeout(2000) })
    const { data } = (await res.json()) as { data: LocalModel[] }
    // Only loaded ones: naming another would make LM Studio load it, whatever its size.
    return data.filter((m) => ['llm', 'vlm'].includes(m.type) && m.state === 'loaded')
  } catch {
    return null
  }
}

export async function listModels(): Promise<ModelInfo[]> {
  const local = await loadedLocalModels()
  const models: ModelInfo[] = (local ?? []).map((m) => {
    const enough = (m.loaded_context_length ?? 0) >= MIN_CONTEXT
    return {
      id: `lmstudio:${m.id}`,
      label: `${m.id.split('/').pop()} (this machine)`,
      local: true,
      ready: enough,
      note: enough
        ? 'Free, and nothing leaves this machine.'
        : `Load it in LM Studio with a context length of at least ${MIN_CONTEXT}; 32768 is better.`,
    }
  })
  if (models.length === 0) {
    models.push({
      id: 'lmstudio',
      label: 'LM Studio (this machine)',
      local: true,
      ready: false,
      note: local ? 'Load a model in LM Studio first.' : 'Start the server in LM Studio first.',
    })
  }
  const hasKey = readKey() !== ''
  models.push({
    id: 'claude',
    label: 'Claude Opus 5.6',
    local: false,
    ready: hasKey,
    note: hasKey
      ? `Your requests and the plant data they need go to Anthropic. Limit: $${spend.limitUsd.toFixed(2)} a day.`
      : 'Needs an API key; the README says where to put it.',
  })
  return models
}

/** Rough size of what the next request will send. */
export function estimateTokens({ system, tools, messages }: StepInput): number {
  let images = 0
  const text = JSON.stringify({ system, tools, messages }, (key, value) => {
    if (key !== 'source') return value
    images += 1
    return undefined
  })
  return Math.ceil(text.length / CHARS_PER_TOKEN) + images * TOKENS_PER_IMAGE
}

export function claudeModel(client: Anthropic, budget: Spend): Model {
  return {
    vision: true,
    async step(input, onText, signal) {
      budget.assertAllowed()
      const stream = client.beta.messages.stream(
        {
          ...input,
          model: CLAUDE_MODEL,
          max_tokens: 16_000,
          output_config: { effort: 'medium' },
          cache_control: { type: 'ephemeral' },
          // If a safety check declines the request, another Claude model answers it.
          betas: ['server-side-fallback-2026-07-01'],
          fallbacks: 'default',
        },
        { signal }
      )
      let written = 0
      stream.on('text', (text) => {
        written += text.length
        onText(text)
      })
      try {
        const message = await stream.finalMessage()
        const costUsd = messageCost(message)
        budget.add(costUsd)
        return { message, costUsd }
      } catch (err) {
        // A stopped answer is still billed for what it read and wrote until then.
        const partial = stream.currentMessage
        if (partial) {
          const output_tokens = Math.max(partial.usage.output_tokens, Math.ceil(written / 2))
          budget.add(messageCost({ ...partial, usage: { ...partial.usage, output_tokens } }))
        }
        throw err
      }
    },
  }
}

export function localModel(client: Anthropic, id: string, context: number, vision: boolean): Model {
  return {
    vision,
    async step(input, onText, signal) {
      const room = context - estimateTokens(input)
      // LM Studio could otherwise drop the start of the conversation without saying so.
      if (room < 1000) {
        throw new Error('This conversation is too long for the local model. Start a new one.')
      }
      const stream = client.beta.messages.stream(
        { ...input, model: id, max_tokens: Math.min(8000, room) },
        { signal }
      )
      stream.on('text', onText)
      return { message: await stream.finalMessage(), costUsd: 0 }
    },
  }
}

export async function openModel(id: string): Promise<Model> {
  if (id === 'claude') {
    const apiKey = readKey()
    if (!apiKey) throw new Error('Claude needs an API key; the README says where to put it.')
    return claudeModel(new Anthropic({ apiKey, authToken: null }), spend)
  }
  const found = (await loadedLocalModels())?.find((m) => `lmstudio:${m.id}` === id)
  if (!found) throw new Error('This model is not loaded in LM Studio any more.')
  const context = found.loaded_context_length ?? 0
  if (context < MIN_CONTEXT) {
    throw new Error(`Load this model in LM Studio with a context length of at least ${MIN_CONTEXT}.`)
  }
  // Without its own key, the client would send the Claude key from the environment.
  const client = new Anthropic({
    baseURL: LMSTUDIO_URL,
    apiKey: 'lm-studio',
    authToken: null,
    maxRetries: 0,
  })
  return localModel(client, found.id, context, found.type === 'vlm')
}
