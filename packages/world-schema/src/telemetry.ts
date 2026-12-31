import type { TelemetryBinding } from './schema.js'

export interface ThresholdAlert {
  equipmentId: string
  severity: 'warning' | 'alarm'
  message: string
}

/** Check live tag values against the thresholds stored in the world document. */
export function checkThresholds(
  bindings: TelemetryBinding[],
  tags: Record<string, number>
): ThresholdAlert[] {
  const alerts: ThresholdAlert[] = []
  for (const { tag, equipmentId, unit, warnThreshold, alarmThreshold } of bindings) {
    const value = tags[tag]
    if (value === undefined) continue
    const isAlarm = alarmThreshold !== undefined && value > alarmThreshold
    const limit = isAlarm ? alarmThreshold : warnThreshold
    if (limit === undefined || value <= limit) continue
    alerts.push({
      equipmentId,
      severity: isAlarm ? 'alarm' : 'warning',
      message: `${tag} is ${value} ${unit} (limit ${limit} ${unit})`,
    })
  }
  return alerts
}
