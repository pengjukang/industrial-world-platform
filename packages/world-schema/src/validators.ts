import type { EquipmentNode, Vec3, WorldDocument } from './schema.js'

export interface ValidationIssue {
  severity: 'error' | 'warning'
  code:
    | 'COLLISION'
    | 'DANGLING_FLOW_REF'
    | 'PASSLINE_MISMATCH'
    | 'OUTSIDE_BUILDING'
    | 'DUPLICATE_ID'
  message: string
  equipmentIds: string[]
}

export interface ValidationReport {
  valid: boolean
  errorCount: number
  warningCount: number
  issues: ValidationIssue[]
}

export function getPortWorldPosition(
  node: EquipmentNode,
  portId: string
): Vec3 | null {
  const port = node.ports.find((p) => p.id === portId)
  if (!port) return null
  const [lx, ly, lz] = port.localOffset
  const rotY = node.rotation[1] ?? 0
  const cos = Math.cos(rotY)
  const sin = Math.sin(rotY)
  const rx = lx * cos + lz * sin
  const rz = -lx * sin + lz * cos
  return [
    node.position[0] + rx * (node.scale[0] ?? 1),
    node.position[1] + ly * (node.scale[1] ?? 1),
    node.position[2] + rz * (node.scale[2] ?? 1),
  ]
}

interface AABB {
  minX: number
  maxX: number
  minY: number
  maxY: number
  minZ: number
  maxZ: number
}

function getEquipmentAABB(node: EquipmentNode): AABB {
  const w = (node.dimensions[0] * (node.scale[0] ?? 1)) / 2
  const h = node.dimensions[1] * (node.scale[1] ?? 1)
  const d = (node.dimensions[2] * (node.scale[2] ?? 1)) / 2
  // Conservative rotated XZ half-extents
  const rotY = Math.abs(node.rotation[1] ?? 0)
  const c = Math.abs(Math.cos(rotY))
  const s = Math.abs(Math.sin(rotY))
  const hw = w * c + d * s
  const hd = w * s + d * c
  return {
    minX: node.position[0] - hw,
    maxX: node.position[0] + hw,
    minY: node.position[1],
    maxY: node.position[1] + h,
    minZ: node.position[2] - hd,
    maxZ: node.position[2] + hd,
  }
}

function aabbIntersects(a: AABB, b: AABB, margin = 0.05): boolean {
  return (
    a.minX < b.maxX - margin &&
    a.maxX > b.minX + margin &&
    a.minY < b.maxY - margin &&
    a.maxY > b.minY + margin &&
    a.minZ < b.maxZ - margin &&
    a.maxZ > b.minZ + margin
  )
}

export function validateWorld(world: WorldDocument): ValidationReport {
  const issues: ValidationIssue[] = []
  const equipById = new Map<string, EquipmentNode>()

  // 1. Duplicate IDs
  for (const eq of world.equipment) {
    if (equipById.has(eq.id)) {
      issues.push({
        severity: 'error',
        code: 'DUPLICATE_ID',
        message: `Duplicate equipment id "${eq.id}"`,
        equipmentIds: [eq.id],
      })
    }
    equipById.set(eq.id, eq)
  }

  // 2. Pairwise AABB collision check
  const aabbs = world.equipment.map((eq) => ({ eq, box: getEquipmentAABB(eq) }))
  for (let i = 0; i < aabbs.length; i++) {
    for (let j = i + 1; j < aabbs.length; j++) {
      if (aabbIntersects(aabbs[i].box, aabbs[j].box)) {
        issues.push({
          severity: 'error',
          code: 'COLLISION',
          message: `Equipment "${aabbs[i].eq.name}" (${aabbs[i].eq.id}) overlaps with "${aabbs[j].eq.name}" (${aabbs[j].eq.id})`,
          equipmentIds: [aabbs[i].eq.id, aabbs[j].eq.id],
        })
      }
    }
  }

  // 3. Flow references & passline elevation checks
  for (const flow of world.flows) {
    const fromEq = equipById.get(flow.from.equipmentId)
    const toEq = equipById.get(flow.to.equipmentId)
    if (!fromEq || !toEq) {
      issues.push({
        severity: 'error',
        code: 'DANGLING_FLOW_REF',
        message: `Flow "${flow.name}" references missing equipment (${flow.from.equipmentId} -> ${flow.to.equipmentId})`,
        equipmentIds: [flow.from.equipmentId, flow.to.equipmentId],
      })
      continue
    }

    const fromPos = getPortWorldPosition(fromEq, flow.from.portId)
    const toPos = getPortWorldPosition(toEq, flow.to.portId)
    if (!fromPos || !toPos) {
      issues.push({
        severity: 'error',
        code: 'DANGLING_FLOW_REF',
        message: `Flow "${flow.name}" references missing port (${flow.from.portId} -> ${flow.to.portId})`,
        equipmentIds: [fromEq.id, toEq.id],
      })
      continue
    }

    if (flow.kind === 'strip' || flow.kind === 'conveyor') {
      const dy = Math.abs(fromPos[1] - toPos[1])
      if (dy > 0.25) {
        issues.push({
          severity: 'warning',
          code: 'PASSLINE_MISMATCH',
          message: `Passline elevation mismatch (${dy.toFixed(2)}m) on "${flow.name}" between ${fromEq.id} and ${toEq.id}`,
          equipmentIds: [fromEq.id, toEq.id],
        })
      }
    }
  }

  // 4. Building boundary containment warning
  const bldgById = new Map(world.buildings.map((b) => [b.id, b]))
  for (const { eq, box } of aabbs) {
    if (!eq.buildingId) continue
    const b = bldgById.get(eq.buildingId)
    if (!b) continue
    const halfX = b.dimensions[0] / 2
    const halfZ = b.dimensions[2] / 2
    const outX = box.minX < b.position[0] - halfX || box.maxX > b.position[0] + halfX
    const outZ = box.minZ < b.position[2] - halfZ || box.maxZ > b.position[2] + halfZ
    if (outX || outZ) {
      issues.push({
        severity: 'warning',
        code: 'OUTSIDE_BUILDING',
        message: `Equipment "${eq.name}" extends outside building "${b.name}" footprint`,
        equipmentIds: [eq.id],
      })
    }
  }

  const errorCount = issues.filter((i) => i.severity === 'error').length
  const warningCount = issues.filter((i) => i.severity === 'warning').length
  return {
    valid: errorCount === 0,
    errorCount,
    warningCount,
    issues,
  }
}
