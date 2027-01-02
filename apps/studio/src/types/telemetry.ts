export interface EquipmentTelemetry {
  status: 'nominal' | 'warning' | 'alarm'
  force_kn?: number
  exit_gauge_mm?: number
  speed_ms?: number
  rpm?: number
  tension_mpa?: number
  temp_c?: number
  power_kw?: number
  /** Electrical equipment. The power of a battery is positive while it discharges. */
  voltage_v?: number
  current_a?: number
  /** Whether a breaker is closed. */
  closed?: boolean
  soc_pct?: number
  /** Coolant distribution units; temp_c is the returning coolant. */
  flow_lpm?: number
  supply_c?: number
  pump_pct?: number
  strainer_kpa?: number
  /** Battery converters */
  modules_on?: number
  loss_kw?: number
  limit_kw?: number
  /** Battery containers, as their management system (BMS) sees them */
  online?: boolean
  cell_min_mv?: number
  cell_max_mv?: number
  cell_max_c?: number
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

/** One SST of the AI data center with its 800 V bus, battery and racks. Powers of the battery are positive while it discharges. */
export interface SstState {
  /** 1, 2 or 3 */
  sst: number
  /** What supplies the 800 V bus. */
  state: 'grid' | 'battery' | 'off'
  /** Seconds until the SST takes over again, while it restarts. */
  restart_sec: number | null
  grid_mw: number
  sst_mw: number
  battery_mw: number
  load_mw: number
  racks_mw: number
  loss_kw: number
  bus_v: number
  /** Lowest and highest bus voltage since the last frame. */
  bus_min_v: number
  bus_max_v: number
  link_v: number
  junction_c: number
  soc_pct: number
  /** Minutes until the battery reaches its reserve, while it discharges. */
  battery_min: number | null
  /** What converter and BMS allow. Not given while a test case is played. */
  battery_limit_mw?: number
  served_pct: number
  modules: number
}

/** The whole AI data center: powers added up, and of the other values the one that needs attention. */
export interface ComputeJob {
  id: number
  name: string
  priority: 'high' | 'normal' | 'low'
  kind: 'training' | 'steady'
  rows: number
  /** `off`: its racks have no power, `paused`: they idle. */
  state: 'waiting' | 'running' | 'slowed' | 'paused' | 'off' | 'finished' | 'cancelled'
  on_rows: number[]
  sst: number | null
  speed_pct: number
  done_hours: number
  hours: number | null
}

export interface ComputeJobs {
  running: ComputeJob[]
  waiting: ComputeJob[]
  ended: ComputeJob[]
  /** Computing done, of all rows at full speed. */
  compute_pct: number
}

export interface DatacenterState extends Omit<SstState, 'sst' | 'state'> {
  state: SstState['state'] | 'mixed'
  grid_kv: number
  grid_hz: number | null
  /** While a test case is played, only the SST it is played on. */
  /** What the racks can follow: training, steady, and the profiles from files. */
  load_profiles?: string[]
  ssts: SstState[]
  /** Null while the job scheduler is off. */
  jobs?: ComputeJobs | null
}

/** One measured result of a test case: whether it is as expected, and what was measured. */
export type SstCheck = [ok: boolean, text: string]

/** The SST test case that is being played in place of the live values. */
export interface SstTestPlay {
  /** Seconds until the live values return, once the case has ended. */
  live_in?: number
  case: string
  title: string
  note: string
  /** `waiting` until the first values are computed, `computing` while the player waits for more. */
  state: 'waiting' | 'playing' | 'computing' | 'finished' | 'failed'
  /** Seconds into the case. */
  t: number
  t_end: number
  computed_to: number
  /** Simulated seconds per second. */
  speed: number
  /** Cases that will be played after this one. */
  following: number
  model: { mw: number; f: number }
  check: SstCheck[] | null
  /** What is being done to the plant now. */
  on: [equipmentId: string, text: string][]
  /** Link voltage of the 72 modules, phase by phase, and which are bypassed. */
  link?: number[]
  bypass?: number[]
  mode?: string
  mode_ok?: boolean
  fault_ka?: number
  /** What the neural fault detector makes of the measured signals; missing in the first 20 ms. */
  detector?: { kind: string; name: string; probability: number | null } | null
}

/** A test of the whole data center that is played in place of the live one. */
export interface SystemTestPlay {
  case: string
  title: string
  state: 'playing' | 'finished'
  t: number
  t_end: number
  /** Times real speed. */
  speed: number
  on: [equipmentId: string, text: string][]
  live_in?: number
}

export interface SstTestProgress {
  /** Changes whenever a result or a state does. */
  revision: number
  total: number
  done: number
  passed: number
  computing: string[]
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
    /** AI data center only. */
    /** training, steady, or the name of a profile from a file */
    load_profile?: string
    rack_load_pct?: number
    battery_mw?: number
    ems_mode?: 'manual' | 'smooth' | 'limit_grid' | 'reserve'
    grid_limit_mw?: number
    reserve_pct?: number
    breakers?: Record<string, boolean>
    scheduler?: 'off' | 'priority' | 'budget'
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
  datacenter?: DatacenterState
  sst_test?: SstTestPlay
  sst_tests?: SstTestProgress
  system_test?: SystemTestPlay
  system_tests?: Omit<SstTestProgress, 'computing'>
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
