import { useCallback, useEffect, useRef, useState } from 'react'
import {
  WorldDocumentSchema,
  applyWorldPatch,
  diffWorld,
  isEmptyPatch,
  type WorldDocument,
  type WorldPatch,
} from '@forgeworld/schema'
import defaultWorldJson from '../../../../worlds/tcm5_plant.world.json'
import { serviceUrl } from './access'
import { useSocket } from './useSocket'

export const HUB_URL = serviceUrl(import.meta.env.VITE_HUB_URL ?? 'http://127.0.0.1:4100')
const MAX_UNDO = 50

/** The shared world: kept in step with the hub, edited as small patches, undoable. */
export function useWorld(
  onViewerCommand: (msg: any, reply: (msg: unknown) => void) => void,
  onError: (message: string) => void
) {
  const [world, setWorld] = useState<WorldDocument>(() =>
    WorldDocumentSchema.parse(defaultWorldJson)
  )
  const [worldIds, setWorldIds] = useState<string[]>([])
  const [canUndo, setCanUndo] = useState(false)
  /** Until the hub has sent the open world, `world` is only a stand-in. */
  const [fromHub, setFromHub] = useState(false)
  const worldRef = useRef(world)
  const undoStack = useRef<WorldPatch[]>([])

  const show = useCallback((next: WorldDocument) => {
    if (next.id !== worldRef.current.id) {
      undoStack.current = []
      setCanUndo(false)
    }
    worldRef.current = next
    setWorld(next)
  }, [])

  const { connected, send } = useSocket(`${HUB_URL.replace(/^http/, 'ws')}/ws/hub`, (msg) => {
    if (msg.type === 'world_update') {
      show(WorldDocumentSchema.parse(msg.world))
      setFromHub(true)
    } else if (msg.type === 'viewer_command') onViewerCommand(msg, send)
    else if (msg.type === 'error') onError(msg.message)
  })

  useEffect(() => {
    if (!connected) return
    fetch(`${HUB_URL}/api/worlds`)
      .then((res) => res.json())
      .then((body) => setWorldIds(body.worlds))
      .catch(() => setWorldIds([]))
  }, [connected, world.id])

  const editWorld = useCallback(
    (update: (prev: WorldDocument) => WorldDocument) => {
      const prev = worldRef.current
      const next = update(prev)
      const patch = diffWorld(prev, next)
      if (isEmptyPatch(patch)) return
      undoStack.current = [...undoStack.current, diffWorld(next, prev)].slice(-MAX_UNDO)
      setCanUndo(true)
      show(next)
      send({ type: 'edit_world', patch })
    },
    [send, show]
  )

  const undo = useCallback(() => {
    const patch = undoStack.current.pop()
    if (!patch) return
    setCanUndo(undoStack.current.length > 0)
    show(applyWorldPatch(worldRef.current, patch))
    send({ type: 'edit_world', patch })
  }, [send, show])

  const openWorld = useCallback(
    (worldId: string) => send({ type: 'load_world', worldId }),
    [send]
  )

  return { world, fromHub, worldIds, connected, editWorld, undo, canUndo, openWorld }
}
