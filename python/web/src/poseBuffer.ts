import { sides, type Telemetry } from './types'

type PoseFrame = { arrival: number; arms: Telemetry['arms'] }

const frameAt60Hz = 1000 / 60
const gapMs = 2 * frameAt60Hz

export class PoseBuffer {
  private previous?: PoseFrame
  private latest?: PoseFrame
  private lastRender?: number

  clear() {
    this.previous = this.latest = undefined
    this.lastRender = undefined
  }

  push(arms: Telemetry['arms'], arrival: number) {
    const last = this.latest
    if (last && sides.every(side => arms[side].sequence === last.arms[side].sequence &&
        arms[side].valid_mask === last.arms[side].valid_mask && !arms[side].reference_changed)) return

    const continuous = last && arrival > last.arrival && arrival - last.arrival < gapMs &&
      sides.every(side => {
        const before = last.arms[side], after = arms[side]
        if (after.reference_changed || after.valid_mask !== before.valid_mask) return false
        return before.snapshot_time_us === undefined || after.snapshot_time_us === undefined ||
          ((after.snapshot_time_us - before.snapshot_time_us) >>> 0) < gapMs * 1000
      })
    this.previous = continuous ? last : undefined
    this.latest = { arms, arrival }
  }

  sample(now: number) {
    const frameMs = this.lastRender === undefined ? frameAt60Hz : Math.max(0, now - this.lastRender)
    this.lastRender = now
    const latest = this.latest
    if (!latest) return
    const previous = this.previous
    // Use the browser clock for both arrival and drawing. Keep at most half a display frame of smoothing.
    const target = now - Math.min(frameMs, frameAt60Hz) / 2
    if (!previous || target >= latest.arrival) {
      this.previous = undefined
      return { from: latest.arms, to: latest.arms, progress: 0 }
    }
    const progress = Math.max(0, (target - previous.arrival) / (latest.arrival - previous.arrival))
    return { from: previous.arms, to: latest.arms, progress }
  }
}
