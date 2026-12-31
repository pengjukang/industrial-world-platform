import type { EquipmentNode, FloorDrawing, FlowEdge, WorldDocument } from './schema.js'

interface ListPatch<T> {
  upsert: T[]
  remove: string[]
}

/**
 * The items one edit changed. Sending these instead of the whole world lets
 * people and agents edit different items at the same time.
 */
export interface WorldPatch {
  worldId: string
  equipment: ListPatch<EquipmentNode>
  flows: ListPatch<FlowEdge>
  /** Left out when it did not change; null when it was removed. */
  drawing?: FloorDrawing | null
}

function diffList<T extends { id: string }>(prev: T[], next: T[]): ListPatch<T> {
  const before = new Map(prev.map((item) => [item.id, item]))
  const kept = new Set(next.map((item) => item.id))
  return {
    upsert: next.filter((item) => before.get(item.id) !== item),
    remove: prev.filter((item) => !kept.has(item.id)).map((item) => item.id),
  }
}

function applyList<T extends { id: string }>(list: T[], patch: ListPatch<T>): T[] {
  const changed = new Map(patch.upsert.map((item) => [item.id, item]))
  const removed = new Set(patch.remove)
  const result = list
    .filter((item) => !removed.has(item.id))
    .map((item) => {
      const replacement = changed.get(item.id) ?? item
      changed.delete(item.id)
      return replacement
    })
  return [...result, ...changed.values()]
}

/** Compares items by reference, so `next` must be an immutable update of `prev`. */
export function diffWorld(prev: WorldDocument, next: WorldDocument): WorldPatch {
  return {
    worldId: next.id,
    equipment: diffList(prev.equipment, next.equipment),
    flows: diffList(prev.flows, next.flows),
    ...(prev.drawing !== next.drawing && { drawing: next.drawing ?? null }),
  }
}

export function isEmptyPatch({ equipment, flows, drawing }: WorldPatch): boolean {
  return drawing === undefined && [equipment, flows].every((p) => !p.upsert.length && !p.remove.length)
}

export function applyWorldPatch(world: WorldDocument, patch: WorldPatch): WorldDocument {
  if (patch.worldId !== world.id) {
    throw new Error(`Edit is for world "${patch.worldId}", but "${world.id}" is open`)
  }
  return {
    ...world,
    equipment: applyList(world.equipment, patch.equipment),
    flows: applyList(world.flows, patch.flows),
    drawing: patch.drawing === undefined ? world.drawing : (patch.drawing ?? undefined),
  }
}
