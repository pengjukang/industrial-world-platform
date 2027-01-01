import http from 'node:http'
import { WebSocket, WebSocketServer } from 'ws'

/**
 * Everything that can be reached from another machine. What is not listed does not exist there.
 * `role` is the least a person needs.
 */
const PAGES = [
  { path: /^\/$/, to: 'studio', role: 'view', page: true },
  { path: /^\/(assets|models|uploads)\/[^/]+$/, to: 'studio', role: 'view' },
  { path: /^\/api\/worlds?$/, to: 'hub', role: 'view' },
  { path: /^\/api\/models$/, to: 'hub', role: 'operate', method: 'POST' },
  { path: /^\/api\/coils(\/[^/]+)?$/, to: 'sim', role: 'view' },
  { path: /^\/api\/(sst|system)-tests(\/[^/]+)?$/, to: 'sim', role: 'view' },
  { path: /^\/api\/stability\/plots\/[\d-]+\/[a-z_]+$/, to: 'sim', role: 'view' },
  { path: /^\/api\/plots\/[\d-]+$/, to: 'sim', role: 'view' },
  { path: /^\/api\/work-orders$/, to: 'sim', role: 'view' },
  { path: /^\/api\/work-orders\/\d+\/close$/, to: 'sim', role: 'operate', method: 'POST' },
  { path: /^\/api\/(action-log|agent-limits)$/, to: 'sim', role: 'operate' },
  { path: /^\/api\/reports\/[a-z\d-]+\.(docx|pdf)$/, to: 'sim', role: 'view' },
  { path: /^\/api\/detector$/, to: 'sim', role: 'view' },
  { path: /^\/api\/detector$/, to: 'sim', role: 'operate', method: 'POST' },
  { path: /^\/hmi$/, to: 'sim', role: 'operate' },
  { path: /^\/hmi\/publisher\.js$/, to: 'sim', role: 'operate', script: true },
]
const SOCKETS = {
  // Viewers get only these messages, and nothing they send is passed on.
  '/ws/hub': { to: 'hub', role: 'view', shown: 'world_update' },
  '/ws/telemetry': { to: 'sim', role: 'view', shown: 'telemetry', skippable: true },
  '/ws/source': { to: 'sim', role: 'operate' },
  '/ws/agent': { to: 'agent', role: 'operate' },
}
const ROLES = ['view', 'operate']
const allows = (has, needed) => ROLES.indexOf(has) >= ROLES.indexOf(needed)

const MAX_MESSAGE = 64 * 1024 * 1024
const MAX_WAITING = 200
/** A slow connection skips live values instead of falling further and further behind. */
const SLOW_BYTES = 1024 * 1024
const CHECK_MS = 5000
const PING_MS = 30_000

/** Tells browsers what the pages may do. Only our own pages may show ours in a frame. */
const SAFETY_HEADERS = {
  'Content-Security-Policy': "frame-ancestors 'self'",
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'no-referrer',
}
const PASSED_ON = ['content-type', 'content-length', 'if-none-match']
const PASSED_BACK = ['content-type', 'content-length', 'content-disposition', 'etag', 'cache-control']

const escapeHtml = (text) =>
  text.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`)

/**
 * The entrance for other machines. Tailscale Serve, on this machine, does HTTPS and the login, and
 * says who it is in a header that visitors cannot set themselves. The services behind keep
 * accepting this machine only.
 *
 * @param {{ access: import('./access.mjs').Access, ports: Record<string, number> }} options
 */
export function createGateway({ access, ports, checkMs = CHECK_MS }) {
  /** The person behind a request, or why it is refused. */
  function admit(req, changes) {
    const host = access.host()
    if (!host) return { status: 503, reason: access.problem }
    // Blocks other names that a web page may have pointed at this machine.
    if (req.headers.host?.toLowerCase() !== host) return { status: 403, reason: 'Unknown address' }
    // Funnel would open the page to the whole internet, without a login.
    if (req.headers['tailscale-funnel-request']) return { status: 403, reason: 'Not open to the internet' }
    if (req.headers['x-forwarded-proto'] !== 'https') return { status: 403, reason: 'Only over HTTPS' }
    const login = req.headers['tailscale-user-login']
    if (!login) return { status: 401, reason: 'Sign in to Tailscale first' }
    const role = access.role(login)
    if (!role) return { status: 403, reason: `${login} has no access to this mill` }
    // Blocks other web pages from acting in the name of a person who is signed in.
    const { origin } = req.headers
    if (origin === undefined ? changes : origin !== `https://${host}`) {
      return { status: 403, reason: 'Not from this page' }
    }
    return { login, role }
  }

  function pathOf(req) {
    const url = req.url ?? ''
    // Encoded dots and slashes could mean another path to the service behind.
    if (!url.startsWith('/') || url.startsWith('//') || /%2e|%2f|%5c|%00|\\/i.test(url.split('?')[0])) return null
    const { pathname, search } = new URL(url, 'http://gateway')
    return { pathname, search }
  }

  function refuse(res, status, reason) {
    res.writeHead(status, { ...SAFETY_HEADERS, 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' })
    res.end(reason)
  }

  function handle(req, res) {
    if (req.url === '/health' && req.headers.host?.startsWith('127.0.0.1:')) {
      res.end('ok')
      return
    }
    const method = req.method === 'HEAD' ? 'GET' : req.method
    const visitor = admit(req, method !== 'GET')
    if (!visitor.role) return refuse(res, visitor.status, visitor.reason)
    const target = pathOf(req)
    const page = target && PAGES.find((p) => p.path.test(target.pathname) && (p.method ?? 'GET') === method)
    if (!page) return refuse(res, 404, 'Not found')
    if (!allows(visitor.role, page.role)) return refuse(res, 403, 'You can view this mill, but not operate it')

    const headers = { host: `127.0.0.1:${ports[page.to]}` }
    // The two texts below differ per person or connection, so they are always sent whole.
    const edited = page.page || page.script
    for (const name of PASSED_ON) {
      if (req.headers[name] && !(edited && name === 'if-none-match')) headers[name] = req.headers[name]
    }
    const upstream = http.request(
      { host: '127.0.0.1', port: ports[page.to], method: edited ? 'GET' : req.method, path: target.pathname + target.search, headers },
      (answer) => {
        const back = {}
        for (const name of PASSED_BACK) if (answer.headers[name]) back[name] = answer.headers[name]
        Object.assign(back, SAFETY_HEADERS)
        if (!edited || answer.statusCode !== 200) {
          res.writeHead(answer.statusCode, back)
          answer.pipe(res)
          answer.on('error', () => res.destroy())
          return
        }
        const chunks = []
        answer.on('data', (chunk) => chunks.push(chunk))
        answer.on('error', () => res.destroy())
        answer.on('end', () => {
          let text = Buffer.concat(chunks).toString('utf8')
          if (page.page) {
            const who = escapeHtml(JSON.stringify(visitor))
            text = text.replace('<head>', () => `<head><meta name="forgeworld-visitor" content="${who}">`)
          } else {
            // Changing the script itself would start a new campaign in the running mill.
            text = text.replaceAll('ws://${location.host}', 'wss://${location.host}')
          }
          delete back.etag
          back['content-length'] = Buffer.byteLength(text)
          back['cache-control'] = 'no-store'
          res.writeHead(200, back)
          res.end(req.method === 'HEAD' ? undefined : text)
        })
      }
    )
    upstream.on('error', () => {
      if (res.headersSent) res.destroy()
      else refuse(res, 502, 'This part of ForgeWorld is not running')
    })
    res.on('close', () => upstream.destroy())
    req.pipe(upstream)
  }

  const server = http.createServer((req, res) => {
    try {
      handle(req, res)
    } catch (err) {
      console.error('[ForgeWorld Gateway]', err)
      if (!res.headersSent) refuse(res, 400, 'Bad request')
    }
  })

  const wss = new WebSocketServer({ noServer: true, maxPayload: MAX_MESSAGE })
  /** Every open connection and whom it belongs to. */
  const open = new Map()

  server.on('upgrade', (req, socket, head) => {
    socket.on('error', () => socket.destroy())
    let status = 0
    let visitor
    let route
    try {
      visitor = admit(req, true)
      route = SOCKETS[pathOf(req)?.pathname]
      status = !visitor.role ? visitor.status : !route ? 404 : !allows(visitor.role, route.role) ? 403 : 0
    } catch {
      status = 400
    }
    if (status) {
      socket.end(`HTTP/1.1 ${status} ${http.STATUS_CODES[status]}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n`)
      return
    }
    wss.handleUpgrade(req, socket, head, (client) => relay(client, route, new URL(req.url, 'http://gateway').pathname, visitor))
  })

  function relay(client, route, path, visitor) {
    const viewing = visitor.role === 'view'
    const upstream = new WebSocket(`ws://127.0.0.1:${ports[route.to]}${path}`, {
      maxPayload: MAX_MESSAGE,
      perMessageDeflate: false,
    })
    const connection = { ...visitor, alive: true }
    open.set(client, connection)
    const waiting = []
    const close = () => {
      open.delete(client)
      client.close()
      // Also ends a connection that is still being made
      upstream.terminate()
    }
    client.on('pong', () => (connection.alive = true))
    client.on('message', (data) => {
      if (viewing) {
        client.send(JSON.stringify({ type: 'error', message: 'You can view this mill, but not operate it' }))
      } else if (upstream.readyState === WebSocket.OPEN) upstream.send(data.toString())
      else if (waiting.length < MAX_WAITING) waiting.push(data.toString())
      else close()
    })
    upstream.on('open', () => waiting.splice(0).forEach((text) => upstream.send(text)))
    upstream.on('message', (data) => {
      if (client.readyState !== WebSocket.OPEN) return
      if (route.skippable && client.bufferedAmount > SLOW_BYTES) return
      if (client.bufferedAmount > MAX_MESSAGE) return close()
      const text = data.toString()
      if (viewing && JSON.parse(text).type !== route.shown) return
      client.send(text)
    })
    for (const end of [client, upstream]) {
      end.on('close', close)
      end.on('error', close)
    }
  }

  const checking = setInterval(() => {
    for (const [client, { login, role }] of open) {
      // Someone was removed or got another role. The page connects again if it still may.
      if (!access.host() || access.role(login) !== role) client.close(1008, 'Your access has changed')
    }
  }, checkMs)
  const pinging = setInterval(() => {
    for (const [client, connection] of open) {
      if (!connection.alive) {
        client.terminate()
        continue
      }
      connection.alive = false
      client.ping()
    }
  }, PING_MS)
  server.on('close', () => {
    clearInterval(checking)
    clearInterval(pinging)
    for (const client of open.keys()) client.terminate()
  })
  return server
}
