/**
 * Converts one file: convertCad.js <input> <output.glb> <option>. The option is the up direction
 * (z or y) for CAD models, and the units for DXF drawings. Facts about a drawing go to stdout.
 * The hub runs this as its own process, so that a huge or broken file cannot take the hub down.
 */
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { readDrawing } from './dxf.js'
import { cadToGlb, drawingToGlb, type CadMesh } from './glb.js'

type Read = (content: Uint8Array, params: object) => { success: boolean; meshes?: CadMesh[] }
const load = createRequire(import.meta.url)('occt-import-js') as (options: object) => Promise<{
  ReadStepFile: Read
  ReadIgesFile: Read
}>

async function convertModel() {
  const occt = await load({ print: () => {}, printErr: () => {} })
  const read = /\.(igs|iges)$/i.test(input) ? occt.ReadIgesFile : occt.ReadStepFile
  const result = read(fs.readFileSync(input), { linearUnit: 'meter' })
  if (!result.success) throw new Error('This is not a readable STEP or IGES file')
  fs.writeFileSync(output, cadToGlb(result.meshes ?? [], option === 'y' ? 'y' : 'z'))
}

function convertDrawing() {
  const drawing = readDrawing(fs.readFileSync(input), option)
  fs.writeFileSync(output, drawingToGlb(drawing))
  const { size, units, skipped, unreadableTexts } = drawing
  process.stdout.write(JSON.stringify({ size, units, skipped, unreadableTexts }))
}

const [input, output, option] = process.argv.slice(2)
try {
  if (/\.dxf$/i.test(input)) convertDrawing()
  else await convertModel()
} catch (err) {
  process.stderr.write(err instanceof Error ? err.message : String(err))
  process.exit(1)
}
