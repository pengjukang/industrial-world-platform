import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { WorldDocumentSchema, type WorldDocument } from '@forgeworld/schema'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
export const WORLDS_DIR =
  process.env.FORGEWORLD_WORLDS_DIR ||
  path.resolve(__dirname, '..', '..', '..', 'worlds')

export const DEFAULT_WORLD_ID = 'tcm5_plant'
export const HUB_PORT = Number.parseInt(process.env.FORGEWORLD_HUB_PORT || '4100', 10)
export const HUB_URL = `http://127.0.0.1:${HUB_PORT}`

export function listWorldFiles(): string[] {
  if (!fs.existsSync(WORLDS_DIR)) return []
  return fs
    .readdirSync(WORLDS_DIR)
    .filter((f) => f.endsWith('.world.json'))
    .map((f) => f.replace(/\.world\.json$/, ''))
    .sort()
}

export function getWorldPath(worldId: string): string {
  const safeId = worldId.replace(/[^a-zA-Z0-9_-]/g, '_')
  return path.join(WORLDS_DIR, `${safeId}.world.json`)
}

export function loadWorldFromDisk(worldId = DEFAULT_WORLD_ID): WorldDocument {
  const filePath = getWorldPath(worldId)
  if (!fs.existsSync(filePath)) {
    throw new Error(`World "${worldId}" not found at ${filePath}`)
  }
  const raw = JSON.parse(fs.readFileSync(filePath, 'utf-8'))
  return WorldDocumentSchema.parse(raw)
}

export function saveWorldToDisk(world: WorldDocument): string {
  fs.mkdirSync(WORLDS_DIR, { recursive: true })
  const validated = WorldDocumentSchema.parse(world)
  const filePath = getWorldPath(validated.id)
  fs.writeFileSync(filePath, JSON.stringify(validated, null, 2) + '\n', 'utf-8')
  return filePath
}

export async function pushWorldToHub(world: WorldDocument): Promise<boolean> {
  try {
    const res = await fetch(`${HUB_URL}/api/world`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(world),
    })
    return res.ok
  } catch {
    return false
  }
}
