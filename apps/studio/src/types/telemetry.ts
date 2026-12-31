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

export interface TelemetryFrame {
  time_sec: number
  adapter: string
  world_ids: string[]
  faults: string[]
  controls: {
    running: boolean
    speed_scale: number
    target_exit_gauge_mm: number
    agc_enabled: boolean
    furnace_setpoint_c: number
  }
  summary: {
    entry_gauge_mm: number
    exit_gauge_mm: number
    exit_gauge_error_um: number
    line_speed_ms: number
    total_power_mw: number
    furnace_temp_c: number
  }
  tags: Record<string, number>
  equipment: Record<string, EquipmentTelemetry>
  alarms: TelemetryAlarm[]
}
