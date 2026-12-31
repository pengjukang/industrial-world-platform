import { loadHmi } from './background.mjs'

export const open = () => loadHmi('http://127.0.0.1:4200/hmi', { HSM_TWIN_OFFLINE: true })
export const read = (w) => JSON.parse(w.eval('JSON.stringify(HSMTwin.snapshot())'))
export const run = (w, seconds) => w.eval(`HSMTwin.advance(${seconds}, 0.25)`)
export const until = (w, condition) =>
  w.eval(`{ let n = 0; while (!(${condition})) { if (++n > 9000) throw Error('never: ' + ${JSON.stringify(condition)}); HSMTwin.advance(1, 0.25) } }`)

export async function startLine(w) {
  await w.eval('calculateAllSchedules()')
  w.eval('applyScheduleToLine()')
  while (w.eval('LineSim.state') !== 'ready') await new Promise((r) => setTimeout(r, 20))
  w.eval('LineSim.start()')
}
