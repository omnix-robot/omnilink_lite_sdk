import { shallowRef, watch, type Ref } from 'vue'
import { sides, type Sample, type Side, type Telemetry } from './types'

interface ChartFrame {
  sequence: number
  snapshot_time_us: number
  angle_cdeg: (number | null)[]
  valid_mask: number
}
interface Page { generation: number; next_after: number; missing: number; samples: ChartFrame[] }
type History = Record<Side, Sample[]>
export interface ChartSource {
  key: string
  generation: number
  mode: 'demo' | 'preview' | 'history'
}

// Chart time comes from the wrapping device clock. API samples are in joint order.
export function appendChartPage(previous: Sample[], frames: ChartFrame[], sampled = false, interrupted = false): Sample[] {
  if (!frames.length) return previous
  let last = previous.at(-1)
  const added: Sample[] = []
  for (const frame of frames) {
    const step = last ? (frame.sequence - last.sequence) >>> 0 : 1
    if (!step || step >= 0x80000000) continue
    const delta = last ? (frame.snapshot_time_us - last.deviceMicros) >>> 0 : 0
    const time = last ? last.time + delta / 1000 : frame.snapshot_time_us / 1000
    last = {
      time, deviceMicros: frame.snapshot_time_us, sequence: frame.sequence,
      discontinuity: interrupted || (!sampled && step !== 1),
      angles: frame.angle_cdeg.map((angle, i) => angle !== null && (frame.valid_mask & (1 << i)) ? angle / 100 : null),
    }
    interrupted = false
    added.push(last)
  }
  if (!added.length || !last) return previous
  const cutoff = last.time - 60_000
  if (added[0].time < cutoff) return added.filter(point => point.time >= cutoff)
  let start = 0
  while (start < previous.length && previous[start].time < cutoff) start++
  return previous.slice(start).concat(added)
}

export function useChartSamples(source: Ref<ChartSource | null>, side: Ref<Side>, visible: Ref<boolean>) {
  const history = shallowRef<History>({ left: [], right: [] })
  const cursors: Partial<Record<Side, { generation: number; after: number }>> = {}
  const floors: Partial<Record<Side, number>> = {}
  const resumeAtLatest = new Set<Side>()
  const interrupted = new Set<Side>()
  let lastConnectedMode: ChartSource['mode'] | undefined
  function startReference(arm: Side, sequence?: number) {
    history.value = { ...history.value, [arm]: [] }
    floors[arm] = sequence
  }
  function reset() {
    history.value = { left: [], right: [] }
    delete cursors.left
    delete cursors.right
    delete floors.left
    delete floors.right
    resumeAtLatest.clear()
    interrupted.clear()
  }
  function appendRealtime(sample: Telemetry) {
    const current = source.value
    if (!current || current.mode === 'history' || !visible.value) return
    const next = { ...history.value }
    for (const arm of sides) {
      const reading = sample.arms[arm]
      if (reading.sequence === undefined || reading.snapshot_time_us === undefined) {
        interrupted.add(arm)
        continue
      }
      next[arm] = appendChartPage(next[arm], [{
        sequence: reading.sequence, snapshot_time_us: reading.snapshot_time_us, valid_mask: reading.valid_mask,
        angle_cdeg: reading.angles.map(angle => angle === null ? null : Math.round(angle * 100)),
      }], current.mode === 'preview', interrupted.has(arm))
      if (next[arm] !== history.value[arm]) interrupted.delete(arm)
    }
    if (next.left !== history.value.left || next.right !== history.value.right) history.value = next
  }
  watch(source, (current, previous) => {
    if (current?.key !== previous?.key) reset()
    if (!current) return
    if (current.mode === 'preview' || lastConnectedMode === 'preview') {
      for (const arm of sides) {
        delete cursors[arm]
        resumeAtLatest.add(arm)
      }
    }
    lastConnectedMode = current.mode
  }, { flush: 'sync' })
  watch([source, side, visible], ([current, arm, show], _, onCleanup) => {
    if (current?.mode !== 'history' || !show) return
    const generation = current.generation
    const controller = new AbortController()
    let timer: number
    onCleanup(() => { controller.abort(); window.clearTimeout(timer) })
    async function poll() {
      let delay = 100
      const cursor = cursors[arm]
      const query = new URLSearchParams({ limit: '128' })
      if (resumeAtLatest.has(arm)) query.set('start', 'latest')
      else if (cursor) {
        query.set('generation', String(cursor.generation))
        query.set('after', String(cursor.after))
      }
      try {
        const response = await fetch('/api/samples/' + arm + '?' + query, { signal: controller.signal })
        if (controller.signal.aborted) return
        if (response.status === 409) {
          delete cursors[arm]
          delete floors[arm]
          history.value = { ...history.value, [arm]: [] }
        } else if (response.ok) {
          const page: Page = await response.json()
          if (controller.signal.aborted) return
          if (page.generation !== generation) {
            delay = 500
          } else {
            resumeAtLatest.delete(arm)
            cursors[arm] = { generation: page.generation, after: page.next_after }
            const floor = floors[arm]
            const frames = floor === undefined ? page.samples : page.samples.filter(f => ((f.sequence - floor) >>> 0) < 0x80000000)
            if (frames.length) {
              delete floors[arm]
              history.value = { ...history.value, [arm]: appendChartPage(history.value[arm], frames) }
            }
            if (page.samples.length === 128) delay = 0
          }
        } else {
          delay = 500
        }
      } catch {
        delay = 500
      }
      if (!controller.signal.aborted) timer = window.setTimeout(poll, delay)
    }
    void poll()
  }, { immediate: true, flush: 'sync' })
  return { history, appendRealtime, startReference }
}
