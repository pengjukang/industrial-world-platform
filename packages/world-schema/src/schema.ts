import { z } from 'zod'

export const Vec3Schema = z.tuple([z.number(), z.number(), z.number()])
export type Vec3 = z.infer<typeof Vec3Schema>

export const EquipmentArchetypeSchema = z.enum([
  'mill_stand_4hi',
  'mill_stand_6hi',
  'coiler',
  'furnace',
  'descaler',
  'coilbox',
  'crop_shear',
  'laminar_cooling',
  'conveyor',
  'tank',
  'cabinet',
  'robot_cell',
  'pipe_rack',
  'agv',
  'control_pulpit',
  // 35 kV substation and data center
  'line_gantry',
  'surge_arrester',
  'disconnector',
  'instrument_transformer',
  'switchgear_panel',
  'sst_phase',
  'battery_container',
  'server_rack',
  'cdu',
  'generic_machine',
])
export type EquipmentArchetype = z.infer<typeof EquipmentArchetypeSchema>

export const PortKindSchema = z.enum([
  'passline_in',
  'passline_out',
  'pipe_in',
  'pipe_out',
  'power_in',
  'power_out',
  'data',
])
export type PortKind = z.infer<typeof PortKindSchema>

export const EquipmentPortSchema = z.object({
  id: z.string().min(1),
  kind: PortKindSchema,
  localOffset: Vec3Schema,
})
export type EquipmentPort = z.infer<typeof EquipmentPortSchema>

export const EquipmentNodeSchema = z.object({
  id: z.string().min(1),
  name: z.string().min(1),
  archetype: EquipmentArchetypeSchema,
  buildingId: z.string().optional(),
  lineId: z.string().optional(),
  position: Vec3Schema,
  rotation: Vec3Schema.default([0, 0, 0]),
  scale: Vec3Schema.default([1, 1, 1]),
  dimensions: Vec3Schema.default([2.2, 3.0, 2.2]), // [width X, height Y, depth Z] in meters
  asset: z
    .object({
      // blob: links die with the browser tab that made them, so never keep one.
      glbUrl: z
        .string()
        .optional()
        .transform((url) => (url?.startsWith('blob:') ? undefined : url)),
      generator: z.string().optional(),
    })
    .optional(),
  ports: z.array(EquipmentPortSchema).default([]),
  params: z.record(z.string(), z.union([z.number(), z.string(), z.boolean()])).default({}),
  metadata: z.record(z.string(), z.string()).default({}),
})
export type EquipmentNode = z.infer<typeof EquipmentNodeSchema>

export const BuildingBaySchema = z.object({
  id: z.string().min(1),
  name: z.string().min(1),
  position: Vec3Schema, // center X, floor Y, center Z
  rotationY: z.number().default(0),
  dimensions: Vec3Schema, // [length X, height Y, width Z] in meters
  crane: z
    .object({
      enabled: z.boolean().default(true),
      capacityTons: z.number().default(40),
      railHeight: z.number().default(8.8),
    })
    .optional(),
  style: z
    .object({
      floorColor: z.string().default('#111827'),
      structureColor: z.string().default('#1f2937'),
      accentColor: z.string().default('#eab308'),
    })
    .prefault({}),
})
export type BuildingBay = z.infer<typeof BuildingBaySchema>

export const FlowKindSchema = z.enum([
  'strip',
  'conveyor',
  'pipe',
  'cable',
  'agv_path',
])
export type FlowKind = z.infer<typeof FlowKindSchema>

export const FlowEdgeSchema = z.object({
  id: z.string().min(1),
  name: z.string().min(1),
  kind: FlowKindSchema,
  from: z.object({
    equipmentId: z.string().min(1),
    portId: z.string().min(1),
  }),
  to: z.object({
    equipmentId: z.string().min(1),
    portId: z.string().min(1),
  }),
  width: z.number().positive().default(1.4),
  color: z.string().default('#cbd5e1'),
  /** Corners in world coordinates, for a cable or pipe that does not run straight from port to port. */
  path: z.array(Vec3Schema).optional(),
  telemetryTag: z.string().optional(),
})
export type FlowEdge = z.infer<typeof FlowEdgeSchema>

export const CameraBookmarkSchema = z.object({
  id: z.string().min(1),
  label: z.string().min(1),
  position: Vec3Schema,
  target: Vec3Schema,
})
export type CameraBookmark = z.infer<typeof CameraBookmarkSchema>

export const TelemetryBindingSchema = z.object({
  tag: z.string().min(1),
  equipmentId: z.string().min(1),
  property: z.enum([
    'rpm',
    'speed',
    'temperature',
    'tension',
    'force',
    'power',
    'status',
  ]),
  unit: z.string().default(''),
  nominal: z.number().default(0),
  warnThreshold: z.number().optional(),
  alarmThreshold: z.number().optional(),
})
export type TelemetryBinding = z.infer<typeof TelemetryBindingSchema>

/** A layout drawing on the floor, converted from DXF to a GLB of lines in metres. */
export const FloorDrawingSchema = z.object({
  name: z.string(),
  url: z.string(),
  /** Where the middle of the drawing lies: x and z in metres. */
  position: z.tuple([z.number(), z.number()]).default([0, 0]),
  rotationY: z.number().default(0),
})
export type FloorDrawing = z.infer<typeof FloorDrawingSchema>

export const WorldDocumentSchema = z.object({
  version: z.literal('1.0').default('1.0'),
  id: z.string().min(1),
  name: z.string().min(1),
  description: z.string().default(''),
  units: z.literal('meters').default('meters'),
  campus: z
    .object({
      size: z.tuple([z.number(), z.number()]).default([120, 80]),
      groundColor: z.string().default('#090e1a'),
      fogNear: z.number().default(45),
      fogFar: z.number().default(135),
    })
    .prefault({}),
  drawing: FloorDrawingSchema.optional(),
  buildings: z.array(BuildingBaySchema).default([]),
  equipment: z.array(EquipmentNodeSchema).default([]),
  flows: z.array(FlowEdgeSchema).default([]),
  cameras: z.array(CameraBookmarkSchema).default([]),
  telemetryBindings: z.array(TelemetryBindingSchema).default([]),
})
export type WorldDocument = z.infer<typeof WorldDocumentSchema>

export const ARCHETYPE_DEFAULT_DIMENSIONS: Record<EquipmentArchetype, Vec3> = {
  mill_stand_4hi: [1.8, 4.9, 3.4],
  mill_stand_6hi: [2.1, 5.6, 3.6],
  coiler: [2.2, 2.8, 3.1],
  furnace: [7.5, 4.2, 3.8],
  descaler: [1.4, 3.2, 3.0],
  coilbox: [2.4, 4.4, 3.2],
  crop_shear: [2.4, 3.2, 3.0],
  laminar_cooling: [8.0, 4.0, 3.2],
  conveyor: [6.0, 1.3, 1.9],
  tank: [2.8, 4.6, 2.8],
  cabinet: [1.6, 2.4, 1.1],
  robot_cell: [3.0, 2.9, 3.0],
  pipe_rack: [10.0, 5.2, 1.8],
  agv: [2.8, 1.6, 1.8],
  control_pulpit: [5.4, 5.2, 3.4],
  line_gantry: [1.2, 9.0, 8.0],
  surge_arrester: [1.0, 4.2, 5.0],
  disconnector: [2.6, 4.2, 5.0],
  instrument_transformer: [1.0, 4.2, 5.0],
  switchgear_panel: [1.0, 2.4, 1.4],
  sst_phase: [6.4, 3.8, 1.6],
  battery_container: [6.06, 2.9, 2.44],
  server_rack: [0.6, 2.3, 1.2],
  cdu: [0.8, 2.3, 1.2],
  generic_machine: [2.4, 2.6, 2.2],
}
