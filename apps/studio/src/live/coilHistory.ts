import { useEffect, useState } from 'react'
import { HMI_URL } from './useSimulation'
import { useTelemetry } from './telemetryStore'

export type Measure = 'thickness_mm' | 'fdt_c' | 'ct_c'

export interface CoilSummary {
  key: string
  coil: number
  finished_at: string
  grade: string
  width_mm: number
  length_m: number
  weight_t: number
  spacing_m: number
  targets: Record<Measure, number>
  limits: Record<Measure, { marginal: number; reject: number }>
  results: Record<Measure, { mean: number; min: number; max: number; within_pct: number }>
  quality: 'good' | 'marginal' | 'reject'
}

export interface Coil extends CoilSummary {
  /** Readings from head to tail, one every `spacing_m`. */
  profile: Record<Measure, (number | null)[]>
}

async function fetchJson<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(new URL(path, HMI_URL), { signal })
  if (!response.ok) throw new Error(`The simulation answered ${response.status}`)
  return response.json() as Promise<T>
}

/** All recorded coils, newest first. Reloads whenever a coil is finished. */
export function useCoils(): { coils: CoilSummary[] | null; error: string | null } {
  const latest = useTelemetry((f) => f?.latest_coil ?? null)
  const [coils, setCoils] = useState<CoilSummary[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    const abort = new AbortController()
    fetchJson<CoilSummary[]>('/api/coils', abort.signal).then(
      (list) => {
        setCoils(list)
        setError(null)
      },
      (e: Error) => abort.signal.aborted || setError(e.message)
    )
    return () => abort.abort()
  }, [latest])
  return { coils, error }
}

/** One coil with its readings. Keeps the previous coil until the next one has loaded. */
export function useCoil(key: string | null): Coil | null {
  const [coil, setCoil] = useState<Coil | null>(null)
  useEffect(() => {
    if (!key) {
      setCoil(null)
      return
    }
    const abort = new AbortController()
    fetchJson<Coil>(`/api/coils/${encodeURIComponent(key)}`, abort.signal).then(setCoil, () => {
      if (!abort.signal.aborted) setCoil(null)
    })
    return () => abort.abort()
  }, [key])
  return coil
}
