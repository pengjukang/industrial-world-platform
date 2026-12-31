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

/** Where every slab, bar and strip is, from the hot strip mill HMI's own models. */
export interface MillProcess {
  state: 'idle' | 'ready' | 'running' | 'complete'
  product: {
    grade: string
    slab_mm: number
    thickness_mm: number
    width_mm: number
    fdt_target_c: number
    ct_target_c: number
  }
  production: { charged: number; planned: number; coils: number; tons: number }
  furnace: {
    capacity: number
    zones: Record<string, { actual_c: number; setpoint_c: number }>
    slabs: { id: number; progress: number; temp_c: number }[]
  }
  descaler: { slab: number; position: number; temp_c: number } | null
  rougher: {
    slab: number
    pass: number
    passes: number
    forward: boolean
    position: number
    thickness_mm: number
    length_m: number
    temp_c: number
    force_mn: number
    speed_ms: number
  } | null
  bar_descaler: { slab: number; position: number; temp_c: number } | null
  coilbox: {
    slab: number
    state: 'coiling' | 'holding' | 'uncoiling'
    diameter_mm: number
    uncoiled: number
    temp_c: number
  } | null
  finishing: {
    slab: number | null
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
    slab: number | null
    head_m: number | null
    tail_m: number | null
    length_m: number
    entry_c: number | null
    ct_c: number | null
    banks: { strip: boolean; flow_pct: number; temp_c: number | null }[]
  }
  coiler: {
    slab: number | null
    progress: number
    diameter_mm: number | null
    mandrel_mm: number
    temp_c: number | null
    tension_mpa: number | null
    speed_ms: number
    weight_t: number | null
  }
}

export interface TelemetryFrame {
  time_sec: number
  adapter: string
  world_ids: string[]
  faults: string[]
  controls: {
    running: boolean
    agc_enabled: boolean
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
    line_speed_ms: number
    total_power_mw: number
    furnace_temp_c: number
  }
  tags: Record<string, number>
  equipment: Record<string, EquipmentTelemetry>
  alarms: TelemetryAlarm[]
  /** Which copy of the mill HMI is running the process. */
  source?: 'hmi' | 'background' | null
  /** Changes when a coil joins the quality history. */
  latest_coil?: string | null
  process?: MillProcess
}

/** Sent instead of a frame while the mill simulation is not delivering data. */
export interface TelemetryWaiting {
  adapter: string
  world_ids: string[]
  waiting: string
}
