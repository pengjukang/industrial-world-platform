import path from 'node:path'
import { Access } from './access.mjs'
import { createGateway } from './gateway.mjs'

const PORT = Number.parseInt(process.env.FORGEWORLD_GATEWAY_PORT || '4400', 10)
const FILE = process.env.FORGEWORLD_ACCESS_FILE || path.join(import.meta.dirname, 'data', 'access.json')

const access = new Access(FILE)
const server = createGateway({ access, ports: { hub: 4100, sim: 4200, agent: 4300, studio: 5174 } })
// Only Tailscale Serve on this machine may connect: whoever can reach this port can claim any name.
server.listen(PORT, '127.0.0.1', () => {
  const host = access.host()
  console.log(`[ForgeWorld Gateway] Listening on http://127.0.0.1:${PORT} for ${host ?? `nobody: ${access.problem}`}`)
})
