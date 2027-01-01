import type { EquipmentTelemetry } from '../types/telemetry'

export const formatVolts = (v: number) => (Math.abs(v) >= 2000 ? `${(v / 1000).toFixed(1)} kV` : `${v.toFixed(0)} V`)

const formatPower = (kw: number) => (Math.abs(kw) >= 1000 ? `${(kw / 1000).toFixed(2)} MW` : `${kw.toFixed(0)} kW`)

/** What one machine measures now, the most telling value first. */
export function liveValues(live: EquipmentTelemetry | undefined): string[] {
  if (!live) return []
  // Only the electrical equipment reports a voltage, a charge or a coolant flow.
  const electrical = live.voltage_v !== undefined || live.soc_pct !== undefined || live.flow_lpm !== undefined
  return [
    live.closed !== undefined && (live.closed ? 'Closed' : 'Open'),
    live.soc_pct !== undefined && `${live.soc_pct.toFixed(0)} % charged`,
    live.temp_c !== undefined && `${live.temp_c.toFixed(0)} °C`,
    live.force_kn !== undefined && `${(live.force_kn / 1000).toFixed(1)} MN`,
    live.exit_gauge_mm !== undefined && `${live.exit_gauge_mm.toFixed(2)} mm`,
    live.speed_ms !== undefined && `${live.speed_ms.toFixed(1)} m/s`,
    live.tension_mpa !== undefined && `${live.tension_mpa.toFixed(0)} MPa`,
    live.power_kw !== undefined && (electrical ? formatPower(live.power_kw) : `${(live.power_kw / 1000).toFixed(2)} MW`),
    live.voltage_v !== undefined && formatVolts(live.voltage_v),
    live.current_a !== undefined && `${live.current_a.toFixed(0)} A`,
    live.flow_lpm !== undefined && `${live.flow_lpm.toFixed(0)} L/min`,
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
