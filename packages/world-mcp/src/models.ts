/** 3D models uploaded in the Studio, kept in assets/uploads as GLB. */
import { execFile } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const UPLOADS_DIR =
  process.env.FORGEWORLD_UPLOADS_DIR || path.resolve(HERE, '..', '..', '..', 'assets', 'uploads')
export const MAX_MODEL_BYTES = 200 * 1024 * 1024
// Some browsers give up on an answer after 5 minutes.
const CONVERT_MINUTES = 4

let converting = false

async function convert(source: Buffer, extension: string, up: string): Promise<Buffer> {
  if (converting) throw new Error('Another CAD file is being converted. Try again when it is done')
  converting = true
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'forgeworld-cad-'))
  try {
    const input = path.join(folder, `model.${extension}`)
    const output = path.join(folder, 'model.glb')
    fs.writeFileSync(input, source)
    await promisify(execFile)(
      process.execPath,
      ['--max-old-space-size=8192', path.join(HERE, 'convertCad.js'), input, output, up],
      { timeout: CONVERT_MINUTES * 60_000, killSignal: 'SIGKILL' }
    ).catch((err) => {
      if (err.killed) throw new Error(`The conversion took more than ${CONVERT_MINUTES} minutes and was stopped`)
      // Only the converter's own errors end with exit code 1 and a short text.
      const known = err.code === 1 && err.stderr && err.stderr.length < 200
      throw new Error(known ? err.stderr : 'The conversion failed. The file may be damaged or too detailed')
    })
    return fs.readFileSync(output)
  } finally {
    converting = false
    fs.rmSync(folder, { recursive: true, force: true })
  }
}

function checkGlb(data: Buffer): Buffer {
  if (data.length < 20 || data.toString('latin1', 0, 4) !== 'glTF' || data.readUInt32LE(8) !== data.length) {
    throw new Error('This is not a complete GLB file')
  }
  return data
}

/** Saves under a free name. Uploading the same model again uses the file that is there. */
function save(stem: string, glb: Buffer): string {
  fs.mkdirSync(UPLOADS_DIR, { recursive: true })
  for (let n = 1; ; n++) {
    const name = `${stem}${n === 1 ? '' : `-${n}`}.glb`
    const target = path.join(UPLOADS_DIR, name)
    if (fs.existsSync(target)) {
      if (fs.readFileSync(target).equals(glb)) return name
      continue
    }
    // Written under another name first, so that a crash cannot leave half a model.
    const partial = `${target}.part`
    fs.writeFileSync(partial, glb)
    fs.renameSync(partial, target)
    return name
  }
}

/** Keeps a model from the Studio, converted when it is STEP or IGES. Returns its address there. */
export async function addModel(fileName: string, data: Buffer, up: string): Promise<{ url: string }> {
  const [, base, extension] = /^(.*)\.([^.]+)$/.exec(fileName) ?? ['', '', '']
  const type = extension.toLowerCase()
  let glb: Buffer
  if (['step', 'stp', 'iges', 'igs'].includes(type)) glb = checkGlb(await convert(data, type, up))
  else if (type === 'glb') glb = checkGlb(data)
  else throw new Error('Use a STEP (.step, .stp), IGES (.iges, .igs) or GLB (.glb) file')
  const stem = base
    .normalize('NFC')
    .replace(/[^\p{L}\p{N}_-]+/gu, '_')
    .slice(0, 60)
  return { url: `/uploads/${encodeURIComponent(save(stem || 'model', glb))}` }
}
