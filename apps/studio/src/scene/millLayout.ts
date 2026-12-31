import type { WorldDocument } from '@forgeworld/schema'

/** Pairs of [process position in m, 3D x], in ascending order. */
type Track = [number, number][]

export function toX(track: Track, metres: number): number {
  if (metres <= track[0][0]) return track[0][1]
  for (let i = 1; i < track.length; i++) {
    const [m1, x1] = track[i]
    if (metres > m1) continue
    const [m0, x0] = track[i - 1]
    return x0 + ((x1 - x0) * (metres - m0)) / (m1 - m0)
  }
  return track[track.length - 1][1]
}

const BANKS = 12
const BANK_PITCH_M = 10
const BANK_LENGTH_M = 8
const RUNOUT_LENGTH_M = 120
const MODEL_STANDS = 7

/**
 * Ties positions in the mill model to the equipment in the 3D world. The 3D line is
 * shorter than the modelled one, so each section is scaled between its own machines.
 */
export function millLayout(world: WorldDocument, standSpacingM: number) {
  const byId = new Map(world.equipment.map((e) => [e.id, e]))
  const find = (...ids: string[]) => ids.map((id) => byId.get(id)).find(Boolean)

  const furnace = find('hsm_furnace_1')
  const rougher = find('hsm_rougher_rm', 'hsm_rougher_r1')
  const coiler = find('hsm_coiler_1', 'hsm_downcoiler_1')
  const stands = Array.from({ length: MODEL_STANDS }, (_, i) => find(`hsm_f${i + 1}`)).flatMap(
    (e) => (e ? [e.position[0]] : [])
  )
  const coolers = [1, 2, 3].flatMap((i) => {
    const unit = find(`hsm_rot_bank_${i}`, `hsm_laminar_${i}`)
    return unit ? [unit] : []
  })
  if (!furnace || !rougher || !coiler || stands.length < 2 || coolers.length === 0) return null

  const shear = find('hsm_crop_shear')
  const xRougher = rougher.position[0]
  const coilbox = find('hsm_coilbox')
  const xCoilbox = coilbox ? coilbox.position[0] : shear ? shear.position[0] - 2.6 : (xRougher + stands[0]) / 2
  const xDelivery = coolers[0].position[0] - coolers[0].dimensions[0] / 2 - 0.3
  const banksPerCooler = Math.ceil(BANKS / coolers.length)

  const finishing: Track = [
    ...stands.map((x, i): [number, number] => [i * standSpacingM, x]),
    [MODEL_STANDS * standSpacingM, xDelivery],
  ]
  const runout: Track = [
    ...coolers.flatMap((unit, i): Track => {
      const half = unit.dimensions[0] / 2
      const start = i * banksPerCooler * BANK_PITCH_M
      const end = start + banksPerCooler * BANK_PITCH_M - (BANK_PITCH_M - BANK_LENGTH_M)
      return [
        [start, unit.position[0] - half],
        [end, unit.position[0] + half],
      ]
    }),
    [RUNOUT_LENGTH_M, coiler.position[0]],
  ]

  const descaler = find('hsm_descaler')
  const barDescaler = find('hsm_scale_breaker')
  return {
    z: furnace.position[2],
    xFurnace: furnace.position[0],
    furnaceLength: furnace.dimensions[0],
    furnaceDepth: furnace.dimensions[2],
    xRougher,
    rougherReach: (xCoilbox - xRougher) * 0.72,
    xCoilbox,
    /** Where a bar stops on the table before it enters the coilbox. */
    xCoilboxEntry: xCoilbox - (coilbox ? coilbox.dimensions[0] / 2 : 0),
    /** Spray headers of the primary descaler and the finishing scale breaker, if drawn. */
    descalers: [descaler, barDescaler].map((e) => (e ? e.position[0] : null)),
    stands,
    finishing,
    runout,
    banks: Array.from({ length: BANKS }, (_, i): [number, number] => [
      toX(runout, i * BANK_PITCH_M),
      toX(runout, i * BANK_PITCH_M + BANK_LENGTH_M),
    ]),
    /** Coloured pieces of strip on the runout table; they touch, unlike the banks. */
    runoutPieces: Array.from({ length: BANKS }, (_, i): [number, number] => [
      toX(runout, i * BANK_PITCH_M),
      toX(runout, (i + 1) * BANK_PITCH_M),
    ]),
    xCoiler: coiler.position[0],
  }
}

export type MillLayout = NonNullable<ReturnType<typeof millLayout>>
