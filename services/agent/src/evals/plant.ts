import { spawn, type ChildProcess } from 'node:child_process'
import fs from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import type { Api } from './cases.js'

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..', '..')
const SIM = path.join(REPO, 'services', 'sim-bridge')
/** Recorded results that questions are about. Everything else, such as the settings of a real plant, stays out of the copy. */
const RECORDED = ['sst_tests', 'system_tests', 'stability', 'sst_tuning.json', 'dcdc_tuning.json', 'pll_tuning.json', 'training/in_use', 'load_profiles']
const START_MS = 40_000

const freePort = () =>
  new Promise<number>((resolve, reject) => {
    const server = net.createServer().once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address() as net.AddressInfo
      server.close(() => resolve(port))
    })
  })

/** A hub and a simulation of its own, on free ports and with data in a temporary folder. The running services are never touched. */
export class TestPlant {
  readonly folder = fs.mkdtempSync(path.join(os.tmpdir(), 'forgeworld-evals-'))
  readonly has = new Set<string>()
  private sim: ChildProcess | null = null
  private hub: ChildProcess | null = null
  private simPort = 0

  async open() {
    const [simPort, hubPort] = [await freePort(), await freePort()]
    this.simPort = simPort
    const from = process.env.FORGEWORLD_SIM_DATA_DIR || path.join(SIM, 'data')
    for (const name of RECORDED) {
      if (!fs.existsSync(path.join(from, name))) continue
      fs.cpSync(path.join(from, name), path.join(this.folder, 'recorded', name), { recursive: true })
      this.has.add(name)
    }
    if (fs.existsSync(process.env.FORGEWORLD_LIBRARY || path.join(REPO, 'library', 'library.json'))) this.has.add('library')
    fs.cpSync(path.join(REPO, 'worlds'), path.join(this.folder, 'worlds'), { recursive: true })
    // The tool servers of the agent are started with these too.
    Object.assign(process.env, {
      FORGEWORLD_SIM_URL: `http://127.0.0.1:${simPort}`,
      FORGEWORLD_HUB_URL: `http://127.0.0.1:${hubPort}`,
      FORGEWORLD_HUB_PORT: String(hubPort),
      FORGEWORLD_WORLDS_DIR: path.join(this.folder, 'worlds'),
      FORGEWORLD_PREVIEWS_DIR: path.join(this.folder, 'previews'),
      FORGEWORLD_START_WORLD: 'ai_datacenter',
      FORGEWORLD_TOOL_LOG: 'off',
    })
    this.hub = this.start('node', [path.join(REPO, 'packages/world-mcp/dist/hub.js')], REPO, 'hub')
    await this.answers(`http://127.0.0.1:${hubPort}/api/world`, this.hub)
  }

  private start(command: string, args: string[], cwd: string, name: string, env = {}) {
    const log = fs.openSync(path.join(this.folder, `${name}.log`), 'a')
    const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ['ignore', log, log] })
    child.on('error', () => {}) // it then never answers, which is reported
    fs.closeSync(log)
    return child
  }

  private async answers(url: string, child: ChildProcess) {
    for (const end = Date.now() + START_MS; Date.now() < end && child.exitCode === null; ) {
      if (await fetch(url).then((r) => r.ok, () => false)) return
      await new Promise((r) => setTimeout(r, 200))
    }
    const logs = ['hub', 'sim'].map((n) => path.join(this.folder, `${n}.log`)).filter((f) => fs.existsSync(f))
    throw new Error(`The test copy did not start (${url}).\n${logs.map((f) => fs.readFileSync(f, 'utf-8').slice(-800)).join('\n')}`)
  }

  /** A new simulation for each question, so that no answer depends on the one before. */
  async fresh() {
    await this.stop(this.sim)
    const data = path.join(this.folder, 'data')
    fs.rmSync(data, { recursive: true, force: true })
    if (fs.existsSync(path.join(this.folder, 'recorded'))) fs.cpSync(path.join(this.folder, 'recorded'), data, { recursive: true })
    const args = ['--directory', SIM, 'run', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', String(this.simPort), '--no-access-log']
    this.sim = this.start('uv', args, SIM, 'sim', { FORGEWORLD_SIM_DATA_DIR: data })
    await this.answers(`http://127.0.0.1:${this.simPort}/api/state`, this.sim)
  }

  api: Api = async (at, body) => {
    const res = await fetch(`http://127.0.0.1:${this.simPort}${at}`, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    if (!res.ok) throw new Error(`${at}: ${res.status} ${(await res.text()).slice(0, 200)}`)
    return res.json()
  }

  private async stop(child: ChildProcess | null) {
    if (!child || child.exitCode !== null || child.signalCode !== null) return
    const gone = new Promise((r) => child.once('exit', r))
    child.kill('SIGTERM')
    const timer = setTimeout(() => child.kill('SIGKILL'), 5000)
    await gone
    clearTimeout(timer)
  }

  async close() {
    await Promise.all([this.stop(this.sim), this.stop(this.hub)])
    fs.rmSync(this.folder, { recursive: true, force: true })
  }
}
