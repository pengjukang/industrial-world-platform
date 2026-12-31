import { useSyncExternalStore } from 'react'
import type { TelemetryFrame } from '../types/telemetry'

export interface TelemetryHistoryPoint {
  t: number
  exitGaugeErrorUm: number
}

const HISTORY_LENGTH = 80

/**
 * Live telemetry arrives 10 times a second, so it lives outside React state:
 * components subscribe to just the value they show, and animations read `get()`.
 */
let frame: TelemetryFrame | null = null
let history: TelemetryHistoryPoint[] = []
const listeners = new Set<() => void>()

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export const telemetryStore = {
  get: () => frame,
  set(next: TelemetryFrame | null) {
    if (next === frame) return
    const sameRun = next && frame?.adapter === next.adapter && next.time_sec >= frame.time_sec
    history = next
      ? [
          ...(sameRun ? history.slice(1 - HISTORY_LENGTH) : []),
          { t: next.time_sec, exitGaugeErrorUm: next.summary.exit_gauge_error_um },
        ]
      : []
    frame = next
    listeners.forEach((notify) => notify())
  },
}

/** The selector must return a primitive or a value that is stable within a frame. */
export function useTelemetry<T>(selector: (frame: TelemetryFrame | null) => T): T {
  return useSyncExternalStore(subscribe, () => selector(frame))
}

export function useTelemetryHistory(): TelemetryHistoryPoint[] {
  return useSyncExternalStore(subscribe, () => history)
}
