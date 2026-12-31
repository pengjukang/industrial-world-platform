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

export function importEquipmentCsv(csvText: string): EquipmentNode[] {
  const lines = csvText
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l.length > 0 && !l.startsWith('#'))

  if (lines.length < 2) return []
  const headers = lines[0].split(',').map((h) => h.trim().toLowerCase())

  const col = (row: string[], key: string): string => {
    const idx = headers.indexOf(key)
    return idx >= 0 && idx < row.length ? row[idx].trim() : ''
  }

  const nodes: EquipmentNode[] = []
  for (let i = 1; i < lines.length; i++) {
    const row = lines[i].split(',')
    const id = col(row, 'id') || `eq_${i}`
    const name = col(row, 'name') || id
    const rawArch = col(row, 'archetype') || 'generic_machine'
    const parsedArch = EquipmentArchetypeSchema.safeParse(rawArch)
    const archetype: EquipmentArchetype = parsedArch.success
      ? parsedArch.data
      : 'generic_machine'
    const dims = ARCHETYPE_DEFAULT_DIMENSIONS[archetype]

    const x = Number.parseFloat(col(row, 'x')) || 0
    const y = Number.parseFloat(col(row, 'y')) || 0
    const z = Number.parseFloat(col(row, 'z')) || 0
    const rotY = Number.parseFloat(col(row, 'roty')) || 0
    const w = Number.parseFloat(col(row, 'width')) || dims[0]
    const h = Number.parseFloat(col(row, 'height')) || dims[1]
    const d = Number.parseFloat(col(row, 'depth')) || dims[2]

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
