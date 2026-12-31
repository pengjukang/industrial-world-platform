import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js'
import { z } from 'zod'
import {
  ARCHETYPE_DEFAULT_DIMENSIONS,
  EquipmentArchetypeSchema,
  FlowKindSchema,
  WorldDocumentSchema,
  importEquipmentCsv,
  importFloorplanSpec,
  layoutProcessLine,
  validateWorld,
  type WorldDocument,
} from '@forgeworld/schema'
import { createWorld, editWorld, openWorld, readWorld, type CommitResult } from './session.js'
import { listWorldFiles } from './store.js'

async function commitWorld(update: (world: WorldDocument) => WorldDocument) {
  return summarize(await editWorld(update))
}

function summarize({ world, savedPath, syncedToHub, shownInStudio }: CommitResult) {
  return { next: world, res: { worldId: world.id, savedPath, syncedToHub, shownInStudio } }
}

/** Agents pick ids themselves, so an add must never quietly replace something. */
function assertNew(items: { id: string }[], id: string, kind: string, hint: string) {
  if (items.some((item) => item.id === id)) {
    throw new Error(`${kind} "${id}" already exists. ${hint}`)
  }
}

const server = new McpServer({
  name: 'forgeworld-world-mcp',
  version: '0.1.0',
})

server.tool('list_worlds', 'List all industrial world JSON files in worlds/', {}, async () => {
  const currentWorld = await readWorld()
  return {
    content: [
      {
        type: 'text',
        text: JSON.stringify(
          { activeWorldId: currentWorld.id, worlds: listWorldFiles() },
          null,
          2
        ),
      },
    ],
  }
})

server.tool(
  'load_world',
  'Load an industrial world document by ID and sync it to the live 3D Studio',
  { worldId: z.string().describe('World file ID without .world.json suffix') },
  async ({ worldId }) => {
    const { world: currentWorld, syncedToHub } = await openWorld(worldId)
    const report = validateWorld(currentWorld)
    return {
      content: [
        {
          type: 'text',
          text: JSON.stringify(
            {
              loaded: currentWorld.id,
              name: currentWorld.name,
              buildings: currentWorld.buildings.length,
              equipment: currentWorld.equipment.length,
              flows: currentWorld.flows.length,
              syncedToHub,
              validation: report,
            },
            null,
            2
          ),
        },
      ],
    }
  }
)

server.tool(
  'get_world_summary',
  'Inspect the active industrial world structure, equipment list, camera bookmarks, and validation status',
  {},
  async () => {
    const currentWorld = await readWorld()
    const report = validateWorld(currentWorld)
    return {
      content: [
        {
          type: 'text',
          text: JSON.stringify(
            {
              id: currentWorld.id,
              name: currentWorld.name,
              buildings: currentWorld.buildings.map((b) => ({
                id: b.id,
                name: b.name,
                position: b.position,
                dimensions: b.dimensions,
              })),
              equipment: currentWorld.equipment.map((e) => ({
                id: e.id,
                name: e.name,
                archetype: e.archetype,
                position: e.position,
                buildingId: e.buildingId,
                lineId: e.lineId,
              })),
              flows: currentWorld.flows.length,
              cameras: currentWorld.cameras.map(({ id, label }) => ({ id, label })),
              validation: report,
            },
            null,
            2
          ),
        },
      ],
    }
  }
)

server.tool(
  'add_building',
  'Add a new industrial building bay to the active world. An id that exists is refused unless overwrite is true',
  {
    id: z.string(),
    name: z.string(),
    x: z.number(),
    z: z.number(),
    lengthX: z.number().default(36),
    heightY: z.number().default(11),
    widthZ: z.number().default(18),
    hasCrane: z.boolean().default(true),
    overwrite: z.boolean().default(false),
  },
  async ({ id, name, x, z: zPos, lengthX, heightY, widthZ, hasCrane, overwrite }) => {
    const { res } = await commitWorld((currentWorld) => {
      if (!overwrite) {
        assertNew(currentWorld.buildings, id, 'Building', 'Use another id, or set overwrite to true')
      }
      return {
        ...currentWorld,
        buildings: [
          ...currentWorld.buildings.filter((b) => b.id !== id),
          {
            id,
            name,
            position: [x, 0, zPos],
            rotationY: 0,
            dimensions: [lengthX, heightY, widthZ],
            crane: hasCrane
              ? { enabled: true, capacityTons: 40, railHeight: heightY - 2.2 }
              : undefined,
            style: {
              floorColor: '#111827',
              structureColor: '#1f2937',
              accentColor: '#eab308',
            },
          },
        ],
      }
    })
    return {
      content: [{ type: 'text', text: JSON.stringify({ added: id, ...res }, null, 2) }],
    }
  }
)

server.tool(
  'add_equipment',
  'Add a single new piece of industrial equipment to the active world. An id that exists is refused',
  {
    id: z.string(),
    name: z.string(),
    archetype: EquipmentArchetypeSchema,
    x: z.number(),
    y: z.number().default(0),
    z: z.number(),
    rotationY: z.number().default(0),
    buildingId: z.string().optional(),
    lineId: z.string().optional(),
    glbUrl: z.string().optional(),
  },
  async ({ id, name, archetype, x, y, z: zPos, rotationY, buildingId, lineId, glbUrl }) => {
    const dims = ARCHETYPE_DEFAULT_DIMENSIONS[archetype]
    const { next, res } = await commitWorld((currentWorld) => {
      assertNew(
        currentWorld.equipment,
        id,
        'Equipment',
        'Use another id, move_equipment to move it, or remove_equipment first to replace it'
      )
      return {
        ...currentWorld,
        equipment: [
          ...currentWorld.equipment,
          {
            id,
            name,
            archetype,
            buildingId,
            lineId,
            position: [x, y, zPos],
            rotation: [0, rotationY, 0],
            scale: [1, 1, 1],
            dimensions: [...dims] as [number, number, number],
            asset: glbUrl ? { glbUrl } : undefined,
            ports: [
              { id: 'in', kind: 'passline_in', localOffset: [-dims[0] / 2, 1.82, 0] },
              { id: 'out', kind: 'passline_out', localOffset: [dims[0] / 2, 1.82, 0] },
            ],
            params: {},
            metadata: {},
          },
        ],
      }
    })
    return {
      content: [
        {
          type: 'text',
          text: JSON.stringify(
            { added: id, ...res, validation: validateWorld(next) },
            null,
            2
          ),
        },
      ],
    }
  }
)

server.tool(
  'move_equipment',
  'Move or rotate an existing equipment node in the active world. Height and rotation stay as they are when left out',
  {
    id: z.string(),
    x: z.number(),
    y: z.number().optional(),
    z: z.number(),
    rotationY: z.number().optional(),
  },
  async ({ id, x, y, z: zPos, rotationY }) => {
    const { next, res } = await commitWorld((currentWorld) => {
      if (!currentWorld.equipment.some((e) => e.id === id)) {
        throw new Error(`Equipment "${id}" not found.`)
      }
      return {
        ...currentWorld,
        equipment: currentWorld.equipment.map((e) =>
          e.id === id
            ? {
                ...e,
                position: [x, y ?? e.position[1], zPos],
                rotation: [e.rotation[0], rotationY ?? e.rotation[1], e.rotation[2]],
              }
            : e
        ),
      }
    })
    return {
      content: [
        {
          type: 'text',
          text: JSON.stringify(
            { moved: id, ...res, validation: validateWorld(next) },
            null,
            2
          ),
        },
      ],
    }
  }
)

server.tool(
  'remove_equipment',
  'Remove an equipment node and any connected flow edges',
  { id: z.string() },
  async ({ id }) => {
    const { res } = await commitWorld((currentWorld) => {
      if (!currentWorld.equipment.some((e) => e.id === id)) {
        throw new Error(`Equipment "${id}" not found.`)
      }
      return {
        ...currentWorld,
        equipment: currentWorld.equipment.filter((e) => e.id !== id),
        flows: currentWorld.flows.filter(
          (f) => f.from.equipmentId !== id && f.to.equipmentId !== id
        ),
      }
    })
    return {
      content: [{ type: 'text', text: JSON.stringify({ removed: id, ...res }, null, 2) }],
    }
  }
)

server.tool(
  'layout_process_line',
  'Auto-layout an aligned industrial process line with connected flow edges along a passline. Repeating a lineId lays that line out again; ids used outside the line are refused',
  {
    lineId: z.string(),
    buildingId: z.string().optional(),
    startX: z.number(),
    startZ: z.number(),
    spacing: z.number().default(4.8),
    passlineHeight: z.number().default(1.82),
    flowKind: FlowKindSchema.default('strip'),
    items: z.array(
      z.object({
        id: z.string(),
        name: z.string(),
        archetype: EquipmentArchetypeSchema,
      })
    ),
  },
  async ({ lineId, buildingId, startX, startZ, spacing, passlineHeight, flowKind, items }) => {
    const laid = layoutProcessLine({
      lineId,
      buildingId,
      startPosition: [startX, 0, startZ],
      spacing,
      passlineHeight,
      flowKind,
      items,
    })
    const newIds = new Set(laid.equipment.map((e) => e.id))
    const { next, res } = await commitWorld((currentWorld) => {
      const taken = currentWorld.equipment.filter((e) => newIds.has(e.id) && e.lineId !== lineId)
      if (taken.length) {
        throw new Error(`Already used outside line "${lineId}": ${taken.map((e) => e.id).join(', ')}`)
      }
      return {
        ...currentWorld,
        equipment: [
          ...currentWorld.equipment.filter((e) => !newIds.has(e.id)),
          ...laid.equipment,
        ],
        flows: [
          ...currentWorld.flows.filter((f) => !f.id.startsWith(`${lineId}_flow_`)),
          ...laid.flows,
        ],
      }
    })
    return {
      content: [
        {
          type: 'text',
          text: JSON.stringify(
            {
              lineId,
              equipmentCount: laid.equipment.length,
              flowCount: laid.flows.length,
              ...res,
              validation: validateWorld(next),
            },
            null,
            2
          ),
        },
      ],
    }
  }
)

server.tool(
  'connect_flow',
  'Connect two equipment ports with a strip, conveyor, pipe, cable, or AGV path edge',
  {
    id: z.string(),
    name: z.string(),
    kind: FlowKindSchema,
    fromEquipmentId: z.string(),
    fromPortId: z.string().default('out'),
    toEquipmentId: z.string(),
    toPortId: z.string().default('in'),
    width: z.number().default(1.4),
    color: z.string().default('#38bdf8'),
  },
  async ({ id, name, kind, fromEquipmentId, fromPortId, toEquipmentId, toPortId, width, color }) => {
    const { next, res } = await commitWorld((currentWorld) => ({
      ...currentWorld,
      flows: [
        ...currentWorld.flows.filter((f) => f.id !== id),
        {
          id,
          name,
          kind,
          from: { equipmentId: fromEquipmentId, portId: fromPortId },
          to: { equipmentId: toEquipmentId, portId: toPortId },
          width,
          color,
        },
      ],
    }))
    return {
      content: [
        {
          type: 'text',
          text: JSON.stringify(
            { connected: id, ...res, validation: validateWorld(next) },
            null,
            2
          ),
        },
      ],
    }
  }
)

server.tool(
  'validate_world',
  'Run collision, passline elevation, port reference, and building containment checks',
  {},
  async () => {
    const currentWorld = await readWorld()
    return {
      content: [
        { type: 'text', text: JSON.stringify(validateWorld(currentWorld), null, 2) },
      ],
    }
  }
)

server.tool(
  'import_equipment_csv',
  'Import equipment nodes from CSV (headers: id,name,archetype,x,y,z,rotY,width,height,depth,buildingId,lineId)',
  { csv: z.string() },
  async ({ csv }) => {
    const imported = importEquipmentCsv(csv)
    const ids = new Set(imported.map((e) => e.id))
    const { next, res } = await commitWorld((currentWorld) => ({
      ...currentWorld,
      equipment: [
        ...currentWorld.equipment.filter((e) => !ids.has(e.id)),
        ...imported,
      ],
    }))
    return {
      content: [
        {
          type: 'text',
          text: JSON.stringify(
            { importedCount: imported.length, ...res, validation: validateWorld(next) },
            null,
            2
          ),
        },
      ],
    }
  }
)

server.tool(
  'import_floorplan_json',
  'Create and load a new 3D industrial world from a 2D floorplan JSON specification ({ id, name, bays, equipment }). Refuses an id that is already used, unless overwrite is true',
  {
    floorplanJson: z.string(),
    overwrite: z
      .boolean()
      .default(false)
      .describe('Replace the whole existing world with this id. Its machines, flows and cameras are lost'),
  },
  async ({ floorplanJson, overwrite }) => {
    const spec = JSON.parse(floorplanJson)
    const imported = WorldDocumentSchema.parse(importFloorplanSpec(spec))
    const { next, res } = summarize(await createWorld(imported, overwrite))
    return {
      content: [
        {
          type: 'text',
          text: JSON.stringify(
            {
              createdWorldId: next.id,
              bays: next.buildings.length,
              equipment: next.equipment.length,
              ...res,
              validation: validateWorld(next),
            },
            null,
            2
          ),
        },
      ],
    }
  }
)

async function main() {
  const transport = new StdioServerTransport()
  await server.connect(transport)
}

main().catch((err) => {
  console.error('[forgeworld-world-mcp] Fatal error:', err)
  process.exit(1)
})
