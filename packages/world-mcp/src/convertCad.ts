/**
 * Converts one CAD file: convertCad.js <input> <output.glb> <z|y>.
 * The hub runs this as its own process, so that a huge or broken file cannot take the hub down.
 */
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { cadToGlb, type CadMesh } from './glb.js'

type Read = (content: Uint8Array, params: object) => { success: boolean; meshes?: CadMesh[] }
const load = createRequire(import.meta.url)('occt-import-js') as (options: object) => Promise<{
  ReadStepFile: Read
  ReadIgesFile: Read
}>

const [input, output, up] = process.argv.slice(2)
try {
  const occt = await load({ print: () => {}, printErr: () => {} })
  const read = /\.(igs|iges)$/i.test(input) ? occt.ReadIgesFile : occt.ReadStepFile
  const result = read(fs.readFileSync(input), { linearUnit: 'meter' })
  if (!result.success) throw new Error('This is not a readable STEP or IGES file')
  fs.writeFileSync(output, cadToGlb(result.meshes ?? [], up === 'y' ? 'y' : 'z'))
} catch (err) {
  process.stderr.write(err instanceof Error ? err.message : String(err))
  process.exit(1)
}
