import http from 'node:http'
import { WebSocketServer } from 'ws'
import { writeActionLog } from './actionLog.js'
import { Conversation } from './conversation.js'
import { listModels, openModel } from './models.js'
import { TEAM } from './specialists.js'
import { openToolbox } from './tools.js'

const PORT = Number.parseInt(process.env.FORGEWORLD_AGENT_PORT || '4300', 10)
const LOCAL_HOSTNAMES = new Set(['127.0.0.1', 'localhost', '[::1]'])
const MAX_TEXT = 8000

function isLocalUrl(url: string): boolean {
  try {
    return LOCAL_HOSTNAMES.has(new URL(url).hostname)
  } catch {
    return false
  }
}

/** Only this machine's Studio may use the agent: see isAllowedRequest in the hub. */
function isAllowedRequest({ headers: { host, origin } }: http.IncomingMessage): boolean {
  if (!host || !isLocalUrl(`http://${host}`)) return false
  return origin === undefined || isLocalUrl(origin)
}

const server = http.createServer((req, res) => {
  const ok = isAllowedRequest(req) && req.url === '/health'
  res.writeHead(ok ? 200 : 404, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify({ ok }))
})

const wss = new WebSocketServer({
  server,
  maxPayload: 64 * 1024,
  verifyClient: ({ req }: { req: http.IncomingMessage }) => isAllowedRequest(req),
})

wss.on('connection', (ws) => {
  const send = (msg: unknown) => {
    if (ws.readyState === ws.OPEN) ws.send(JSON.stringify(msg))
  }
  const conversation = new Conversation(send, { openModel, openToolbox, log: writeActionLog })
  const sendModels = async () => send({ type: 'models', models: await listModels() })

  const handle = async (msg: any) => {
    if (msg.type === 'models') await sendModels()
    else if (msg.type === 'stop') conversation.stop()
    else if (msg.type === 'reset') conversation.reset()
    else if (msg.type === 'decide') conversation.decide(String(msg.id), msg.allowed === true)
    else if (msg.type === 'ask') {
      const text = typeof msg.text === 'string' ? msg.text.trim() : ''
      if (!text || text.length > MAX_TEXT) throw new Error(`Write 1 to ${MAX_TEXT} characters`)
      await conversation.ask(text, String(msg.model), msg.specialist === undefined ? undefined : String(msg.specialist))
    }
  }
  ws.on('message', (data) => {
    Promise.resolve()
      .then(() => handle(JSON.parse(data.toString())))
      .catch((err) => send({ type: 'error', message: err instanceof Error ? err.message : String(err) }))
  })
  // Nobody is left to approve anything.
  ws.on('close', () => conversation.stop())
  send({ type: 'team', members: TEAM })
  void sendModels()
})

server.listen(PORT, '127.0.0.1', () => {
  console.log(`[ForgeWorld Agent] Listening on http://127.0.0.1:${PORT}`)
})
