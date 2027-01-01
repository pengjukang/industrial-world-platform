import assert from 'node:assert/strict'
import { once } from 'node:events'
import fs from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import test, { after, before, beforeEach } from 'node:test'
import { WebSocket, WebSocketServer } from 'ws'
import { Access } from './access.mjs'
import { createGateway } from './gateway.mjs'

const HOST = 'mill.example.ts.net'
const OPERATOR = 'boss@example.com'
const VIEWER = 'guest@example.com'
const ROOT = path.join(import.meta.dirname, '..', '..')
const PUBLISHER = fs.readFileSync(path.join(ROOT, 'services', 'hsm-twin', 'publisher.js'), 'utf8')

const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'gateway-'))
const file = path.join(folder, 'access.json')
let written = 0
const allow = (rules) => {
  fs.writeFileSync(file, typeof rules === 'string' ? rules : JSON.stringify(rules))
  fs.utimesSync(file, 1000, 1000 + ++written) // always a new time, however fast the test
}
const everyone = { host: HOST, operators: [OPERATOR], viewers: [VIEWER] }

/** Stand-ins for the real services. They note everything that reaches them. */
let reached = []
const services = {}
const ports = {}
let gateway
let port

before(async () => {
  for (const name of ['hub', 'sim', 'agent', 'studio']) {
    const server = http.createServer(async (req, res) => {
      let body = ''
      for await (const chunk of req) body += chunk
      reached.push({ name, method: req.method, url: req.url, headers: req.headers, body })
      res.setHeader('content-type', 'text/html')
      res.setHeader('access-control-allow-origin', '*')
      res.end(req.url === '/hmi/publisher.js' ? PUBLISHER : `<html><head></head>${name}</html>`)
    })
    const wss = new WebSocketServer({ server })
    wss.on('connection', (ws, req) => {
      reached.push({ name, socket: req.url, headers: req.headers })
      ws.on('message', (data) => reached.push({ name, message: data.toString() }))
      for (const type of ['world_update', 'viewer_command', 'telemetry', 'error']) ws.send(JSON.stringify({ type }))
    })
    server.listen(0, '127.0.0.1')
    await once(server, 'listening')
    services[name] = { server, wss }
    ports[name] = server.address().port
  }
  gateway = createGateway({ access: new Access(file), ports, checkMs: 50 })
  gateway.listen(0, '127.0.0.1')
  await once(gateway, 'listening')
  port = gateway.address().port
})

beforeEach(() => {
  reached = []
  allow(everyone)
})

after(() => {
  gateway.close()
  gateway.closeAllConnections()
  for (const { server, wss } of Object.values(services)) {
    for (const client of wss.clients) client.terminate()
    server.close()
    server.closeAllConnections()
  }
  fs.rmSync(folder, { recursive: true })
})

/** The headers Tailscale Serve sends for a person. */
const as = (login, more = {}) => ({
  host: HOST,
  'x-forwarded-proto': 'https',
  ...(login && { 'tailscale-user-login': login }),
  ...more,
})
const fromPage = { origin: `https://${HOST}` }

function ask(url, headers, { method = 'GET', body } = {}) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: '127.0.0.1', port, path: url, method, headers }, async (res) => {
      let text = ''
      for await (const chunk of res) text += chunk
      resolve({ status: res.statusCode, headers: res.headers, text })
    })
    req.on('error', reject)
    req.end(body)
  })
}

/** Opens a WebSocket. `status` is 101, or why it was refused. */
function connect(url, headers) {
  const ws = new WebSocket(`ws://127.0.0.1:${port}${url}`, { headers })
  const got = []
  ws.on('message', (data) => got.push(JSON.parse(data.toString())))
  return new Promise((resolve) => {
    ws.on('open', () => resolve({ status: 101, ws, got }))
    ws.on('unexpected-response', (_, res) => resolve({ status: res.statusCode }))
    ws.on('error', () => {})
  })
}
const until = async (check) => {
  for (let i = 0; i < 100 && !check(); i++) await new Promise((r) => setTimeout(r, 20))
  assert.ok(check())
}
const pause = () => new Promise((r) => setTimeout(r, 150))

test('nobody gets in without a usable access file', async () => {
  fs.rmSync(file)
  assert.equal((await ask('/', as(OPERATOR))).status, 503)
  for (const wrong of ['{', '[]', '{}', { host: HOST }, { ...everyone, host: '*' }, { ...everyone, viewers: VIEWER }]) {
    allow(wrong)
    assert.equal((await ask('/', as(OPERATOR))).status, 503, JSON.stringify(wrong))
    assert.equal((await connect('/ws/hub', as(OPERATOR, fromPage))).status, 503)
  }
  assert.deepEqual(reached, [])
})

test('refuses people who are not signed in or not listed, and other ways in', async () => {
  const cases = {
    'no login': [as(null), 401],
    'a stranger': [as('stranger@example.com'), 403],
    'two logins at once': [as(`${OPERATOR}, ${VIEWER}`), 403],
    'another host name': [as(OPERATOR, { host: 'evil.example.com' }), 403],
    'this machine by address': [as(OPERATOR, { host: `127.0.0.1:${port}` }), 403],
    'no encryption': [as(OPERATOR, { 'x-forwarded-proto': 'http' }), 403],
    'the public internet': [as(OPERATOR, { 'tailscale-funnel-request': '?1' }), 403],
    'another web page': [as(OPERATOR, { origin: 'https://evil.example.com' }), 403],
  }
  for (const [name, [headers, status]] of Object.entries(cases)) {
    assert.equal((await ask('/', headers)).status, status, name)
    assert.equal((await connect('/ws/telemetry', { ...fromPage, ...headers })).status, status, name)
  }
  assert.deepEqual(reached, [])
})

test('another web page cannot act for someone who is signed in', async () => {
  assert.equal((await connect('/ws/hub', as(OPERATOR))).status, 403)
  assert.equal((await connect('/ws/hub', as(OPERATOR, { origin: 'null' }))).status, 403)
  assert.equal((await ask('/api/models?name=a.glb', as(OPERATOR), { method: 'POST', body: 'x' })).status, 403)
  assert.deepEqual(reached, [])
})

test('a viewer sees the plant and the coils', async () => {
  for (const [url, name] of [
    ['/', 'studio'], ['/assets/index-1.js', 'studio'], ['/models/coiler.glb', 'studio'], ['/uploads/a%20b.glb', 'studio'],
    ['/api/worlds', 'hub'], ['/api/world', 'hub'],
    ['/api/coils', 'sim'], ['/api/coils/2026-12-31T21%3A38%3A19.239Z-43', 'sim'],
    ['/api/work-orders', 'sim'], ['/api/detector', 'sim'], ['/api/reports/20270101-140000-power.pdf', 'sim'], ['/api/stability/plots/20270101-140000/nyquist', 'sim'], ['/api/plots/20270101-140000-1', 'sim'], ['/api/sst-tests', 'sim'], ['/api/sst-tests/SAG_60?keys=vbus&since=0', 'sim'],
  ]) {
    assert.equal((await ask(url, as(VIEWER))).status, 200, url)
    assert.equal(reached.at(-1).name, name, url)
  }
})

test('a viewer cannot operate anything', async () => {
  assert.equal((await ask('/hmi', as(VIEWER))).status, 403)
  assert.equal((await ask('/hmi/publisher.js', as(VIEWER))).status, 403)
  assert.equal((await ask('/api/models?name=a.glb', as(VIEWER, fromPage), { method: 'POST', body: 'x' })).status, 403)
  assert.notEqual((await ask('/api/work-orders', as(VIEWER, fromPage), { method: 'POST', body: '{}' })).status, 200)
  assert.notEqual((await ask('/api/sst-tests', as(VIEWER, fromPage), { method: 'POST', body: '{"action":"run"}' })).status, 200)
  assert.equal((await connect('/ws/source', as(VIEWER, fromPage))).status, 403)
  assert.equal((await connect('/ws/agent', as(VIEWER, fromPage))).status, 403)
  assert.deepEqual(reached, [])

  for (const [url, shown] of [['/ws/hub', 'world_update'], ['/ws/telemetry', 'telemetry']]) {
    const { ws, got } = await connect(url, as(VIEWER, fromPage))
    await until(() => got.length > 0)
    ws.send(JSON.stringify({ type: 'controls', patch: { running: false } }))
    ws.send(JSON.stringify({ type: 'load_world', worldId: 'tcm5_plant' }))
    ws.send(Buffer.from('not even text'))
    await until(() => got.length === 4)
    await pause()
    assert.deepEqual(got.map((m) => m.type), [shown, 'error', 'error', 'error'])
    ws.close()
  }
  assert.deepEqual(reached.filter((r) => 'message' in r), [])
})

test('an operator can use everything the Studio needs', async () => {
  for (const [url, name] of [['/ws/hub', 'hub'], ['/ws/telemetry', 'sim'], ['/ws/source', 'sim'], ['/ws/agent', 'agent']]) {
    const { ws, got } = await connect(url, as(OPERATOR.toUpperCase(), fromPage))
    ws.send('{"type":"early"}') // sent before the service behind has answered
    await until(() => got.length === 4 && reached.some((r) => r.name === name && r.message))
    assert.equal(reached.find((r) => r.message).message, '{"type":"early"}')
    ws.close()
    // The mill must notice at once that a remote HMI is gone.
    await until(() => services[name].wss.clients.size === 0)
    reached = []
  }
  assert.equal((await ask('/hmi', as(OPERATOR))).status, 200)
  for (const [url, body] of [['/api/detector', '{"action":"use"}'], ['/api/work-orders/3/close', undefined]]) {
    const command = { method: 'POST', body }
    assert.equal((await ask(url, as(OPERATOR, fromPage), command)).status, 200, url)
    assert.deepEqual([reached.at(-1).name, reached.at(-1).url], ['sim', url])
    assert.equal((await ask(url, as(OPERATOR), command)).status, 403, url) // not from our page
    assert.equal((await ask(url, as(VIEWER, fromPage), command)).status, 403, url)
  }
  // Orders are written by the agent, after an Allow
  assert.equal((await ask('/api/work-orders', as(OPERATOR, fromPage), { method: 'POST', body: '{}' })).status, 404)
  const upload = await ask('/api/models?name=a.glb&up=z', as(OPERATOR, fromPage), { method: 'POST', body: 'model' })
  assert.equal(upload.status, 200)
  assert.deepEqual([reached.at(-1).url, reached.at(-1).body], ['/api/models?name=a.glb&up=z', 'model'])
})

test('nothing else can be reached, not even by an operator', async () => {
  for (const url of [
    '/api/state', '/api/source/plant', '/api/viewer/command', '/api/world/tcm5_plant', '/docs', '/openapi.json', '/health',
    '/assets/../../package.json', '/assets/..%2f..%2fpackage.json', '/assets/%2e%2e/x', '/assets/..\\x', '//evil.example.com/',
    '/uploads/', 'http://evil.example.com/',
  ]) {
    assert.equal((await ask(url, as(OPERATOR))).status, 404, url)
  }
  for (const method of ['POST', 'PUT', 'DELETE', 'OPTIONS']) {
    assert.equal((await ask('/api/world', as(OPERATOR, fromPage), { method })).status, 404, method)
  }
  assert.equal((await connect('/ws/other', as(OPERATOR, fromPage))).status, 404)
  assert.deepEqual(reached, [])
})

test('the services see a request from this machine, without who asked', async () => {
  await ask('/api/world', as(OPERATOR, { ...fromPage, cookie: 'a=b', 'x-other': '1' }))
  const { ws } = await connect('/ws/hub', as(OPERATOR, fromPage))
  await until(() => reached.length === 2)
  ws.close()
  for (const { headers } of reached) {
    assert.equal(headers.host, `127.0.0.1:${ports.hub}`)
    for (const name of ['origin', 'cookie', 'x-other', 'tailscale-user-login']) assert.equal(headers[name], undefined)
  }
})

test('the page says who is looking, safely, and is never kept', async () => {
  const strange = `a"><script>alert('&')</script>@example.com`
  allow({ ...everyone, viewers: [VIEWER, strange] })
  const page = await ask('/', as(strange, { 'if-none-match': 'old' }))
  assert.ok(!page.text.includes('<script>'))
  const content = page.text.match(/<meta name="forgeworld-visitor" content="([^"]*)">/)[1]
  const decoded = content.replace(/&#(\d+);/g, (_, code) => String.fromCharCode(code))
  assert.deepEqual(JSON.parse(decoded), { login: strange, role: 'view' })
  assert.equal(page.headers['cache-control'], 'no-store')
  assert.match(page.headers['content-security-policy'], /frame-ancestors 'self'/)
  assert.equal(page.headers['access-control-allow-origin'], undefined)
})

test('the HMI connects over encryption, though its script is unchanged', async () => {
  const { text } = await ask('/hmi/publisher.js', as(OPERATOR))
  assert.ok(text.includes('new WebSocket(`wss://${location.host}/ws/source`)'))
  assert.ok(!text.includes('`ws://'))
})

test('removing a person or changing the role ends open connections', async () => {
  const guest = await connect('/ws/telemetry', as(VIEWER, fromPage))
  const boss = await connect('/ws/hub', as(OPERATOR, fromPage))
  allow({ ...everyone, viewers: [] })
  const [code] = await once(guest.ws, 'close')
  assert.equal(code, 1008)
  assert.equal(boss.ws.readyState, WebSocket.OPEN)
  assert.equal((await ask('/', as(VIEWER))).status, 403)
  allow({ ...everyone, operators: [], viewers: [OPERATOR] })
  await once(boss.ws, 'close')
  assert.equal((await connect('/ws/agent', as(OPERATOR, fromPage))).status, 403)
})

test('says so when a service behind is not running', async () => {
  const stopped = createGateway({ access: new Access(file), ports: { ...ports, hub: 1 } })
  stopped.listen(0, '127.0.0.1')
  await once(stopped, 'listening')
  const kept = port
  port = stopped.address().port
  try {
    assert.equal((await ask('/api/world', as(VIEWER))).status, 502)
    const { ws } = await connect('/ws/hub', as(VIEWER, fromPage))
    if (ws.readyState !== WebSocket.CLOSED) await once(ws, 'close')
  } finally {
    port = kept
    stopped.close()
    stopped.closeAllConnections()
  }
})
