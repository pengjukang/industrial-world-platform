import { randomUUID } from 'node:crypto'
import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { WebSocketServer, WebSocket } from 'ws'
import {
  WorldDocumentSchema,
  applyWorldPatch,
  validateWorld,
  type WorldDocument,
} from '@forgeworld/schema'
import { MAX_MODEL_BYTES, addModel } from './models.js'
import {
  DEFAULT_WORLD_ID,
  HUB_PORT,
  HUB_URL,
  listWorldFiles,
  loadWorldFromDisk,
  saveWorldToDisk,
} from './store.js'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const PREVIEWS_DIR =
  process.env.FORGEWORLD_PREVIEWS_DIR ||
  path.resolve(__dirname, '..', '..', '..', 'assets', 'previews')
const MAX_BODY_BYTES = 32 * 1024 * 1024
const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])
const LOCAL_HOSTNAMES = new Set(['127.0.0.1', 'localhost', '[::1]'])

let activeWorld: WorldDocument = loadWorldFromDisk(
  process.env.FORGEWORLD_START_WORLD || DEFAULT_WORLD_ID
)
// Changes on every world change so writers can detect a stale base (If-Match).
// Seeded from the clock so revisions from before a hub restart never match.
let revision = Date.now()
const pendingScreenshots = new Map<
  string,
  {
    filename: string
    resolve: (filePath: string) => void
    reject: (err: Error) => void
  }
>()

function isLocalUrl(url: string): boolean {
  try {
    return LOCAL_HOSTNAMES.has(new URL(url).hostname)
  } catch {
    return false
  }
}

/**
 * Only this machine may use the hub. Checking Origin blocks web pages the user
 * visits; checking Host blocks DNS rebinding. Non-browser clients send no Origin.
 */
function isAllowedRequest(req: http.IncomingMessage): boolean {
  const { host, origin } = req.headers
  if (!host || !isLocalUrl(`http://${host}`)) return false
  return origin === undefined || isLocalUrl(origin)
}

/** Reduce a requested name to a plain .png file name inside PREVIEWS_DIR. */
function safePngName(requested: unknown, fallback: string): string {
  const raw = typeof requested === 'string' ? requested : ''
  const stem = path
    .basename(raw)
    .replace(/\.png$/i, '')
    .replace(/[^a-zA-Z0-9_-]/g, '_')
  return `${stem || fallback}.png`
}

async function readBytes(req: http.IncomingMessage, limit: number): Promise<Buffer> {
  const chunks: Buffer[] = []
  let size = 0
  for await (const chunk of req) {
    size += chunk.length
    if (size > limit) throw new Error('Request body too large')
    chunks.push(chunk)
  }
  return Buffer.concat(chunks)
}

const readBody = async (req: http.IncomingMessage) =>
  (await readBytes(req, MAX_BODY_BYTES)).toString('utf-8')

function sendJson(res: http.ServerResponse, status: number, payload: unknown) {
  res.writeHead(status, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify(payload))
}

function broadcast(payload: unknown) {
  const msg = JSON.stringify(payload)
  for (const client of wss.clients) {
    if (client.readyState === WebSocket.OPEN) {
      client.send(msg)
    }
  }
}

/** Save a world. The Studio keeps showing the open one unless this is it. */
function saveInBackground(next: WorldDocument) {
  saveWorldToDisk(next)
  revision += 1
}

function setWorld(next: WorldDocument, persist = true) {
  const parsed = WorldDocumentSchema.parse(next)
  if (persist) {
    saveWorldToDisk(parsed)
  }
  activeWorld = parsed
  revision += 1
  broadcast({
    type: 'world_update',
    world: activeWorld,
    validation: validateWorld(activeWorld),
  })
}

/** The Studio ignores names it does not know, so tell the sender instead. */
function unknownName({ action, bookmarkId, selectedId }: Record<string, unknown>): string | null {
  const { cameras, equipment } = activeWorld
  if (action === 'set_camera' && bookmarkId && !cameras.some((c) => c.id === bookmarkId)) {
    const known = cameras.map((c) => `${c.id} (${c.label})`).join(', ')
    return `There is no camera bookmark "${bookmarkId}". Bookmarks: ${known || 'none'}`
  }
  if (action === 'set_overlays' && selectedId && !equipment.some((e) => e.id === selectedId)) {
    return `There is no equipment "${selectedId}" in the open world`
  }
  return null
}

async function handleRequest(req: http.IncomingMessage, res: http.ServerResponse) {
  if (!isAllowedRequest(req)) {
    sendJson(res, 403, { ok: false, error: 'Only local clients may use the hub' })
    return
  }
  if (req.headers.origin) {
    res.setHeader('Access-Control-Allow-Origin', req.headers.origin)
    res.setHeader('Vary', 'Origin')
  }
  res.setHeader('Access-Control-Allow-Methods', 'GET, PUT, POST, OPTIONS')
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, If-Match')

  if (req.method === 'OPTIONS') {
    res.writeHead(204)
    res.end()
    return
  }

  if (req.method === 'GET' && req.url === '/api/worlds') {
    sendJson(res, 200, { worlds: listWorldFiles(), activeId: activeWorld.id })
    return
  }

  if (req.method === 'GET' && req.url === '/api/world') {
    sendJson(res, 200, {
      world: activeWorld,
      revision,
      validation: validateWorld(activeWorld),
    })
    return
  }

  // ?show=false saves an edit without switching the Studio to another world.
  if (req.method === 'PUT' && /^\/api\/world(\?show=false)?$/.test(req.url ?? '')) {
    const parsed = WorldDocumentSchema.parse(JSON.parse(await readBody(req)))
    const expected = req.headers['if-match']
    if (expected !== undefined && expected !== String(revision)) {
      sendJson(res, 409, { ok: false, error: 'World changed since it was read', revision })
      return
    }
    const shown = parsed.id === activeWorld.id || !req.url!.endsWith('?show=false')
    if (shown) setWorld(parsed, true)
    else saveInBackground(parsed)
    sendJson(res, 200, { ok: true, id: parsed.id, shown, revision })
    return
  }

  // The body is the file itself: /api/models?name=stand.step&up=z or ?name=hall.dxf&units=mm
  if (req.method === 'POST' && req.url?.startsWith('/api/models?')) {
    const query = new URL(req.url, HUB_URL).searchParams
    const data = await readBytes(req, MAX_MODEL_BYTES)
    try {
      const { name = '', ...options } = Object.fromEntries(query)
      sendJson(res, 200, { ok: true, ...(await addModel(name, data, options)) })
    } catch (err) {
      sendJson(res, 422, { ok: false, error: (err as Error).message })
    }
    return
  }

  if (req.method === 'POST' && req.url === '/api/viewer/command') {
    const cmd = JSON.parse(await readBody(req))
    const unknown = unknownName(cmd)
    if (unknown) {
      sendJson(res, 404, { ok: false, error: unknown })
      return
    }
    if (cmd.action === 'capture_screenshot') {
      if (wss.clients.size === 0) {
        sendJson(res, 503, { ok: false, error: 'No Studio viewport connected to Hub' })
        return
      }
      const requestId = `shot_${randomUUID()}`
      const filename = safePngName(cmd.filename, requestId)
      const saved = new Promise<string>((resolve, reject) => {
        pendingScreenshots.set(requestId, { filename, resolve, reject })
        setTimeout(() => {
          if (pendingScreenshots.delete(requestId)) {
            reject(new Error('Screenshot capture timed out'))
          }
        }, 8000)
      })
      // Hub-chosen fields go last so the caller's command cannot override them.
      broadcast({ ...cmd, type: 'viewer_command', requestId, filename })
      sendJson(res, 200, { ok: true, screenshotPath: await saved })
      return
    }

    broadcast({ ...cmd, type: 'viewer_command' })
    sendJson(res, 200, { ok: true, clients: wss.clients.size })
    return
  }

  sendJson(res, 404, { error: 'Not found' })
}

const server = http.createServer((req, res) => {
  handleRequest(req, res).catch((err) => {
    sendJson(res, 400, { ok: false, error: String(err) })
  })
})

const wss = new WebSocketServer({
  server,
  verifyClient: ({ req }: { req: http.IncomingMessage }) => isAllowedRequest(req),
})

wss.on('connection', (ws) => {
  const sendWorld = () =>
    ws.send(
      JSON.stringify({
        type: 'world_update',
        world: activeWorld,
        validation: validateWorld(activeWorld),
      })
    )
  sendWorld()

  ws.on('message', (data) => {
    try {
      const msg = JSON.parse(data.toString())
      if (msg.type === 'edit_world') {
        try {
          setWorld(applyWorldPatch(activeWorld, msg.patch), true)
        } catch (err) {
          sendWorld() // put the sender back on the real world
          throw err
        }
      } else if (msg.type === 'set_world' && msg.world) {
        // Whole-world replacement. Prefer edit_world, which keeps others' edits.
        setWorld(msg.world, true)
      } else if (msg.type === 'load_world' && typeof msg.worldId === 'string') {
        const loaded = loadWorldFromDisk(msg.worldId)
        setWorld(loaded, false)
      } else if (
        msg.type === 'screenshot_result' &&
        typeof msg.requestId === 'string' &&
        typeof msg.dataUrl === 'string'
      ) {
        const pending = pendingScreenshots.get(msg.requestId)
        if (pending) {
          pendingScreenshots.delete(msg.requestId)
          try {
            const base64 = msg.dataUrl.replace(/^data:image\/png;base64,/, '')
            const png = Buffer.from(base64, 'base64')
            if (!png.subarray(0, PNG_SIGNATURE.length).equals(PNG_SIGNATURE)) {
              throw new Error('Screenshot data is not a PNG')
            }
            fs.mkdirSync(PREVIEWS_DIR, { recursive: true })
            // Use the name the hub chose, never one sent back by the client.
            const outPath = path.join(PREVIEWS_DIR, pending.filename)
            fs.writeFileSync(outPath, png)
            pending.resolve(outPath)
          } catch (err) {
            pending.reject(err as Error)
          }
        }
      }
    } catch (err) {
      ws.send(JSON.stringify({ type: 'error', message: String(err) }))
    }
  })
})

server.listen(HUB_PORT, '127.0.0.1', () => {
  console.log(
    `[ForgeWorld Hub] Live HTTP/WebSocket sync listening on http://127.0.0.1:${HUB_PORT}`
  )
  console.log(`[ForgeWorld Hub] Active world: ${activeWorld.id} (${activeWorld.name})`)
})
