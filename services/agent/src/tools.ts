import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import type Anthropic from '@anthropic-ai/sdk'
import { mcpTools, type MCPClientLike } from '@anthropic-ai/sdk/helpers/beta/mcp'
import { ToolError } from '@anthropic-ai/sdk/lib/tools/ToolError'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..')
const PREVIEWS_DIR =
  process.env.FORGEWORLD_PREVIEWS_DIR || path.join(REPO_ROOT, 'assets', 'previews')
const SCREENSHOT = 'agent_view.png'
/** Larger pictures would be refused by the Claude API. */
const MAX_IMAGE_BYTES = 3_500_000

const python = (name: string) => ({
  command: 'uv',
  args: ['--directory', path.join(REPO_ROOT, 'mcp-servers', name), 'run', 'server.py'],
})
// The Blender server is left out: it writes model files and needs Blender.
const SERVERS = [
  { command: 'node', args: [path.join(REPO_ROOT, 'packages/world-mcp/dist/server.js')] },
  python('sim-mcp'),
  python('viewer-mcp'),
]

/** Tools that change neither a world nor the mill. Every other tool, also a new one, needs approval. */
const FREE_TOOLS = new Set([
  'list_worlds',
  'get_world_summary',
  'validate_world',
  'get_sim_state',
  'get_agent_limits',
  'get_jobs',
  'get_action_log',
  'get_fault_detector',
  'list_coils',
  'get_coil',
  'list_sst_tests',
  'list_system_tests',
  'wait_for_sst_tests',
  'analyze_sst_test',
  'compare_sst_tests',
  'analyze_microgrid',
  'inspect_components',
  'search_sst_library',
  'read_sst_library',
  'trace_in_code',
  'analyze_signal',
  'estimate_wear',
  'microgrid_handbook',
  'measure_microgrid',
  'compare_ems_options',
  'estimate_parameters',
  'get_sst_tuning',
  'get_stability_result',
  'plot_data',
  'write_report',
  'list_work_orders',
  'detect_faults',
  'viewer_set_camera',
  'viewer_set_overlays',
  'viewer_capture_screenshot',
])

export const needsApproval = (name: string) => !FREE_TOOLS.has(name)

type ResultContent = Anthropic.Beta.BetaToolResultBlockParam['content']

export interface ToolResult {
  content: ResultContent
  isError: boolean
}

export interface Toolbox {
  definitions: Anthropic.Beta.BetaTool[]
  run(name: string, input: Record<string, unknown>): Promise<ToolResult>
  close(): Promise<void>
}

/** The tool servers get the addresses they need, and never the Claude key. */
function serverEnv(): Record<string, string> {
  const names = Object.keys(process.env).filter((n) => /^(FORGEWORLD_|UV_)/.test(n))
  const base = ['PATH', 'HOME', 'LANG'].filter((n) => process.env[n])
  return Object.fromEntries([...base, ...names].map((n) => [n, process.env[n]!]))
}

function screenshotContent(result: ResultContent): ResultContent {
  const file = path.join(PREVIEWS_DIR, SCREENSHOT)
  const text = JSON.stringify(result)
  if (!text.includes(SCREENSHOT) || !fs.existsSync(file)) return result
  const png = fs.readFileSync(file)
  if (png.length > MAX_IMAGE_BYTES) return 'The picture was taken but is too large to look at.'
  return [
    { type: 'text', text: 'The current 3D view:' },
    {
      type: 'image',
      source: { type: 'base64', media_type: 'image/png', data: png.toString('base64') },
    },
  ]
}

/** The SDK writes null for a list that is missing, which LM Studio refuses. */
function withoutNulls(schema: Anthropic.Beta.BetaTool.InputSchema) {
  return Object.fromEntries(
    Object.entries(schema).filter(([, value]) => value !== null)
  ) as Anthropic.Beta.BetaTool.InputSchema
}

/**
 * Starts the tool servers for one request. The world server keeps working on the world it saw
 * first, so a fresh one is needed to follow the world that is open in the Studio now.
 */
export async function openToolbox(): Promise<Toolbox> {
  const clients: Client[] = []
  const close = async () => {
    await Promise.allSettled(clients.map((c) => c.close()))
  }
  try {
    const perServer = await Promise.all(
      SERVERS.map(async (server) => {
        const client = new Client({ name: 'forgeworld-agent', version: '0.1.0' })
        clients.push(client)
        await client.connect(new StdioClientTransport({ ...server, env: serverEnv(), stderr: process.env.FORGEWORLD_TOOL_LOG === 'off' ? 'ignore' : 'inherit' }))
        const { tools } = await client.listTools()
        return mcpTools(tools, client as unknown as MCPClientLike)
      })
    )
    const tools = perServer.flat()
    const byName = new Map(tools.map((t) => [t.name, t]))
    return {
      definitions: (tools as unknown as Anthropic.Beta.BetaTool[]).map(
        ({ name, description, input_schema }) => ({
          name,
          description,
          input_schema: withoutNulls(input_schema),
        })
      ),
      close,
      async run(name, input) {
        const tool = byName.get(name)
        if (!tool) return { content: `There is no tool called ${name}`, isError: true }
        const isScreenshot = name === 'viewer_capture_screenshot'
        try {
          // A fixed name, so the agent cannot replace other pictures.
          const args = isScreenshot ? { filename: SCREENSHOT } : input
          const content = (await tool.run(args as never)) as ResultContent
          return { content: isScreenshot ? screenshotContent(content) : content, isError: false }
        } catch (err) {
          const content = err instanceof ToolError ? err.content : String(err)
          return { content, isError: true }
        }
      },
    }
  } catch (err) {
    await close()
    throw err
  }
}
