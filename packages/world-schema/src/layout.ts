import {
  ARCHETYPE_DEFAULT_DIMENSIONS,
  EquipmentArchetypeSchema,
  type EquipmentArchetype,
  type EquipmentNode,
  type FlowEdge,
  type FlowKind,
} from './schema.js'

export interface LayoutLineInput {
  lineId: string
  buildingId?: string
  startPosition: [number, number, number]
  spacing: number
  passlineHeight?: number
  flowKind?: FlowKind
  items: {
    id: string
    name: string
    archetype: EquipmentArchetype
  }[]
}

export function layoutProcessLine(input: LayoutLineInput): {
  equipment: EquipmentNode[]
  flows: FlowEdge[]
} {
  const passY = input.passlineHeight ?? 1.82
  const flowKind: FlowKind = input.flowKind ?? 'strip'
  const equipment: EquipmentNode[] = []
  const flows: FlowEdge[] = []

  input.items.forEach((item, idx) => {
    const dims = ARCHETYPE_DEFAULT_DIMENSIONS[item.archetype]
    const halfX = dims[0] / 2
    const x = input.startPosition[0] + idx * input.spacing
    const y = input.startPosition[1]
    const z = input.startPosition[2]

    equipment.push({
      id: item.id,
      name: item.name,
      archetype: item.archetype,
      buildingId: input.buildingId,
      lineId: input.lineId,
      position: [x, y, z],
      rotation: [0, 0, 0],
      scale: [1, 1, 1],
      dimensions: [...dims] as [number, number, number],
      ports: [
        { id: 'in', kind: 'passline_in', localOffset: [-halfX, passY, 0] },
        { id: 'out', kind: 'passline_out', localOffset: [halfX, passY, 0] },
      ],
      params: {},
      metadata: {},
    })

    if (idx > 0) {
      const prev = input.items[idx - 1]
      flows.push({
        id: `${input.lineId}_flow_${idx}`,
        name: `${prev.name} → ${item.name}`,
        kind: flowKind,
        from: { equipmentId: prev.id, portId: 'out' },
        to: { equipmentId: item.id, portId: 'in' },
        width: flowKind === 'strip' ? 1.55 : 1.1,
        color: flowKind === 'strip' ? '#dce6f2' : '#94a3b8',
      })
    }
  })

  return { equipment, flows }
}

/** Split CSV text into rows, honouring quoted fields. Blank and # lines are skipped. */
function parseCsv(text: string): string[][] {
  const rows: string[][] = []
  let row: string[] = []
  let field = ''
  let quoted = false
  const endRow = () => {
    row.push(field.trim())
    if (row.some((f) => f) && !row[0].startsWith('#')) rows.push(row)
    row = []
    field = ''
  }
  const chars = text.replace(/^\uFEFF/, '')
  for (let i = 0; i < chars.length; i++) {
    const c = chars[i]
    if (quoted) {
      if (c !== '"') field += c
      else if (chars[i + 1] === '"') field += chars[++i]
      else quoted = false
    } else if (c === '"' && field.trim() === '') {
      quoted = true
      field = ''
    } else if (c === ',') {
      row.push(field.trim())
      field = ''
    } else if (c === '\n') {
      endRow()
    } else {
      field += c
    }
  }
  if (quoted) throw new Error('CSV has an unclosed quote')
  endRow()
  return rows
}

/** Read an equipment schedule. Rotations are in radians. Throws on unreadable numbers. */
export function importEquipmentCsv(csvText: string): EquipmentNode[] {
  const rows = parseCsv(csvText)
  if (rows.length < 2) return []
  const headers = rows[0].map((h) => h.toLowerCase())

  const col = (row: string[], key: string): string => {
    const idx = headers.indexOf(key)
    return idx >= 0 && idx < row.length ? row[idx] : ''
  }

  const nodes: EquipmentNode[] = []
  for (let i = 1; i < rows.length; i++) {
    const row = rows[i]
    const num = (key: string, fallback: number): number => {
      const text = col(row, key)
      if (!text) return fallback
      const value = Number(text)
      if (!Number.isFinite(value)) {
        throw new Error(`CSV row ${i + 1}: "${text}" is not a number for ${key}`)
      }
      return value
    }
    const id = col(row, 'id') || `eq_${i}`
    const name = col(row, 'name') || id
    const rawArch = col(row, 'archetype') || 'generic_machine'
    const parsedArch = EquipmentArchetypeSchema.safeParse(rawArch)
    const archetype: EquipmentArchetype = parsedArch.success
      ? parsedArch.data
      : 'generic_machine'
    const dims = ARCHETYPE_DEFAULT_DIMENSIONS[archetype]

    const x = num('x', 0)
    const y = num('y', 0)
    const z = num('z', 0)
    const rotY = num('roty', 0)
    const w = num('width', dims[0])
    const h = num('height', dims[1])
    const d = num('depth', dims[2])

    nodes.push({
      id,
      name,
      archetype,
      buildingId: col(row, 'buildingid') || undefined,
      lineId: col(row, 'lineid') || undefined,
      position: [x, y, z],
      rotation: [0, rotY, 0],
      scale: [1, 1, 1],
      dimensions: [w, h, d],
      ports: [
        { id: 'in', kind: 'passline_in', localOffset: [-w / 2, 1.5, 0] },
        { id: 'out', kind: 'passline_out', localOffset: [w / 2, 1.5, 0] },
      ],
      params: {},
      metadata: { source: 'csv_import' },
    })
  }
  return nodes
}

export interface FloorplanBayInput {
  id: string
  name: string
  x: number
  z: number
  lengthX: number
  widthZ: number
  heightY?: number
  hasCrane?: boolean
}

export interface FloorplanSpec {
  id: string
  name: string
  bays: FloorplanBayInput[]
  equipment?: {
    id: string
    name: string
    archetype: EquipmentArchetype
    x: number
    z: number
    buildingId?: string
  }[]
}

export function importFloorplanSpec(spec: FloorplanSpec) {
  const buildings = spec.bays.map((b) => ({
    id: b.id,
    name: b.name,
    position: [b.x, 0, b.z] as [number, number, number],
    rotationY: 0,
    dimensions: [b.lengthX, b.heightY ?? 11, b.widthZ] as [number, number, number],
    crane:
      b.hasCrane !== false
        ? { enabled: true, capacityTons: 40, railHeight: (b.heightY ?? 11) - 2.2 }
        : undefined,
    style: {
      floorColor: '#111827',
      structureColor: '#1e293b',
      accentColor: '#eab308',
    },
  }))

  const equipment: EquipmentNode[] = (spec.equipment ?? []).map((item) => {
    const dims = ARCHETYPE_DEFAULT_DIMENSIONS[item.archetype]
    return {
      id: item.id,
      name: item.name,
      archetype: item.archetype,
      buildingId: item.buildingId,
      position: [item.x, 0, item.z],
      rotation: [0, 0, 0],
      scale: [1, 1, 1],
      dimensions: [...dims] as [number, number, number],
      ports: [
        { id: 'in', kind: 'passline_in', localOffset: [-dims[0] / 2, 1.5, 0] },
        { id: 'out', kind: 'passline_out', localOffset: [dims[0] / 2, 1.5, 0] },
      ],
      params: {},
      metadata: { source: 'floorplan_import' },
    }
  })

  return {
    version: '1.0' as const,
    id: spec.id,
    name: spec.name,
    description: 'Generated from 2D floorplan specification',
    units: 'meters' as const,
    campus: {
      size: [120, 80] as [number, number],
      groundColor: '#080d18',
      fogNear: 48,
      fogFar: 145,
    },
    buildings,
    equipment,
    flows: [],
    cameras: [
      {
        id: 'overview',
        label: 'Overview',
        position: [28, 22, 34] as [number, number, number],
        target: [0, 2, 0] as [number, number, number],
      },
    ],
    telemetryBindings: [],
  }
}
