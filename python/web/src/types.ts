export const sides = ['left', 'right'] as const
export type Side = typeof sides[number]
export const sideNames = { left: '左臂', right: '右臂' }

export interface Diagnostic {
  code: string
  message: string
  mask: number
}

export interface Arm {
  angles: (number | null)[]
  valid_mask: number
  zero_mask?: number
  reference_changed?: boolean
  reference_epoch?: number
  sequence?: number
  received_frames?: number
  device_time_us?: number
  snapshot_time_us?: number
  age_ms: number | null
  gap_events: number
  diagnostics: Diagnostic[]
}

export interface Telemetry {
  mode: 'demo' | 'usb' | 'wifi'
  state: 'connected' | 'disconnected' | 'reconnecting'
  port: string | null
  error: string | null
  generation: number
  serial_number?: string | null
  wifi_feedback_hz?: number | null
  wifi_udp_stalls_1h?: number | null
  angle_pair_active?: boolean
  firmware_version?: string | null
  encoder_versions?: Partial<Record<Side, (string | null)[]>>
  upgrading?: boolean
  app_ota_supported?: boolean
  arms: Record<Side, Arm>
  time_ms: number
  rate_hz: number
}

export interface Sample {
  time: number
  angles: (number | null)[]
  sequence: number
  deviceMicros: number
  discontinuity: boolean
}

export interface WifiStatus {
  state: 'idle' | 'connecting' | 'connected' | 'failed'
  ssid: string
  address: string | null
  rssi: number | null
  radio_enabled: boolean
  recovering: boolean
  dhcp_failed: boolean
  failed_dhcp: boolean
  reason: number
  failed_reason: number
  retries: number
  mac: string | null
  feedback_hz?: number | null
}

export interface ZeroState {
  active_mask: number
  valid_mask: number
  storage_flags: number
  undo?: { token: string; mask: number } | null
}

export type LogSeverity = 'info' | 'warning' | 'error'

export interface ErrorEvent {
  id: number
  timestamp: string
  code: string
  severity?: LogSeverity
  message: string
  side: Side | null
  mask: number
  device?: { id: string; epoch: string; sequence: string; boot: string; uptime_us: number; flags?: number; utc_ms?: number | null; synchronized_at?: string }
}

// USB slots run from the handle to the base. The URDF numbers joints from the base.
export function reverseAxisMask(mask: number): number {
  let reversed = 0
  for (let slot = 0; slot < 7; slot++) reversed |= ((mask >> slot) & 1) << (6 - slot)
  return reversed
}

export function inJointOrder(sample: Telemetry): Telemetry {
  for (const side of sides) {
    const arm = sample.arms[side]
    arm.angles.reverse()
    arm.valid_mask = reverseAxisMask(arm.valid_mask)
    if (arm.zero_mask !== undefined) arm.zero_mask = reverseAxisMask(arm.zero_mask)
    for (const issue of arm.diagnostics) issue.mask = reverseAxisMask(issue.mask)
  }
  return sample
}
