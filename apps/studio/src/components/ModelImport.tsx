import { useRef, useState } from 'react'
import { X } from 'lucide-react'
import { Box3, Vector3 } from 'three'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { MeshoptDecoder } from 'three/examples/jsm/libs/meshopt_decoder.module.js'
import type { EquipmentNode, Vec3 } from '@forgeworld/schema'
import { HUB_URL } from '../live/useWorld'

export const MODEL_FILES = '.step,.stp,.iges,.igs,.glb'
const MAX_MB = 200

export interface ImportedModel {
  name: string
  url: string
  /** Width, height and depth in metres; null if the size could not be read. */
  size: Vec3 | null
}

async function measure(url: string): Promise<Vec3 | null> {
  try {
    const { scene } = await new GLTFLoader().setMeshoptDecoder(MeshoptDecoder).loadAsync(url)
    const size = new Box3().setFromObject(scene).getSize(new Vector3())
    // A flat plate still needs a box that can be seen and clicked.
    return size.toArray().map((v) => Math.max(0.01, Number(v.toFixed(3)))) as Vec3
  } catch {
    return null
  }
}

async function upload(file: File, up: 'z' | 'y'): Promise<ImportedModel> {
  if (file.size > MAX_MB * 1024 * 1024) throw new Error(`The file is larger than ${MAX_MB} MB`)
  const query = new URLSearchParams({ name: file.name, up })
  const response = await fetch(`${HUB_URL}/api/models?${query}`, { method: 'POST', body: file }).catch(() => {
    throw new Error('Could not reach the hub')
  })
  const body = await response.json()
  if (!body.ok) throw new Error(body.error)
  return { name: file.name.replace(/\.[^.]+$/, ''), url: body.url, size: await measure(body.url) }
}

interface Props {
  file: File
  selected: EquipmentNode | null
  /** `target` is the machine that gets the model, or null for a new machine. */
  onDone: (model: ImportedModel, target: string | null) => void
  onClose: () => void
}

/** Asks what to do with a picked 3D file, then converts and saves it. */
export function ModelImport({ file, selected, onDone, onClose }: Props) {
  const isCad = !/\.glb$/i.test(file.name)
  const [up, setUp] = useState<'z' | 'y'>('z')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // A conversion can take minutes, and the world may change meanwhile.
  const latest = useRef(onDone)
  latest.current = onDone

  const run = async (target: string | null) => {
    setBusy(true)
    setError(null)
    try {
      const model = await upload(file, up)
      latest.current(model, target)
    } catch (e) {
      setError((e as Error).message)
      setBusy(false)
    }
  }

  return (
    <section className="card model-import" aria-label="Import 3D model" aria-busy={busy}>
      <div className="card-title space-between">
        <span>Import 3D model</span>
        <button type="button" className="btn danger-icon" onClick={onClose} disabled={busy} title="Cancel">
          <X size={13} />
        </button>
      </div>
      <p>
        {file.name} ({(file.size / 1024 / 1024).toFixed(1)} MB)
      </p>
      {isCad && (
        <label>
          Up in the CAD file{' '}
          <select value={up} onChange={(e) => setUp(e.target.value as 'z' | 'y')} disabled={busy}>
            <option value="z">Z (most CAD programs)</option>
            <option value="y">Y</option>
          </select>
        </label>
      )}
      {busy ? (
        <p className="muted" role="status">
          {isCad ? 'Converting. Detailed files can take a few minutes.' : 'Saving.'}
        </p>
      ) : (
        <div className="chip-grid">
          <button type="button" className="chip" onClick={() => void run(null)}>
            Add as new machine
          </button>
          {selected && (
            <button type="button" className="chip" onClick={() => void run(selected.id)}>
              Use for {selected.name}
            </button>
          )}
        </div>
      )}
      {error && <p className="err">{error}</p>}
    </section>
  )
}
