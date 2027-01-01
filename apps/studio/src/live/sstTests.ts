import { useEffect, useState } from 'react'
import type { SstCheck } from '../types/telemetry'
import { joinColumns } from '../components/sstChartScale'
import views from './sstViews.json'
import { useTelemetry } from './telemetryStore'
import { HMI_URL } from './useSimulation'

export interface SstPanel {
  title: string
  keys: string[]
  note?: string
  /** The axis shows at least this. */
  range?: number[]
  zero?: boolean
  /** On/off signals, drawn as lanes. */
  flags?: boolean
  /** Marked values: [value, name]. */
  ref?: [number, string][]
}
export interface SstView {
  group: string
  title: string
  panels: SstPanel[]
}
/** Signals and charts of the dashboard, generated from its page. Signal: name, unit, decimals. */
export const SIGNALS = views.signals as unknown as Record<string, [name: string, unit: string, digits: number]>
export const VIEWS = views.views as unknown as Record<string, SstView>

export interface SstCase {
  id: string
  title: string
  note: string
  group: string
  /** Of the transformer, or of the battery's DC/DC converter. */
  area: 'sst' | 'dcdc'
  t_end: number
  views: string[]
  status: 'not run' | 'queued' | 'computing' | 'done' | 'failed'
  /** Null for a case that has not been run. */
  passed: boolean | null
  check: SstCheck[] | null
  finished_at: string | null
}
export interface SstOverview {
  engine: string
  model: { kv: number; mw: number; f: number }
  speeds: number[]
  cases: SstCase[]
}

export interface SstColumns {
  case: string
  status: SstCase['status']
  cols: Record<string, (number | null)[]>
}
export type Part = SstColumns & { from: number; end: number }

const POLL_MS = 700

export async function get<T>(path: string, signal: AbortSignal): Promise<T | null> {
  const response = await fetch(new URL(path, HMI_URL), { signal })
  if (response.status === 404) return null
  if (!response.ok) throw new Error(`The simulation answered ${response.status}`)
  return response.json() as Promise<T>
}

/** All test cases with their results. Reloads whenever one changes. */
export function useSstOverview(): { overview: SstOverview | null; error: string | null } {
  const revision = useTelemetry((f) => f?.sst_tests?.revision)
  const [overview, setOverview] = useState<SstOverview | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    const abort = new AbortController()
    get<SstOverview>('/api/sst-tests', abort.signal).then(
      (found) => {
        setOverview(found)
        setError(null)
      },
      (e: Error) => abort.signal.aborted || setError(e.message)
    )
    return () => abort.abort()
  }, [revision])
  return { overview, error }
}

/** Recorded signals of a case. Grows while the case is being computed. */
export function useSstColumns(id: string | null, keys: string): SstColumns | null {
  // A new run starts from nothing, so look again when a result or a state changes.
  const revision = useTelemetry((f) => f?.sst_tests?.revision)
  const [columns, setColumns] = useState<SstColumns | null>(null)
  useEffect(() => {
    if (!id) return setColumns(null)
    const abort = new AbortController()
    let have: SstColumns | null = null
    let timer = 0
    const load = async () => {
      try {
        const since = have?.cols.t?.length ?? 0
        const part = await get<Part>(`/api/sst-tests/${encodeURIComponent(id)}?keys=${keys}&since=${since}`, abort.signal)
        if (part && part.end < since) have = null
        else if (part) setColumns((have = joinColumns(have, part)))
        else setColumns(null)
        if (part && part.status !== 'computing' && part.status !== 'queued') return
      } catch {
        if (abort.signal.aborted) return
      }
      timer = window.setTimeout(load, POLL_MS)
    }
    void load()
    return () => {
      abort.abort()
      window.clearTimeout(timer)
    }
  }, [id, keys, revision])
  return columns?.case === id ? columns : null
}
