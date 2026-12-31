/** Writes what was read from a CAD file or a drawing as one GLB model. */
import type { Drawing } from './dxf.js'

type Rgb = [number, number, number]

/** A mesh as occt-import-js returns it, in metres. */
export interface CadMesh {
  color?: Rgb
  brep_faces: { first: number; last: number; color: Rgb | null }[]
  attributes: { position: { array: number[] }; normal?: { array: number[] } }
  index: { array: number[] }
}

const GREY: Rgb = [0.4, 0.42, 0.45]

interface Part {
  color: Rgb
  positions: Float32Array
  normals: Float32Array
  indices: Uint32Array
}

/** The faces of one mesh, split by colour. */
function split(mesh: CadMesh): Part[] {
  const { array: index } = mesh.index
  const { array: position } = mesh.attributes.position
  const normal = mesh.attributes.normal?.array
  const own = mesh.color ?? GREY
  const byColor = new Map<string, { color: Rgb; corners: number[] }>()
  const add = (color: Rgb, first: number, last: number) => {
    const key = color.join()
    if (!byColor.has(key)) byColor.set(key, { color, corners: [] })
    const { corners } = byColor.get(key)!
    for (let i = first * 3; i < last * 3 + 3; i++) corners.push(index[i])
  }
  if (mesh.brep_faces.length) {
    for (const f of mesh.brep_faces) add(f.color ?? own, f.first, f.last)
  } else {
    add(own, 0, index.length / 3 - 1)
  }

  return [...byColor.values()].map(({ color, corners }) => {
    const renumbered = new Map<number, number>()
    for (const c of corners) if (!renumbered.has(c)) renumbered.set(c, renumbered.size)
    const pick = (from: number[] | undefined) => {
      const to = new Float32Array(renumbered.size * 3)
      if (from) for (const [a, b] of renumbered) for (let k = 0; k < 3; k++) to[b * 3 + k] = from[a * 3 + k]
      return to
    }
    return {
      color,
      positions: pick(position),
      normals: pick(normal),
      indices: Uint32Array.from(corners, (c) => renumbered.get(c)!),
    }
  })
}

/**
 * Most CAD files have Z up and their own origin. The model gets Y up, with its middle
 * above the origin and its lowest point on the floor, like the other models.
 */
function place(parts: Part[], up: 'z' | 'y'): void {
  const min = [Infinity, Infinity, Infinity]
  const max = [-Infinity, -Infinity, -Infinity]
  for (const { positions, normals } of parts) {
    for (let i = 0; i < positions.length; i += 3) {
      if (up === 'z') {
        for (const a of [positions, normals]) {
          const y = a[i + 1]
          a[i + 1] = a[i + 2]
          a[i + 2] = -y
        }
      }
      for (let k = 0; k < 3; k++) {
        min[k] = Math.min(min[k], positions[i + k])
        max[k] = Math.max(max[k], positions[i + k])
      }
    }
  }
  const shift = [(min[0] + max[0]) / 2, min[1], (min[2] + max[2]) / 2]
  for (const { positions } of parts) {
    for (let i = 0; i < positions.length; i++) positions[i] -= shift[i % 3]
  }
}

/** One shape per colour, because every separate shape costs drawing time. */
function join(parts: Part[]): Part[] {
  const byColor = new Map<string, Part[]>()
  for (const p of parts) {
    const key = p.color.join()
    byColor.set(key, [...(byColor.get(key) ?? []), p])
  }
  return [...byColor.values()].map((same) => {
    const vertices = same.reduce((n, p) => n + p.positions.length, 0)
    const corners = same.reduce((n, p) => n + p.indices.length, 0)
    const out: Part = {
      color: same[0].color,
      positions: new Float32Array(vertices),
      normals: new Float32Array(vertices),
      indices: new Uint32Array(corners),
    }
    let v = 0
    let c = 0
    for (const p of same) {
      out.positions.set(p.positions, v)
      out.normals.set(p.normals, v)
      for (let i = 0; i < p.indices.length; i++) out.indices[c + i] = p.indices[i] + v / 3
      v += p.positions.length
      c += p.indices.length
    }
    return out
  })
}

function bounds(positions: Float32Array) {
  const min = [Infinity, Infinity, Infinity]
  const max = [-Infinity, -Infinity, -Infinity]
  for (let i = 0; i < positions.length; i++) {
    min[i % 3] = Math.min(min[i % 3], positions[i])
    max[i % 3] = Math.max(max[i % 3], positions[i])
  }
  return { min, max }
}

interface Shape {
  positions: Float32Array
  /** Without these the shape is a set of separate lines. */
  surface?: { normals: Float32Array; indices: Uint32Array }
  material: object
}

function pack(shapes: Shape[], extensionsUsed?: string[]): Buffer {
  const chunks: Buffer[] = []
  const bufferViews: object[] = []
  const accessors: object[] = []
  let size = 0
  const add = (data: Float32Array | Uint32Array, accessor: object, target: number) => {
    const bytes = Buffer.from(data.buffer, data.byteOffset, data.byteLength)
    bufferViews.push({ buffer: 0, byteOffset: size, byteLength: bytes.length, target })
    accessors.push({ bufferView: bufferViews.length - 1, ...accessor })
    chunks.push(bytes)
    size += bytes.length
    return accessors.length - 1
  }
  const primitives = shapes.map((p, material) => {
    const count = p.positions.length / 3
    const FLOAT = 5126
    const UINT = 5125
    const POSITION = add(p.positions, { componentType: FLOAT, count, type: 'VEC3', ...bounds(p.positions) }, 34962)
    if (!p.surface) return { attributes: { POSITION }, mode: 1, material }
    const { normals, indices } = p.surface
    const NORMAL = add(normals, { componentType: FLOAT, count, type: 'VEC3' }, 34962)
    return {
      attributes: { POSITION, NORMAL },
      indices: add(indices, { componentType: UINT, count: indices.length, type: 'SCALAR' }, 34963),
      material,
    }
  })
  const json = Buffer.from(
    JSON.stringify({
      asset: { version: '2.0', generator: 'ForgeWorld CAD import' },
      scene: 0,
      scenes: [{ nodes: [0] }],
      nodes: [{ mesh: 0 }],
      meshes: [{ primitives }],
      materials: shapes.map((p) => p.material),
      extensionsUsed,
      buffers: [{ byteLength: size }],
      bufferViews,
      accessors,
    })
  )
  const text = Buffer.concat([json, Buffer.alloc((4 - (json.length % 4)) % 4, ' ')])
  const head = (length: number, type: number) => {
    const b = Buffer.alloc(8)
    b.writeUInt32LE(length, 0)
    b.writeUInt32LE(type, 4)
    return b
  }
  const file = Buffer.alloc(12)
  file.write('glTF', 0)
  file.writeUInt32LE(2, 4)
  file.writeUInt32LE(12 + 8 + text.length + 8 + size, 8)
  return Buffer.concat([file, head(text.length, 0x4e4f534a), text, head(size, 0x004e4942), ...chunks])
}

/** Colours are linear, both in what the CAD reader returns and in GLB. */
export function cadToGlb(meshes: CadMesh[], up: 'z' | 'y'): Buffer {
  const parts = meshes.filter((m) => m.index.array.length).flatMap(split)
  if (parts.length === 0) throw new Error('There are no surfaces or solids in this file. If it is an assembly that refers to other files, export it as one file')
  place(parts, up)
  return pack(
    join(parts).map(({ color, positions, normals, indices }) => ({
      positions,
      surface: { normals, indices },
      material: {
        doubleSided: true,
        pbrMetallicRoughness: { baseColorFactor: [...color, 1], metallicFactor: 0.2, roughnessFactor: 0.6 },
      },
    }))
  )
}

const linear = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)

/** The drawing lies flat at height 0. */
export function drawingToGlb({ lines }: Drawing): Buffer {
  const unlit = 'KHR_materials_unlit'
  const shapes = [...lines.values()].map(({ color, points }) => {
    const positions = new Float32Array((points.length / 2) * 3)
    for (let i = 0; i < points.length / 2; i++) {
      positions[i * 3] = points[i * 2]
      positions[i * 3 + 2] = points[i * 2 + 1]
    }
    return {
      positions,
      material: {
        extensions: { [unlit]: {} },
        pbrMetallicRoughness: { baseColorFactor: [...color.map(linear), 1] },
      },
    }
  })
  return pack(shapes, [unlit])
}
