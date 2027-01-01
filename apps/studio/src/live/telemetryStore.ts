import { useSyncExternalStore } from 'react'
import type { LiveSource, MillProcess, TelemetryFrame } from '../types/telemetry'

export interface TelemetryHistoryPoint {
  t: number
  exitGaugeErrorUm: number
}

const HISTORY_LENGTH = 80

export interface PowerHistoryPoint {
  t: number
  grid: number
  load: number
  battery: number
}

/** 30 seconds at 10 frames a second. */
const POWER_HISTORY_LENGTH = 300

/** Which kind of plant the values come from. */
export type PlantKind = 'hot' | 'cold' | 'datacenter'

/**
 * Live telemetry arrives 10 times a second, so it lives outside React state:
 * components subscribe to just the value they show, and animations read `get()`.
 */
let frame: TelemetryFrame | null = null
let history: TelemetryHistoryPoint[] = []
let powerHistory: PowerHistoryPoint[] = []
/** Why a process-driven plant has no data right now, or null. */
let waiting: string | null = null
/** Whether the mill is the simulation or the real plant; null for worlds without that choice. */
let source: LiveSource | null = null
let previous: TelemetryFrame | null = null
let receivedAt = 0
let intervalMs = 100
const listeners = new Set<() => void>()

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export const telemetryStore = {
  get: () => frame,
  waiting: () => waiting,
  /** True when the 3D line must follow a process model instead of decorative motion. */
  isTwin: () => Boolean(frame?.process || waiting),
  plantKind: (): PlantKind => (frame?.datacenter ? 'datacenter' : telemetryStore.isTwin() ? 'hot' : 'cold'),
  set(next: TelemetryFrame | null, waitingFor: string | null = null, from: LiveSource | null = null) {
    if (next === frame && waitingFor === waiting && from === source) return
    source = from
    const sameRun =
      next !== null && frame?.adapter === next.adapter && next.time_sec >= frame.time_sec
    const error = next?.summary.exit_gauge_error_um ?? null
    if (!sameRun) {
      history = []
      powerHistory = []
    }
    // While paused the time stands still, and so does the chart.
    if (next?.datacenter && powerHistory.at(-1)?.t !== next.time_sec) {
      const { grid_mw: grid, load_mw: load, battery_mw: battery } = next.datacenter
      powerHistory = [...powerHistory.slice(1 - POWER_HISTORY_LENGTH), { t: next.time_sec, grid, load, battery }]
    }
    if (next && error !== null) {
      history = [...history.slice(1 - HISTORY_LENGTH), { t: next.time_sec, exitGaugeErrorUm: error }]
    }
    const now = performance.now()
    if (sameRun) intervalMs = Math.min(500, Math.max(50, now - receivedAt))
    previous = sameRun ? frame : null
    receivedAt = now
    waiting = waitingFor
    frame = next
    listeners.forEach((notify) => notify())
  },
  /**
   * The last two process states and how far to blend from one to the other, so motion
   * is smooth between frames and always lies between two values the process really had.
   */
  processNow(): { from: MillProcess; to: MillProcess; blend: number } | null {
    if (!frame?.process) return null
    return {
      from: previous?.process ?? frame.process,
      to: frame.process,
      blend: Math.min(1, (performance.now() - receivedAt) / intervalMs),
    }
  },
}

/** The selector must return a primitive or a value that is stable within a frame. */
export function useTelemetry<T>(selector: (frame: TelemetryFrame | null) => T): T {
  return useSyncExternalStore(subscribe, () => selector(frame))
}

export function useLiveSource(): LiveSource | null {
  return useSyncExternalStore(subscribe, () => source)
}

export function useIsTwin(): boolean {
  return useSyncExternalStore(subscribe, telemetryStore.isTwin)
}

export function usePlantKind(): PlantKind {
  return useSyncExternalStore(subscribe, telemetryStore.plantKind)
}

export function usePowerHistory(): PowerHistoryPoint[] {
  return useSyncExternalStore(subscribe, () => powerHistory)
}

export function useWaitingMessage(): string | null {
  return useSyncExternalStore(subscribe, telemetryStore.waiting)
}

export function useTelemetryHistory(): TelemetryHistoryPoint[] {
  return useSyncExternalStore(subscribe, () => history)
}
