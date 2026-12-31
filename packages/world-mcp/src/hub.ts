import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { WebSocketServer, WebSocket } from 'ws'
import {
  WorldDocumentSchema,
  validateWorld,
  type WorldDocument,
} from '@forgeworld/schema'
import {
  DEFAULT_WORLD_ID,
  HUB_PORT,
  listWorldFiles,
  loadWorldFromDisk,
  saveWorldToDisk,
} from './store.js'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const PREVIEWS_DIR = path.resolve(__dirname, '..', '..', '..', 'assets', 'previews')

let activeWorld: WorldDocument = loadWorldFromDisk(DEFAULT_WORLD_ID)
const pendingScreenshots = new Map<
  string,
  { resolve: (filePath: string) => void; reject: (err: Error) => void }
>()

function broadcast(payload: unknown) {
  const msg = JSON.stringify(payload)
  for (const client of wss.clients) {
    if (client.readyState === WebSocket.OPEN) {
      client.send(msg)
    }
  }
}

function setWorld(next: WorldDocument, persist = true) {
  activeWorld = WorldDocumentSchema.parse(next)
  if (persist) {
    saveWorldToDisk(activeWorld)
  }
  broadcast({
    type: 'world_update',
    world: activeWorld,
    validation: validateWorld(activeWorld),
  })
}

const server = http.createServer((req, res) => {
  res.setHeader('Access-Control-Allow-Origin', '*')
  res.setHeader('Access-Control-Allow-Methods', 'GET, PUT, POST, OPTIONS')
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type')

  if (req.method === 'OPTIONS') {
    res.writeHead(204)
    res.end()
    return
  }

  if (req.method === 'GET' && req.url === '/api/worlds') {
    res.writeHead(200, { 'Content-Type': 'application/json' })
    res.end(JSON.stringify({ worlds: listWorldFiles(), activeId: activeWorld.id }))
    return
  }

  if (req.method === 'GET' && req.url === '/api/world') {
    res.writeHead(200, { 'Content-Type': 'application/json' })
    res.end(
      JSON.stringify({
        world: activeWorld,
        validation: validateWorld(activeWorld),
      })
    )
    return
  }

  if (req.method === 'PUT' && req.url === '/api/world') {
    let body = ''
    req.on('data', (chunk) => {
      body += chunk.toString()
    })
    req.on('end', () => {
      try {
        const parsed = WorldDocumentSchema.parse(JSON.parse(body))
        setWorld(parsed, true)
        res.writeHead(200, { 'Content-Type': 'application/json' })
        res.end(JSON.stringify({ ok: true, id: activeWorld.id }))
      } catch (err) {
        res.writeHead(400, { 'Content-Type': 'application/json' })
        res.end(JSON.stringify({ ok: false, error: String(err) }))
      }
    })
    return
  }

  if (req.method === 'POST' && req.url === '/api/viewer/command') {
    let body = ''
    req.on('data', (chunk) => {
      body += chunk.toString()
    })
    req.on('end', async () => {
      try {
        const cmd = JSON.parse(body)
        if (cmd.action === 'capture_screenshot') {
          if (wss.clients.size === 0) {
            res.writeHead(503, { 'Content-Type': 'application/json' })
            res.end(JSON.stringify({ ok: false, error: 'No Studio viewport connected to Hub' }))
            return
          }
          const requestId = `shot_${Date.now()}`
          const filename = (cmd.filename || `${requestId}.png`).replace(/[^a-zA-Z0-9._-]/g, '_')
          const promise = new Promise<string>((resolve, reject) => {
            pendingScreenshots.set(requestId, { resolve, reject })
            setTimeout(() => {
              if (pendingScreenshots.has(requestId)) {
                pendingScreenshots.delete(requestId)
                reject(new Error('Screenshot capture timed out'))
              }
            }, 8000)
          })
          broadcast({ type: 'viewer_command', requestId, filename, ...cmd })
          const savedPath = await promise
          res.writeHead(200, { 'Content-Type': 'application/json' })
          res.end(JSON.stringify({ ok: true, screenshotPath: savedPath }))
          return
        }

        broadcast({ type: 'viewer_command', ...cmd })
        res.writeHead(200, { 'Content-Type': 'application/json' })
        res.end(JSON.stringify({ ok: true, clients: wss.clients.size }))
      } catch (err) {
        res.writeHead(400, { 'Content-Type': 'application/json' })
        res.end(JSON.stringify({ ok: false, error: String(err) }))
      }
    })
    return
  }

  res.writeHead(404, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify({ error: 'Not found' }))
})

const wss = new WebSocketServer({ server })

wss.on('connection', (ws) => {
  ws.send(
    JSON.stringify({
      type: 'world_update',
      world: activeWorld,
      validation: validateWorld(activeWorld),
    })
  )

  ws.on('message', (data) => {
    try {
      const msg = JSON.parse(data.toString())
      if (msg.type === 'set_world' && msg.world) {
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
          const base64 = msg.dataUrl.replace(/^data:image\/png;base64,/, '')
          fs.mkdirSync(PREVIEWS_DIR, { recursive: true })
          const outPath = path.join(PREVIEWS_DIR, msg.filename || `${msg.requestId}.png`)
          fs.writeFileSync(outPath, Buffer.from(base64, 'base64'))
          pending.resolve(outPath)
        }
      }
    } catch (err) {
      ws.send(JSON.stringify({ type: 'error', message: String(err) }))
    }
  })
})

server.listen(HUB_PORT, () => {
  console.log(
    `[ForgeWorld Hub] Live HTTP/WebSocket sync listening on http://127.0.0.1:${HUB_PORT}`
  )
  console.log(`[ForgeWorld Hub] Active world: ${activeWorld.id} (${activeWorld.name})`)
})
