import { WorldDocumentSchema, type WorldDocument } from '@forgeworld/schema'
import {
  DEFAULT_WORLD_ID,
  HUB_URL,
  getWorldPath,
  loadWorldFromDisk,
  saveWorldToDisk,
  worldExists,
} from './store.js'

const MAX_ATTEMPTS = 5

interface HubState {
  world: WorldDocument
  revision?: number
}

export interface CommitResult {
  world: WorldDocument
  savedPath: string
  syncedToHub: boolean
  /** False when the Studio has another world open, which an edit leaves open. */
  shownInStudio: boolean
}

// Only the id is remembered. World contents are re-read for every call, because
// the Studio and other agents edit the same world.
let currentWorldId: string | null = null
let queue: Promise<unknown> = Promise.resolve()

/** Run one at a time, so parallel tool calls cannot overwrite each other. */
function enqueue<T>(task: () => Promise<T>): Promise<T> {
  const result = queue.then(task)
  queue = result.catch(() => undefined)
  return result
}

/** The hub's live state, or null when the hub is not running. */
async function fetchHub(): Promise<HubState | null> {
  let res: Response
  try {
    res = await fetch(`${HUB_URL}/api/world`)
  } catch {
    return null
  }
  if (!res.ok) throw new Error(`Hub refused to return the world (HTTP ${res.status})`)
  const body = (await res.json()) as { world: unknown; revision?: number }
  return { world: WorldDocumentSchema.parse(body.world), revision: body.revision }
}

/** Until a world is loaded explicitly, follow whichever one the hub has open. */
function resolveWorldId(hub: HubState | null): string {
  currentWorldId ??= hub?.world.id ?? DEFAULT_WORLD_ID
  return currentWorldId
}

function pickWorld(hub: HubState | null, worldId: string): WorldDocument {
  // The hub saves every edit, so the file is current for worlds it isn't showing.
  return hub?.world.id === worldId ? hub.world : loadWorldFromDisk(worldId)
}

export function readWorld(): Promise<WorldDocument> {
  return enqueue(async () => {
    const hub = await fetchHub()
    return pickWorld(hub, resolveWorldId(hub))
  })
}

async function commit(
  update: (world: WorldDocument) => WorldDocument,
  { worldId, show = false }: { worldId?: string; show?: boolean } = {}
): Promise<CommitResult> {
  for (let attempt = 0; attempt < MAX_ATTEMPTS; attempt++) {
    const hub = await fetchHub()
    const base = pickWorld(hub, worldId ?? resolveWorldId(hub))
    // Throws on an invalid edit before anything is stored.
    const next = WorldDocumentSchema.parse(update(base))

    if (!hub) {
      const savedPath = saveWorldToDisk(next)
      currentWorldId = next.id
      return { world: next, savedPath, syncedToHub: false, shownInStudio: false }
    }

    const res = await fetch(`${HUB_URL}/api/world${show ? '' : '?show=false'}`, {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
        ...(hub.revision === undefined ? {} : { 'If-Match': String(hub.revision) }),
      },
      body: JSON.stringify(next),
    })
    if (res.status === 409) continue // someone else edited it: reapply on top
    if (!res.ok) throw new Error(`Hub rejected the edit: ${await res.text()}`)
    currentWorldId = next.id
    const { shown } = (await res.json()) as { shown: boolean }
    return {
      world: next,
      savedPath: getWorldPath(next.id),
      syncedToHub: true,
      shownInStudio: shown,
    }
  }
  throw new Error('The world kept changing while this edit was applied; try again')
}

/** Apply an edit on top of the latest version of the current world. */
export function editWorld(
  update: (world: WorldDocument) => WorldDocument
): Promise<CommitResult> {
  return enqueue(() => commit(update))
}

/** Make another world current, and show it in the Studio when the hub is running. */
export function openWorld(worldId: string): Promise<CommitResult> {
  return enqueue(() => commit((world) => world, { worldId, show: true }))
}

/** Save a new world and show it. Replaces an existing one only when told to. */
export function createWorld(world: WorldDocument, overwrite: boolean): Promise<CommitResult> {
  return enqueue(() =>
    commit(
      () => {
        if (!overwrite && worldExists(world.id)) {
          throw new Error(
            `World "${world.id}" already exists. Use another id, or set overwrite to true to replace all of it`
          )
        }
        return world
      },
      { show: true }
    )
  )
}
