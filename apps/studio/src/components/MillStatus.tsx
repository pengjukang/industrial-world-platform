import type { MillProcess } from '../types/telemetry'

const celsius = (value: number | null | undefined) =>
  value === null || value === undefined ? '' : `${value.toFixed(0)} °C`
const target = (value: number | null) => (value === null ? '' : ` (target ${value.toFixed(0)})`)
const join = (...parts: string[]) => parts.filter(Boolean).join(' • ')

function stages(p: MillProcess) {
  const { furnace, rougher, descaler, bar_descaler, coilbox, finishing, runout, coiler } = p
  return [
    {
      name: 'Furnace',
      slab: null,
      active: furnace.slabs.length > 0 || furnace.capacity === null,
      detail: join(
        furnace.capacity === null ? '' : `${furnace.slabs.length}/${furnace.capacity} slabs`,
        `soak ${celsius(furnace.zones.soak?.actual_c) || '–'}`
      ),
    },
    {
      name: 'Rougher',
      slab: (rougher ?? descaler ?? bar_descaler)?.slab ?? null,
      active: Boolean(rougher ?? descaler ?? bar_descaler),
      detail: rougher
        ? join(
            `pass ${rougher.pass ?? '–'}${rougher.passes === null ? '' : `/${rougher.passes}`} ${rougher.forward ? '→' : '←'}`,
            rougher.thickness_mm === null ? '' : `${rougher.thickness_mm.toFixed(0)} mm`,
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
      active: finishing.head_m !== null,
      detail:
        finishing.head_m === null
          ? 'empty'
          : join(
              finishing.phase,
              finishing.fdt_c !== null
                ? `FDT ${celsius(finishing.fdt_c)}${target(p.product.fdt_target_c)}`
                : ''
            ),
    },
    {
      name: 'Laminar cooling',
      slab: runout.slab,
      active: runout.head_m !== null,
      detail:
        runout.head_m === null
          ? 'empty'
          : runout.ct_c !== null
            ? `CT ${celsius(runout.ct_c)}${target(p.product.ct_target_c)}`
            : `head at ${Math.min(runout.head_m, runout.length_m).toFixed(0)} m`,
    },
    {
      name: 'Coiler',
      slab: coiler.slab,
      active: coiler.diameter_mm !== null,
      detail:
        coiler.diameter_mm === null
          ? 'empty'
          : join(
              coiler.progress === null ? '' : `${(coiler.progress * 100).toFixed(0)} %`,
              `Ø ${coiler.diameter_mm.toFixed(0)} mm`
            ),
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
            {stage.slab !== null && <em>{typeof stage.slab === 'number' ? `slab ${stage.slab}` : stage.slab}</em>}
          </span>
          <strong>{stage.detail}</strong>
        </div>
      ))}
    </div>
  )
}
