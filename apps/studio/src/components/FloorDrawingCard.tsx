import { useEffect, useRef, useState } from 'react'
import { Crosshair, Eye, EyeOff, Map as MapIcon, RotateCw, Trash2, Upload } from 'lucide-react'
import type { FloorDrawing, WorldDocument } from '@forgeworld/schema'
import { uploadCad, type UploadResult } from '../live/upload'

const UNITS = [
  ['file', 'as the file says'],
  ['mm', 'millimetres'],
  ['cm', 'centimetres'],
  ['m', 'metres'],
  ['in', 'inches'],
  ['ft', 'feet'],
]
const DEGREES = 180 / Math.PI

/** Asks for the next point clicked in the 3D view; null stops asking. */
export type PickFloor = (onPick: ((x: number, z: number) => void) | null) => void

function summary({ size, units, skipped, unreadableTexts }: NonNullable<UploadResult['drawing']>): string {
  const parts = [`The drawing is ${size.map((v) => v.toFixed(1)).join(' × ')} m (read as ${units}).`]
  if (skipped['ALL TEXT']) parts.push('It has so many lines that its text was left out.')
  const other = Object.entries(skipped).filter(([type]) => type !== 'ALL TEXT')
  if (other.length) {
    parts.push(`Not shown: ${other.map(([type, n]) => `${n} ${type.toLowerCase().replaceAll('_', ' ')}`).join(', ')}.`)
  }
  if (unreadableTexts) parts.push(`${unreadableTexts} texts have characters that are shown as empty boxes.`)
  return parts.join(' ')
}

/** Keeps what is typed until Enter or leaving the field, so that every edit is one undo step. */
function NumberField({ label, value, onChange }: { label: string; value: number; onChange: (v: number) => void }) {
  const shown = String(Number(value.toFixed(3)))
  const [text, setText] = useState(shown)
  useEffect(() => setText(shown), [shown])
  const commit = () => {
    const next = Number(text)
    if (text.trim() && Number.isFinite(next)) {
      if (String(next) !== shown) onChange(next)
    } else setText(shown)
  }
  return (
    <label>
      <span>{label}</span>
      <input
        inputMode="decimal"
        value={text}
        onChange={(e) => setText(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => e.key === 'Enter' && commit()}
      />
    </label>
  )
}

interface Props {
  world: WorldDocument
  shown: boolean
  onShow: (shown: boolean) => void
  onChange: (drawing: FloorDrawing | undefined) => void
  pickFloor: PickFloor
}

/** The DXF layout under the plant: importing it, and lining it up with the machines. */
export function FloorDrawingCard({ world, shown, onShow, onChange, pickFloor }: Props) {
  const { drawing } = world
  const input = useRef<HTMLInputElement>(null)
  const [units, setUnits] = useState('file')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<{ text: string; error?: boolean } | null>(null)
  const [aligning, setAligning] = useState<'from' | 'to' | null>(null)
  const latest = useRef({ world, onChange })
  latest.current = { world, onChange }

  const load = async (file: File) => {
    const worldId = world.id
    setBusy(true)
    setMessage(null)
    try {
      const { url, drawing: facts } = await uploadCad(file, { units })
      const now = latest.current
      if (now.world.id !== worldId) throw new Error('Another world was opened meanwhile. Import the drawing again')
      const { position = [0, 0], rotationY = 0 } = now.world.drawing ?? {}
      now.onChange({ name: file.name, url, position: position as [number, number], rotationY })
      onShow(true)
      setMessage({ text: `${summary(facts!)} If the size is wrong, choose the units and import it again.` })
    } catch (e) {
      setMessage({ text: (e as Error).message, error: true })
    } finally {
      setBusy(false)
    }
  }

  const stopAligning = () => {
    pickFloor(null)
    setAligning(null)
  }
  const align = () => {
    onShow(true)
    setAligning('from')
    pickFloor((x0, z0) => {
      setAligning('to')
      pickFloor((x1, z1) => {
        stopAligning()
        const now = latest.current
        if (!now.world.drawing) return
        const [x, z] = now.world.drawing.position
        const position = [x + x1 - x0, z + z1 - z0].map((v) => Number(v.toFixed(3))) as [number, number]
        now.onChange({ ...now.world.drawing, position })
      })
    })
  }

  // A drawing of another world must not be moved by a half-finished alignment.
  useEffect(() => {
    setMessage(null)
    return stopAligning
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [world.id])

  return (
    <section className="card floor-drawing">
      <div className="card-title">
        <MapIcon size={14} />
        <span>Floor Drawing</span>
      </div>
      <input
        ref={input}
        type="file"
        accept=".dxf,.dwg"
        aria-label="DXF drawing file"
        style={{ display: 'none' }}
        onChange={(e) => {
          const f = e.target.files?.[0]
          if (f) void load(f)
          e.target.value = ''
        }}
      />
      {drawing && (
        <>
          <p>{drawing.name}</p>
          <div className="floor-fields">
            <NumberField label="X (m)" value={drawing.position[0]} onChange={(x) => onChange({ ...drawing, position: [x, drawing.position[1]] })} />
            <NumberField label="Z (m)" value={drawing.position[1]} onChange={(z) => onChange({ ...drawing, position: [drawing.position[0], z] })} />
            <NumberField label="Turn (°)" value={drawing.rotationY * DEGREES} onChange={(a) => onChange({ ...drawing, rotationY: a / DEGREES })} />
          </div>
          <div className="chip-grid">
            <button
              type="button"
              className={`chip ${aligning ? 'active' : ''}`}
              onClick={aligning ? stopAligning : align}
              title="Click a point on the drawing, then the place where it belongs"
            >
              <Crosshair size={11} /> {aligning ? 'Cancel' : 'Align'}
            </button>
            <button
              type="button"
              className="chip"
              onClick={() => onChange({ ...drawing, rotationY: (Math.round(drawing.rotationY * DEGREES + 90) % 360) / DEGREES })}
            >
              <RotateCw size={11} /> 90°
            </button>
            <button type="button" className="chip" onClick={() => onShow(!shown)}>
              {shown ? <EyeOff size={11} /> : <Eye size={11} />} {shown ? 'Hide' : 'Show'}
            </button>
            <button type="button" className="chip" onClick={() => { stopAligning(); onChange(undefined); setMessage(null) }}>
              <Trash2 size={11} /> Remove
            </button>
          </div>
          {aligning && (
            <p role="status">
              {aligning === 'from' ? '1. Click a point on the drawing.' : '2. Click where that point belongs.'}
            </p>
          )}
        </>
      )}
      <div className="chip-grid">
        <button type="button" className="chip" disabled={busy} onClick={() => input.current?.click()}>
          <Upload size={11} /> {busy ? 'Reading…' : drawing ? 'Replace' : 'Import DXF'}
        </button>
        <label>
          Units{' '}
          <select value={units} onChange={(e) => setUnits(e.target.value)} disabled={busy}>
            {UNITS.map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </select>
        </label>
      </div>
      {message && <p className={message.error ? 'err' : 'muted'}>{message.text}</p>}
    </section>
  )
}
