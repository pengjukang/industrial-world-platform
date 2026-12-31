import { useCallback, useEffect, useState } from 'react'
import { checkThresholds, type WorldDocument } from '@forgeworld/schema'
import type { TelemetryFrame } from '../types/telemetry'
import { telemetryStore, useTelemetry } from './telemetryStore'
import { useSocket } from './useSocket'

const SIM_URL: string = import.meta.env.VITE_SIM_URL ?? 'ws://127.0.0.1:4200/ws/telemetry'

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

/** Feeds the telemetry store, and keeps the simulation on the open world. */
export function useSimulation(world: WorldDocument, onError: (message: string) => void) {
  const [localRunning, setLocalRunning] = useState(true)
  const simRunning = useTelemetry((f) => f?.controls.running ?? null)
  const running = simRunning ?? localRunning

  const { connected, send } = useSocket(SIM_URL, (msg) => {
    if (msg.type === 'telemetry') {
      const frame = msg.data as TelemetryFrame
      // Another plant's numbers would be misleading, so show none instead.
      const matches = frame.world_ids.includes(world.id)
      telemetryStore.set(matches ? withWorldThresholds(frame, world) : null)
    } else if (msg.type === 'error') {
      onError(msg.message)
    }
  })

  useEffect(() => {
    if (connected) send({ type: 'select_world', world_id: world.id })
    else telemetryStore.set(null)
  }, [connected, send, world.id])

  const setControls = useCallback(
    (patch: Partial<TelemetryFrame['controls']>) => send({ type: 'controls', patch }),
    [send]
  )
  const toggleRunning = useCallback(() => {
    setLocalRunning(!running)
    setControls({ running: !running })
  }, [running, setControls])

  return { connected, running, toggleRunning, setControls, send }
}
