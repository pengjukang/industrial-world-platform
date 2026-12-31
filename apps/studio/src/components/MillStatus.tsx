import type { MillProcess } from '../types/telemetry'

const celsius = (value: number | null | undefined) =>
  value === null || value === undefined ? '' : `${value.toFixed(0)} °C`
const join = (...parts: string[]) => parts.filter(Boolean).join(' • ')

function stages(p: MillProcess) {
  const { furnace, rougher, descaler, bar_descaler, coilbox, finishing, runout, coiler } = p
  return [
    {
      name: 'Furnace',
      slab: null,
      active: furnace.slabs.length > 0,
      detail: join(
        `${furnace.slabs.length}/${furnace.capacity} slabs`,
        `soak ${celsius(furnace.zones.soak?.actual_c)}`
      ),
    },
    {
      name: 'Rougher',
      slab: (rougher ?? descaler ?? bar_descaler)?.slab ?? null,
      active: Boolean(rougher ?? descaler ?? bar_descaler),
      detail: rougher
        ? join(
            `pass ${rougher.pass}/${rougher.passes} ${rougher.forward ? '→' : '←'}`,
            `${rougher.thickness_mm.toFixed(0)} mm`,
            celsius(rougher.temp_c)
          )
        : descaler
          ? join('DESC descaling', celsius(descaler.temp_c))
          : bar_descaler
            ? join('FSB descaling', celsius(bar_descaler.temp_c))
            : 'empty',
    },
    {
      name: 'Coilbox',
      slab: coilbox?.slab ?? null,
      active: coilbox !== null,
      detail: coilbox ? join(coilbox.state, celsius(coilbox.temp_c)) : 'empty',
    },
    {
      name: 'Finishing F1–F7',
      slab: finishing.slab,
      active: finishing.slab !== null,
      detail:
        finishing.slab === null
          ? 'empty'
          : join(
              finishing.phase,
              finishing.fdt_c !== null
                ? `FDT ${celsius(finishing.fdt_c)} (target ${p.product.fdt_target_c})`
                : ''
            ),
    },
    {
      name: 'Laminar cooling',
      slab: runout.slab,
      active: runout.slab !== null,
      detail:
        runout.slab === null
          ? 'empty'
          : runout.ct_c !== null
            ? `CT ${celsius(runout.ct_c)} (target ${p.product.ct_target_c})`
            : `head at ${Math.min(runout.head_m ?? 0, runout.length_m).toFixed(0)} m`,
    },
    {
      name: 'Coiler',
      slab: coiler.slab,
      active: coiler.slab !== null,
      detail:
        coiler.slab === null
          ? 'empty'
          : join(`${(coiler.progress * 100).toFixed(0)} %`, `Ø ${coiler.diameter_mm?.toFixed(0)} mm`),
    },
  ]
}

/** Where the material is along the line, stage by stage. */
export function MillStatus({ process }: { process: MillProcess }) {
  return (
    <div className="mill-status">
      {stages(process).map((stage) => (
        <div key={stage.name} className={`mill-stage ${stage.active ? 'active' : ''}`}>
          <span>
            {stage.name}
            {stage.slab !== null && <em>slab {stage.slab}</em>}
          </span>
          <strong>{stage.detail}</strong>
        </div>
      ))}
    </div>
  )
}
