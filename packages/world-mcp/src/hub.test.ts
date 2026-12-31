import assert from 'node:assert/strict'
import { spawn, type ChildProcess } from 'node:child_process'
import fs from 'node:fs'
import http from 'node:http'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { after, before, beforeEach, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { WorldDocumentSchema, diffWorld, type WorldDocument } from '@forgeworld/schema'
import { WebSocket } from 'ws'

// Runs the real hub and MCP server against temporary folders and a free port.
const DIST = path.dirname(fileURLToPath(import.meta.url))
const PNG = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3])

const root = fs.mkdtempSync(path.join(os.tmpdir(), 'forgeworld-test-'))
const worldsDir = path.join(root, 'worlds')
const previewsDir = path.join(root, 'assets', 'previews')
const uploadsDir = path.join(root, 'assets', 'uploads')
let port = 0
let env: Record<string, string>
let hub: ChildProcess
let mcp: Client

const tank = (id: string, x: number) => ({
  id,
  name: id,
  archetype: 'tank',
  position: [x, 0, 0],
})

function writeWorld(id: string) {
  const world = WorldDocumentSchema.parse({ id, name: id, equipment: [tank('t1', 0)] })
  fs.writeFileSync(path.join(worldsDir, `${id}.world.json`), JSON.stringify(world))
}

function readSaved(id: string): WorldDocument {
  return JSON.parse(fs.readFileSync(path.join(worldsDir, `${id}.world.json`), 'utf-8'))
}

function request(
  method: string,
  url: string,
  body?: unknown,
  headers: Record<string, string> = {}
): Promise<{ status: number; body: any }> {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: '127.0.0.1', port, method, path: url, headers }, (res) => {
      let text = ''
      res.on('data', (c) => (text += c))
      res.on('end', () => resolve({ status: res.statusCode ?? 0, body: JSON.parse(text) }))
    })
    req.on('error', reject)
    req.end(body === undefined ? undefined : JSON.stringify(body))
  })
}

async function startHub() {
  hub = spawn('node', [path.join(DIST, 'hub.js')], { env, stdio: ['ignore', 'pipe', 'inherit'] })
  await new Promise<void>((resolve, reject) => {
    hub.stdout!.once('data', () => resolve())
    hub.once('exit', (code) => reject(new Error(`hub exited with ${code}`)))
  })
}

async function stopHub() {
  if (hub.exitCode !== null || hub.signalCode !== null) return
  const exited = new Promise((resolve) => hub.once('exit', resolve))
  hub.kill()
  await exited
}

async function connectMcp() {
  mcp = new Client({ name: 'test', version: '1' })
  await mcp.connect(
    new StdioClientTransport({ command: 'node', args: [path.join(DIST, 'server.js')], env })
  )
}

async function call(name: string, args: Record<string, unknown> = {}) {
  const res = (await mcp.callTool({ name, arguments: args })) as any
  return { isError: Boolean(res.isError), text: res.content[0].text as string }
}

function openSocket(headers: Record<string, string> = {}): Promise<WebSocket> {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(`ws://127.0.0.1:${port}`, { headers })
    ws.once('open', () => resolve(ws))
    ws.once('error', reject)
  })
}

const positions = (w: WorldDocument) =>
  Object.fromEntries(w.equipment.map((e) => [e.id, e.position[0]]))

before(async () => {
  fs.mkdirSync(worldsDir, { recursive: true })
  port = await new Promise<number>((resolve) => {
    const probe = net.createServer().listen(0, '127.0.0.1', () => {
      const found = (probe.address() as net.AddressInfo).port
      probe.close(() => resolve(found))
    })
  })
  env = {
    PATH: process.env.PATH ?? '',
    FORGEWORLD_WORLDS_DIR: worldsDir,
    FORGEWORLD_PREVIEWS_DIR: previewsDir,
    FORGEWORLD_UPLOADS_DIR: uploadsDir,
    FORGEWORLD_HUB_PORT: String(port),
  }
})

beforeEach(async () => {
  await mcp?.close()
  if (hub) await stopHub()
  writeWorld('tcm5_plant')
  writeWorld('other')
  await startHub()
  await connectMcp()
})

after(async () => {
  await mcp?.close()
  await stopHub()
  fs.rmSync(root, { recursive: true, force: true })
})

test('hub refuses foreign origins and hosts, and allows the local Studio', async () => {
  const get = (headers: Record<string, string>) =>
    request('GET', '/api/world', undefined, headers).then((r) => r.status)
  assert.equal(await get({ Origin: 'http://evil.example' }), 403)
  assert.equal(await get({ Origin: 'http://localhost.evil.example' }), 403)
  assert.equal(await get({ Origin: 'null' }), 403)
  assert.equal(await get({ Host: 'evil.example' }), 403)
  assert.equal(await get({ Origin: 'http://localhost:5174' }), 200)
  assert.equal(await get({}), 200)

  await assert.rejects(openSocket({ Origin: 'http://evil.example' }), /403|401/)
  ;(await openSocket({ Origin: 'http://127.0.0.1:5174' })).close()
})

test('hub opens the configured world when it starts', async () => {
  await stopHub()
  env.FORGEWORLD_START_WORLD = 'other'
  try {
    await startHub()
  } finally {
    delete env.FORGEWORLD_START_WORLD
  }
  assert.equal((await request('GET', '/api/world')).body.world.id, 'other')
})

test('hub listens on loopback only', async (t) => {
  const lan = Object.values(os.networkInterfaces())
    .flat()
    .find((a) => a && a.family === 'IPv4' && !a.internal)
  if (!lan) return t.skip('no external network interface')
  await assert.rejects(
    new Promise((resolve, reject) => {
      const s = net.connect(port, lan.address, () => resolve(s.destroy()))
      s.on('error', reject)
    }),
    /ECONNREFUSED/
  )
})

test('screenshots are PNGs that stay inside the previews folder', async () => {
  const ws = await openSocket()
  let reply = PNG
  ws.on('message', (data) => {
    const msg = JSON.parse(data.toString())
    if (msg.action !== 'capture_screenshot') return
    ws.send(
      JSON.stringify({
        type: 'screenshot_result',
        requestId: msg.requestId,
        filename: '../../escaped.png',
        dataUrl: `data:image/png;base64,${reply.toString('base64')}`,
      })
    )
  })
  const capture = (filename: string) =>
    request('POST', '/api/viewer/command', { action: 'capture_screenshot', filename })

  const ok = await capture('../../PWNED.txt')
  assert.equal(ok.body.screenshotPath, path.join(previewsDir, 'PWNED_txt.png'))
  assert.deepEqual(fs.readFileSync(ok.body.screenshotPath), PNG)

  reply = Buffer.from('not a png')
  assert.equal((await capture('bad.png')).status, 400)
  assert.deepEqual(fs.readdirSync(previewsDir), ['PWNED_txt.png'])
  assert.deepEqual(fs.readdirSync(root).sort(), ['assets', 'worlds'])
  ws.close()
})

test('hub rejects a write based on an outdated revision', async () => {
  const { world, revision } = (await request('GET', '/api/world')).body
  const put = () => request('PUT', '/api/world', world, { 'If-Match': String(revision) })
  assert.equal((await put()).status, 200)
  assert.equal((await put()).status, 409)
})

test('MCP edits keep changes made in the Studio', async () => {
  await call('get_world_summary')
  const { world } = (await request('GET', '/api/world')).body
  world.equipment[0].position = [99, 0, 0]
  await request('PUT', '/api/world', world)

  await call('add_equipment', { id: 't2', name: 't2', archetype: 'tank', x: 20, z: 0 })
  assert.deepEqual(positions(readSaved('tcm5_plant')), { t1: 99, t2: 20 })
})

test('parallel MCP and Studio-side edits are all kept', async () => {
  const ids = Array.from({ length: 8 }, (_, i) => `p${i}`)
  const mcpEdits = ids.map((id, i) =>
    call('add_equipment', { id, name: id, archetype: 'tank', x: 10 * (i + 1), z: 0 })
  )
  // A second writer that also respects revisions, competing with the MCP server.
  const otherEdits = (async () => {
    for (let n = 0; n < 5; ) {
      const { world, revision } = (await request('GET', '/api/world')).body
      world.equipment.push(WorldDocumentSchema.parse({
        id: 'x', name: 'x', equipment: [tank(`h${n}`, -10 * (n + 1))],
      }).equipment[0])
      const res = await request('PUT', '/api/world', world, { 'If-Match': String(revision) })
      if (res.status === 200) n++
      await new Promise((r) => setTimeout(r, 5))
    }
  })()
  const results = await Promise.all(mcpEdits)
  await otherEdits
  assert.ok(results.every((r) => !r.isError), JSON.stringify(results.filter((r) => r.isError)))
  assert.equal(readSaved('tcm5_plant').equipment.length, 1 + 8 + 5)
})

test('Studio patches based on an old view keep an agent edit made meanwhile', async () => {
  const { world } = (await request('GET', '/api/world')).body
  await call('add_equipment', { id: 'agent', name: 'agent', archetype: 'tank', x: 30, z: 0 })

  const ws = await openSocket()
  const next = (type: string) =>
    new Promise<any>((resolve) => {
      const listen = (data: unknown) => {
        const msg = JSON.parse(String(data))
        if (msg.type !== type) return
        ws.off('message', listen)
        resolve(msg)
      }
      ws.on('message', listen)
    })
  const moved = {
    ...world,
    equipment: [{ ...world.equipment[0], position: [55, 0, 0] }],
  }
  const patch = diffWorld(world, moved)
  ws.send(JSON.stringify({ type: 'edit_world', patch }))
  while (positions((await next('world_update')).world).t1 !== 55);
  assert.deepEqual(positions(readSaved('tcm5_plant')), { t1: 55, agent: 30 })

  ws.send(JSON.stringify({ type: 'edit_world', patch: { ...patch, worldId: 'other' } }))
  assert.match((await next('error')).message, /"tcm5_plant" is open/)
  ws.close()
})

test('MCP tools describe their inputs', async () => {
  const { tools } = await mcp.listTools()
  const add = tools.find((t) => t.name === 'add_equipment')!
  assert.ok(add.inputSchema.required?.includes('archetype'))
  assert.equal((add.inputSchema.properties as any).x.type, 'number')
})

test('an invalid MCP edit fails alone and changes nothing', async () => {
  for (const running of [true, false]) {
    if (!running) await stopHub()
    const saved = readSaved('tcm5_plant')
    const bad = await call('connect_flow', {
      id: 'f', name: 'f', kind: 'pipe', fromEquipmentId: 't1', toEquipmentId: 't1', width: -1,
    })
    assert.equal(bad.isError, true)
    assert.deepEqual(readSaved('tcm5_plant').flows, saved.flows)

    const x = running ? 5 : 6
    assert.equal((await call('move_equipment', { id: 't1', x, z: 0 })).isError, false)
    assert.equal(positions(readSaved('tcm5_plant')).t1, x)
  }
})

test('equipment tools never replace, drop or pretend', async () => {
  const saved = readSaved('tcm5_plant')
  const at = (id: string) => readSaved('tcm5_plant').equipment.find((e: any) => e.id === id)?.position
  const line = (lineId: string, id: string) =>
    call('layout_process_line', {
      lineId, startX: 200, startZ: 0, items: [{ id, name: id, archetype: 'tank' }],
    })
  const refusals: [Promise<{ isError: boolean; text: string }>, RegExp][] = [
    [call('add_equipment', { id: 't1', name: 'x', archetype: 'tank', x: 90, z: 0 }), /already exists/],
    [line('new_line', 't1'), /outside line "new_line": t1/],
    [call('remove_equipment', { id: 'nope' }), /not found/],
  ]
  for (const [result, reason] of refusals) {
    const { isError, text } = await result
    assert.equal(isError, true)
    assert.match(text, reason)
  }
  assert.deepEqual(readSaved('tcm5_plant').equipment, saved.equipment)

  const bay = { id: 'bay', name: 'bay', x: 0, z: 0 }
  assert.equal((await call('add_building', bay)).isError, false)
  assert.equal((await call('add_building', bay)).isError, true)
  assert.equal((await call('add_building', { ...bay, overwrite: true })).isError, false)

  await call('add_equipment', { id: 'high', name: 'high', archetype: 'tank', x: 300, y: 4, z: 0 })
  await call('move_equipment', { id: 'high', x: 310, z: 1 })
  assert.deepEqual(at('high'), [310, 4, 1])
  await call('move_equipment', { id: 'high', x: 310, y: 0, z: 1 })
  assert.deepEqual(at('high'), [310, 0, 1])
  assert.equal((await call('remove_equipment', { id: 'high' })).isError, false)
  assert.equal(at('high'), undefined)

  // A line can be laid out again.
  assert.equal((await line('new_line', 'l1')).isError, false)
  assert.equal((await line('new_line', 'l1')).isError, false)
})

test('MCP starts on the open world and stays on its world after a hub restart', async () => {
  await request('PUT', '/api/world', readSaved('other'))
  assert.equal(JSON.parse((await call('get_world_summary')).text).id, 'other')

  await stopHub()
  await startHub() // reopens tcm5_plant
  await call('move_equipment', { id: 't1', x: 7, z: 0 })
  assert.equal(positions(readSaved('other')).t1, 7)
  assert.equal(positions(readSaved('tcm5_plant')).t1, 0)
  // The Studio stays on the world that is open there.
  assert.equal((await request('GET', '/api/world')).body.world.id, 'tcm5_plant')
})

test('an agent changes the open world only when it opens one', async () => {
  const open = async () => (await request('GET', '/api/world')).body.world.id
  assert.equal(JSON.parse((await call('load_world', { worldId: 'other' })).text).loaded, 'other')
  assert.equal(await open(), 'other')

  // Someone picks another world in the Studio; the agent keeps editing its own.
  const ws = await openSocket()
  ws.send(JSON.stringify({ type: 'load_world', worldId: 'tcm5_plant' }))
  while ((await open()) !== 'tcm5_plant');
  const { revision } = (await request('GET', '/api/world')).body
  const res = JSON.parse((await call('move_equipment', { id: 't1', x: 7, z: 0 })).text)
  assert.deepEqual([res.worldId, res.shownInStudio], ['other', false])
  assert.equal(await open(), 'tcm5_plant')
  assert.equal(positions(readSaved('other')).t1, 7)

  // A background save also counts as a change, so other writers notice it.
  const stale = await request('PUT', '/api/world', readSaved('other'), { 'If-Match': String(revision) })
  assert.equal(stale.status, 409)
  ws.close()
})

test('importing a floorplan never replaces a world by accident', async () => {
  const plan = (id: string) => JSON.stringify({ id, name: 'New', bays: [], equipment: [] })
  for (const running of [true, false]) {
    if (!running) await stopHub()
    const refused = await call('import_floorplan_json', { floorplanJson: plan('other') })
    assert.equal(refused.isError, true)
    assert.match(refused.text, /already exists/)
    assert.equal(readSaved('other').equipment.length, 1)
  }
  await startHub()

  const added = await call('import_floorplan_json', { floorplanJson: plan('brand_new') })
  assert.equal(JSON.parse(added.text).shownInStudio, true)
  fs.rmSync(path.join(worldsDir, 'brand_new.world.json'))

  await call('import_floorplan_json', { floorplanJson: plan('other'), overwrite: true })
  assert.equal(readSaved('other').equipment.length, 0)
})

test('a camera bookmark or machine that does not exist is refused, not ignored', async () => {
  const { body } = await request('GET', '/api/world')
  const camera = { id: 'overview', label: 'Overview', position: [1, 2, 3], target: [0, 0, 0] }
  await request('PUT', '/api/world', { ...body.world, cameras: [camera] })
  const send = (cmd: object) => request('POST', '/api/viewer/command', cmd)

  const wrong = await send({ action: 'set_camera', bookmarkId: 'made_up' })
  assert.equal(wrong.body.ok, false)
  assert.match(wrong.body.error, /overview \(Overview\)/)
  assert.equal((await send({ action: 'set_overlays', selectedId: 'made_up' })).body.ok, false)

  assert.equal((await send({ action: 'set_camera', bookmarkId: 'overview' })).body.ok, true)
  assert.equal((await send({ action: 'set_camera', bookmarkId: null, position: [0, 1, 2] })).body.ok, true)
  assert.equal((await send({ action: 'set_overlays', selectedId: '' })).body.ok, true)
})

/** The parts of a GLB that say where the model is and what colours it has. */
function readGlb(url: string) {
  const file = fs.readFileSync(path.join(uploadsDir, decodeURIComponent(path.basename(url))))
  const gltf = JSON.parse(file.toString('utf-8', 20, 20 + file.readUInt32LE(12)))
  const boxes = gltf.meshes[0].primitives.map((p: any) => gltf.accessors[p.attributes.POSITION])
  const edge = (pick: (...v: number[]) => number, side: 'min' | 'max') =>
    [0, 1, 2].map((k) => Number(pick(...boxes.map((b: any) => b[side][k])).toFixed(3)) + 0)
  return {
    min: edge(Math.min, 'min'),
    max: edge(Math.max, 'max'),
    colors: gltf.materials.map((m: any) =>
      m.pbrMetallicRoughness.baseColorFactor.map((c: number) => Number(c.toFixed(2)))
    ),
  }
}

function upload(name: string, body: Buffer, options: Record<string, string> = {}): Promise<{ status: number; body: any }> {
  return new Promise((resolve, reject) => {
    const query = new URLSearchParams({ name, ...options })
    const req = http.request({ host: '127.0.0.1', port, method: 'POST', path: `/api/models?${query}` }, (res) => {
      let text = ''
      res.on('data', (c) => (text += c))
      res.on('end', () => resolve({ status: res.statusCode ?? 0, body: JSON.parse(text) }))
    })
    req.on('error', reject)
    req.end(body)
  })
}

const sample = (name: string) => fs.readFileSync(path.resolve(DIST, '..', 'test', name))

test('a STEP assembly becomes a model in metres that stands on the floor', async () => {
  // A 2 x 1 x 0.5 m grey base with two red posts, 1.5 m high, drawn in mm away from the origin.
  const { body } = await upload('Mill frame.STEP', sample('frame.step'))
  assert.equal(body.url, '/uploads/Mill_frame.glb')
  const model = readGlb(body.url)
  assert.deepEqual(model.min, [-1, 0, -0.5])
  assert.deepEqual(model.max, [1, 2, 0.5])
  assert.deepEqual(model.colors, [[0.21, 0.21, 0.21, 1], [1, 0, 0, 1]])

  // The same file again is the same model. Another one never replaces it.
  assert.equal((await upload('Mill frame.STEP', sample('frame.step'))).body.url, body.url)
  const yUp = (await upload('Mill frame.STEP', sample('frame.step'), { up: 'y' })).body.url
  assert.equal(yUp, '/uploads/Mill_frame-2.glb')
  assert.deepEqual(readGlb(yUp).max, [1, 1, 1])
  assert.deepEqual(readGlb(body.url).max, [1, 2, 0.5])
})

test('IGES and GLB files work, and names stay inside the folder', async () => {
  const { body } = await upload('../../轧机.igs', sample('box.igs'))
  assert.equal(decodeURIComponent(body.url), '/uploads/_轧机.glb')
  assert.deepEqual(readGlb(body.url).max, [1, 0.5, 0.5])
  const glb = fs.readFileSync(path.join(uploadsDir, '_轧机.glb'))
  assert.equal((await upload('copy.glb', glb)).body.url, '/uploads/copy.glb')
})

test('files that are not models are refused and leave nothing behind', async () => {
  const before = fs.readdirSync(uploadsDir).sort()
  for (const [name, reason] of [
    ['bad.step', /not a readable STEP/],
    ['bad.glb', /not a complete GLB/],
    ['part.sldprt', /Use a STEP/],
    ['step', /Use a STEP/],
  ] as const) {
    const res = await upload(name, Buffer.from('this is not a model at all'))
    assert.equal(res.status, 422)
    assert.match(res.body.error, reason)
  }
  assert.deepEqual(fs.readdirSync(uploadsDir).sort(), before)
  assert.equal((await request('POST', '/api/models?name=a.glb', undefined, { Origin: 'https://evil.example' })).status, 403)
})

test('a DXF drawing becomes lines on the floor, in metres', async () => {
  // Drawn in mm, 350 km from the origin: a 40 x 20 m hall, machines in nested and mirrored blocks,
  // curves, text and a dimension 2 m below the hall. Layers that are off or frozen reach 500 m out.
  const { body } = await upload('Hall 1.dxf', sample('hall.dxf'))
  assert.equal(body.url, '/uploads/Hall_1.glb')
  assert.equal(body.drawing.units, 'mm')
  assert.deepEqual(body.drawing.skipped, {})
  assert.equal(body.drawing.unreadableTexts, 0)
  const [width, depth] = body.drawing.size
  assert.ok(Math.abs(width - 40.5) < 0.1 && Math.abs(depth - 22.25) < 0.1, `${width} x ${depth}`)
  const { min, max } = readGlb(body.url)
  assert.ok(Math.abs(max[0] - width / 2) < 0.002 && Math.abs(min[0] + width / 2) < 0.002)
  assert.equal(max[1], 0)
})

const dxf = (...rows: (string | number)[]) =>
  Buffer.from([0, 'SECTION', 2, 'ENTITIES', ...rows, 0, 'ENDSEC', 0, 'EOF'].join('\r\n'))

test('drawings without units ask for them, and other files are refused', async () => {
  const line = dxf(0, 'LINE', 8, '0', 10, 0, 20, 0, 11, 3, 21, 4)
  const unknown = await upload('line.dxf', line)
  assert.equal(unknown.status, 422)
  assert.match(unknown.body.error, /does not say which units/)
  assert.deepEqual((await upload('line.dxf', line, { units: 'm' })).body.drawing.size, [3, 4])
  for (const [name, data, reason] of [
    ['a.dxf', Buffer.from('not a drawing'), /not a DXF/],
    ['b.dxf', dxf(), /no visible lines/],
    ['c.dwg', Buffer.from('AC1032'), /Save the drawing as DXF/],
  ] as const) {
    assert.match((await upload(name, data, { units: 'm' })).body.error, reason)
  }
})

test('parts of a drawing point the right way', async () => {
  const at = async (...rows: (string | number)[]) => {
    const { body } = await upload('part.dxf', dxf(...rows), { units: 'm' })
    return body.drawing.size.map((v: number) => Number(v.toFixed(1)))
  }
  // A quarter circle, over the 0 degree line and with the long way round.
  assert.deepEqual(await at(0, 'ARC', 10, 0, 20, 0, 40, 10, 50, 315, 51, 45), [2.9, 14.1])
  assert.deepEqual(await at(0, 'ARC', 10, 0, 20, 0, 40, 10, 50, 45, 51, 315), [17.1, 20])
  // A polyline side with bulge 1 is half a circle.
  assert.deepEqual(await at(0, 'LWPOLYLINE', 70, 0, 10, 0, 20, 0, 42, 1, 10, 10, 20, 0), [10, 5])
  // An old polyline keeps its points in entities of their own.
  const vertex = (x: number, y: number) => [0, 'VERTEX', 10, x, 20, y]
  assert.deepEqual(await at(0, 'POLYLINE', 66, 1, 70, 1, ...vertex(0, 0), ...vertex(6, 0), ...vertex(6, 2), 0, 'SEQEND'), [6, 2])
})
