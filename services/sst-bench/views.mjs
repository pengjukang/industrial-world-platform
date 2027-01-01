// Writes the signals and charts of the SST dashboard for the Studio. Run with:
// node services/sst-bench/views.mjs <dashboard_page.html> services/sst-bench/cases.json > apps/studio/src/live/sstViews.json
import fs from 'node:fs'
const src = fs.readFileSync(process.argv[2], 'utf8')
const META = JSON.parse(fs.readFileSync(process.argv[3])).model
const a = src.indexOf('const SIG = {'), b = src.indexOf('const COL = [')
const { SIG, VIEWS } = new Function('META', src.slice(a, b) + '; return {SIG, VIEWS}')(META)
const views = {}, used = new Set()
for (const [id, [group, title, panels]] of Object.entries(VIEWS)) {
  if (id.startsWith('cosim') || id === 'sw_wave') continue // these need the switched model
  views[id] = { group, title, panels: panels.map(([t, keys, o = {}]) => {
    const k = keys.filter((x) => !x.endsWith('2') || !SIG[x.slice(0, -1)] || SIG[x.slice(0,-1)] !== SIG[x])
    k.forEach((x) => used.add(x))
    const p = { title: t, keys: k }
    if (o.n) p.note = o.n.replace(/Sampled every 0.5 or 1 ms\. ?/, 'Sampled every 0.5 ms. ').replace(/ The peak-current tile.*$/, '').trim()
    if (o.range) p.range = o.range
    if (o.zero) p.zero = true
    if (o.flags) p.flags = true
    if (o.ref) p.ref = o.ref()
    return p }) }
}
const signals = Object.fromEntries(Object.entries(SIG).filter(([k]) => used.has(k)))
console.log(JSON.stringify({ signals, views }, null, 1))
