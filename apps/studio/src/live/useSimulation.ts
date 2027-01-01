import { useCallback, useEffect, useState } from 'react'
import { checkThresholds, type WorldDocument } from '@forgeworld/schema'
import type { LiveSource, TelemetryFrame, TelemetryWaiting } from '../types/telemetry'
import { telemetryStore, useTelemetry } from './telemetryStore'
import { canOperate, serviceUrl } from './access'
import { useSocket } from './useSocket'

const SIM_URL = new URL(
  '/ws/telemetry',
  serviceUrl(import.meta.env.VITE_SIM_URL ?? 'ws://127.0.0.1:4200').replace(/^http/, 'ws')
).href
/** The hot strip mill HMI, served by the simulation bridge. */
export const HMI_URL = new URL('/hmi', SIM_URL.replace(/^ws/, 'http')).href

/** A plot by the simulation, named as in its result: stability/<study>/<plot> or data/<number>. */
export const plotUrl = (name: string) =>
  new URL(name.replace(/^stability\//, '/api/stability/plots/').replace(/^data\//, '/api/plots/').replace(/^report\//, '/api/reports/'), SIM_URL.replace(/^ws/, 'http')).href

/** Add alerts for the thresholds stored in the world to what the simulation reports. */
function withWorldThresholds(frame: TelemetryFrame, world: WorldDocument): TelemetryFrame {
  const reported = new Set(frame.alarms.map((a) => a.equipmentId))
  const alerts = checkThresholds(world.telemetryBindings, frame.tags).filter(
    (a) => !reported.has(a.equipmentId)
  )
  if (alerts.length === 0) return frame
  const equipment = { ...frame.equipment }
  for (const { equipmentId, severity } of alerts) {
    if (equipment[equipmentId]?.status !== 'alarm') {
      equipment[equipmentId] = { ...equipment[equipmentId], status: severity }
    }
  }
  return { ...frame, equipment, alarms: [...frame.alarms, ...alerts] }
}

/** The simulation reports at least twice a second, so this long without news means it is gone. */
const PHONE_SILENCE_MS = 6000

/**
 * Feeds the telemetry store, and keeps the simulation on the open world. A phone only follows:
 * waking up with an old world, it would otherwise switch the simulation for everyone. For the same
 * reason a page waits until it knows the open world: a switch resets the AI data center.
 */
export function useSimulation(
  world: WorldDocument,
  worldKnown: boolean,
  onError: (message: string) => void,
  phone: boolean
) {
  const [localRunning, setLocalRunning] = useState(true)
  const simRunning = useTelemetry((f) => f?.controls.running ?? null)
  const running = simRunning ?? localRunning

  const { connected, send } = useSocket(SIM_URL, (msg) => {
    if (msg.type === 'telemetry') {
      const frame = msg.data as TelemetryFrame | TelemetryWaiting
      // Another plant's numbers would be misleading, so show none instead.
      if (!frame.world_ids.includes(world.id)) telemetryStore.set(null)
      else if ('waiting' in frame) telemetryStore.set(null, frame.waiting, frame.live_source)
      // The world's limits belong to the simulated mill and would raise false alarms for the plant.
      else if (frame.live_source === 'plant') telemetryStore.set(frame, null, 'plant')
      else telemetryStore.set(withWorldThresholds(frame, world), null, frame.live_source)
    } else if (msg.type === 'error') {
      onError(msg.message)
    }
  }, phone ? PHONE_SILENCE_MS : 0)

  useEffect(() => {
    if (!connected) telemetryStore.set(null)
    else if (worldKnown && canOperate && !phone) send({ type: 'select_world', world_id: world.id })
  }, [connected, send, world.id, worldKnown, phone])

  const setControls = useCallback(
    (patch: Partial<TelemetryFrame['controls']>) => send({ type: 'controls', patch }),
    [send]
  )
  const toggleRunning = useCallback(() => {
    setLocalRunning(!running)
    setControls({ running: !running })
  }, [running, setControls])

  const selectSource = useCallback(
    (source: LiveSource) => send({ type: 'select_source', source }),
    [send]
  )

  return { connected, selectSource, running, toggleRunning, setControls, send }
}
