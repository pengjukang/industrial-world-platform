/**
 * Runs the hot strip mill HMI without a browser, so the 3D factory has a live process
 * even when nobody has the HMI open. Started by the simulation bridge:
 *   node background.mjs http://127.0.0.1:4200/hmi <model version>
 */
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { JSDOM, VirtualConsole } from 'jsdom'

const HMI = new URL('./hmi/hot_strip_mill_sim_v3_MVP11.html', import.meta.url)
const PUBLISHER = new URL('./publisher.js', import.meta.url)

/** Stands in for a canvas: accepts every drawing call and draws nothing. */
const blankCanvas = new Proxy(function () {}, {
  get: (_, key) => (key === Symbol.toPrimitive ? () => 0 : blankCanvas),
  apply: () => blankCanvas,
  set: () => true,
})

export async function loadHmi(url, globals) {
  const virtualConsole = new VirtualConsole()
  virtualConsole.on('error', (...args) => console.error(...args))
  virtualConsole.on('jsdomError', (error) => console.error(error.message))
  const { window } = new JSDOM(await readFile(HMI, 'utf8'), {
    url,
    runScripts: 'dangerously',
    virtualConsole,
    beforeParse(w) {
      w.HTMLCanvasElement.prototype.getContext = () => blankCanvas
      w.requestAnimationFrame = () => 0
      w.cancelAnimationFrame = () => {}
      Object.assign(w, globals)
    },
  })
  await new Promise((resolve) => window.addEventListener('load', () => setTimeout(resolve, 0)))
  // Drawing the page takes far longer than the models themselves.
  window.eval('LineSim.updateDisplay = () => {}; SecondaryDescaler.setSprayActive = () => {}')
  window.eval(await readFile(PUBLISHER, 'utf8'))
  return window
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  await loadHmi(process.argv[2], {
    HSM_TWIN_BACKGROUND: { model: process.argv[3], closed: () => process.exit(0) },
  })
}
