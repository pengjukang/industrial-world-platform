import fs from 'node:fs'

/**
 * Who may come in from another machine, from access.json. It is read again when it changes, so
 * removing a person works at once. Without a usable file nobody gets in.
 */
export class Access {
  #file
  #stamp = null
  #rules = null
  problem = 'Remote access is not set up'

  constructor(file) {
    this.#file = file
  }

  #load() {
    let stamp
    try {
      const { mtimeMs, size, ino } = fs.statSync(this.#file)
      stamp = `${mtimeMs}/${size}/${ino}`
    } catch {
      this.#stamp = this.#rules = null
      this.problem = 'Remote access is not set up'
      return null
    }
    if (stamp !== this.#stamp) {
      this.#stamp = stamp
      try {
        this.#rules = parse(fs.readFileSync(this.#file, 'utf8'))
        this.problem = null
      } catch (err) {
        this.#rules = null
        this.problem = 'Remote access is not set up correctly'
        console.error(`[ForgeWorld Gateway] Nobody gets in, because access.json is wrong: ${err.message}`)
      }
    }
    return this.#rules
  }

  /** The only name this gateway answers to, or null. */
  host() {
    return this.#load()?.host ?? null
  }

  /** 'operate', 'view' or null. */
  role(login) {
    return this.#load()?.roles.get(login.toLowerCase()) ?? null
  }
}

function parse(text) {
  const { host, operators, viewers } = JSON.parse(text)
  if (typeof host !== 'string' || !/^[a-z0-9.-]+$/i.test(host)) {
    throw new Error('"host" must be a name such as my-machine.my-network.ts.net')
  }
  const roles = new Map()
  // Operators last, so that a person in both lists can operate.
  for (const [name, list, role] of [['viewers', viewers, 'view'], ['operators', operators, 'operate']]) {
    if (!Array.isArray(list) || !list.every((login) => typeof login === 'string' && login.trim())) {
      throw new Error(`"${name}" must be a list of Tailscale login names`)
    }
    for (const login of list) roles.set(login.trim().toLowerCase(), role)
  }
  return { host: host.toLowerCase(), roles }
}
