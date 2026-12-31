import { HUB_URL } from './useWorld'

const MAX_MB = 200

export interface UploadResult {
  url: string
  /** Only for drawings. */
  drawing?: {
    size: [number, number]
    units: string
    skipped: Record<string, number>
    unreadableTexts: number
  }
}

/** Sends a CAD file to the hub, which converts and saves it. */
export async function uploadCad(file: File, options: Record<string, string>): Promise<UploadResult> {
  if (file.size > MAX_MB * 1024 * 1024) throw new Error(`The file is larger than ${MAX_MB} MB`)
  const query = new URLSearchParams({ ...options, name: file.name })
  const response = await fetch(`${HUB_URL}/api/models?${query}`, { method: 'POST', body: file }).catch(() => {
    throw new Error('Could not reach the hub')
  })
  const body = await response.json()
  if (!body.ok) throw new Error(body.error)
  return body
}
