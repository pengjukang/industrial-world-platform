import type { EquipmentTelemetry } from '../types/telemetry'

export const formatVolts = (v: number) => (Math.abs(v) >= 2000 ? `${(v / 1000).toFixed(1)} kV` : `${v.toFixed(0)} V`)

const formatPower = (kw: number) => (Math.abs(kw) >= 1000 ? `${(kw / 1000).toFixed(2)} MW` : `${Math.round(kw) || 0} kW`)

/** What one machine measures now, the most telling value first. */
export function liveValues(live: EquipmentTelemetry | undefined): string[] {
  if (!live) return []
  // Only the electrical equipment reports a voltage, a charge or a coolant flow.
  const electrical = live.voltage_v !== undefined || live.soc_pct !== undefined || live.flow_lpm !== undefined
  return [
    live.closed !== undefined && (live.closed ? 'Closed' : 'Open'),
    live.online === false && 'Disconnected by its BMS',
    live.soc_pct !== undefined && `${live.soc_pct.toFixed(0)} % charged`,
    live.cell_min_mv !== undefined && live.cell_max_mv !== undefined &&
      `Cells ${(live.cell_min_mv / 1000).toFixed(2)} to ${(live.cell_max_mv / 1000).toFixed(2)} V`,
    live.cell_max_c !== undefined && `Hottest cell ${live.cell_max_c.toFixed(0)} °C`,
    live.modules_on !== undefined && `${live.modules_on} of 4 power modules`,
    live.temp_c !== undefined && `${live.temp_c.toFixed(0)} °C`,
    live.force_kn !== undefined && `${(live.force_kn / 1000).toFixed(1)} MN`,
    live.exit_gauge_mm !== undefined && `${live.exit_gauge_mm.toFixed(2)} mm`,
    live.speed_ms !== undefined && `${live.speed_ms.toFixed(1)} m/s`,
    live.tension_mpa !== undefined && `${live.tension_mpa.toFixed(0)} MPa`,
    live.power_kw !== undefined && (electrical ? formatPower(live.power_kw) : `${(live.power_kw / 1000).toFixed(2)} MW`),
    live.voltage_v !== undefined && formatVolts(live.voltage_v),
    live.current_a !== undefined && `${live.current_a.toFixed(0)} A`,
    live.loss_kw !== undefined && `Losses ${live.loss_kw.toFixed(0)} kW`,
    live.flow_lpm !== undefined && `${live.flow_lpm.toFixed(0)} L/min`,
    live.pump_pct !== undefined && `Pump ${live.pump_pct.toFixed(0)} %`,
    live.strainer_kpa !== undefined && `Strainer ${live.strainer_kpa.toFixed(0)} kPa`,
  ].filter((v): v is string => Boolean(v))
}

/** The one value next to a machine's name in the 3D view. */
export function labelValue(live: EquipmentTelemetry | undefined): string | undefined {
  if (!live) return undefined
  if (live.force_kn) return `${(live.force_kn / 1000).toFixed(1)} MN`
  if (live.closed === false) return 'Open'
  if (live.soc_pct !== undefined) return `${live.soc_pct.toFixed(0)} %`
  if (live.temp_c) return `${live.temp_c.toFixed(0)}°C`
  if (live.voltage_v !== undefined) return live.power_kw === undefined ? formatVolts(live.voltage_v) : formatPower(live.power_kw)
  return undefined
}
