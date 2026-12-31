export interface EquipmentTelemetry {
  status: 'nominal' | 'warning' | 'alarm'
  force_kn?: number
  exit_gauge_mm?: number
  speed_ms?: number
  rpm?: number
  tension_mpa?: number
  temp_c?: number
  power_kw?: number
}

export interface TelemetryAlarm {
  equipmentId: string
  severity: 'warning' | 'alarm'
  message: string
}

/**
 * Where every slab, bar and strip is, from the hot strip mill HMI's own models. When the real
 * plant is shown, whatever it does not measure is null, and positions are estimates.
 */
export interface MillProcess {
  state: 'idle' | 'ready' | 'running' | 'complete'
  product: {
    grade: string | null
    slab_mm: number | null
    thickness_mm: number | null
    width_mm: number | null
    fdt_target_c: number | null
    ct_target_c: number | null
  }
  production: { charged: number; planned: number; coils: number; tons: number } | null
  furnace: {
    capacity: number | null
    zones: Record<string, { actual_c: number | null; setpoint_c: number | null }>
    slabs: { id: number; progress: number; temp_c: number }[]
  }
  descaler: DescalingBar | null
  rougher: {
    slab: SlabId
    pass: number | null
    passes: number | null
    forward: boolean
    position: number
    thickness_mm: number | null
    length_m: number | null
    temp_c: number | null
    force_mn: number | null
    speed_ms: number | null
  } | null
  bar_descaler: DescalingBar | null
  coilbox: {
    slab: SlabId
    state: 'coiling' | 'holding' | 'uncoiling'
    diameter_mm: number | null
    uncoiled: number
    temp_c: number | null
  } | null
  finishing: {
    slab: SlabId
    phase: string
    head_m: number | null
    tail_m: number | null
    entry_length_m: number | null
    strip_length_m: number | null
    stand_spacing_m: number
    entry_c: number | null
    fdt_c: number | null
    stands: { active: boolean; exit_mm: number | null; exit_c: number | null }[]
    spray_pct: number[]
  }
  runout: {
    slab: SlabId
    head_m: number | null
    tail_m: number | null
    length_m: number
    entry_c: number | null
    ct_c: number | null
    banks: { strip: boolean; flow_pct: number | null; temp_c: number | null }[]
  }
  coiler: {
    slab: SlabId
    progress: number | null
    diameter_mm: number | null
    mandrel_mm: number
    temp_c: number | null
    tension_mpa: number | null
    speed_ms: number | null
    weight_t: number | null
  }
}

/** A slab number, a plant's own coil number, or null when it is not known. */
type SlabId = number | string | null

/** With position null only the spray is known, not where the bar is. */
interface DescalingBar {
  slab: SlabId
  position: number | null
  temp_c: number | null
}

export type LiveSource = 'simulation' | 'plant'

export interface TelemetryFrame {
  time_sec: number
  adapter: string
  world_ids: string[]
  faults: string[]
  controls: {
    running: boolean
    /** Not known for the real plant. */
    agc_enabled?: boolean
    speed_scale?: number
    target_exit_gauge_mm?: number
    furnace_setpoint_c?: number
    /** Simulated seconds per real second (hot strip mill only). */
    sim_speed?: number
  }
  /** A value is null while nothing is being measured, for example with no strip in the mill. */
  summary: {
    entry_gauge_mm: number | null
    exit_gauge_mm: number | null
    exit_gauge_error_um: number | null
    line_speed_ms: number | null
    total_power_mw: number | null
    furnace_temp_c: number | null
  }
  tags: Record<string, number>
  equipment: Record<string, EquipmentTelemetry>
  alarms: TelemetryAlarm[]
  /** Which copy of the mill HMI is running the process. */
  source?: 'hmi' | 'background' | null
  /** Changes when a coil joins the quality history. */
  latest_coil?: string | null
  process?: MillProcess
  /** Only for the hot strip mill, which can show either. */
  live_source?: LiveSource
  /** The plant's signals come from the simulated PLC for trying out, not from a real mill. */
  simulated_plc?: boolean
  /** How many of the plant's signals are usable, and why the others are not. */
  signals?: { good: number; total: number; missing: Record<string, string> }
}

/** Sent instead of a frame while the mill simulation is not delivering data. */
export interface TelemetryWaiting {
  adapter: string
  world_ids: string[]
  waiting: string
  live_source?: LiveSource
}
