<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import {
  Activity, ArrowUpRight, Bug, ChevronDown, CircleDot, Crosshair, Download, Pause, Play,
  Search, Terminal, Unplug, Upload, Usb, X,
} from '@lucide/vue'
import AngleChart from './AngleChart.vue'
import { useChartSamples, type ChartSource } from './useChartSamples'
import RobotView from './RobotView.vue'
import StartupIntro from './StartupIntro.vue'
import DeviceConnection from './DeviceConnection.vue'
import UsbWifiSetup from './UsbWifiSetup.vue'
import DeviceUpgrade from './DeviceUpgrade.vue'
import PalettePicker from './PalettePicker.vue'
import { paletteStyle, type Appearance } from './palette'
import PanelResizeHandles from './PanelResizeHandles.vue'
import { usePanelMotion, type WorkbenchPanel } from './usePanelMotion'
import { inJointOrder, reverseAxisMask, sides, sideNames, type Arm, type ErrorEvent, type LogSeverity, type Sample, type Side, type Telemetry, type WifiStatus, type ZeroState } from './types'

const telemetry = shallowRef<Telemetry>()
const feedbackRates = reactive<Record<Side, number | null>>({ left: null, right: null })
const feedbackSamples: Partial<Record<Side, { time: number; sequence: number; deviceTime: number; gaps: number; count?: number }>> = {}
const feedbackWindowMs = 10_000
const feedbackRefreshMs = 1_000
type FrameCounters = { sequence: number; received: number }
type FeedbackSample = { time: number; age: number | null; measureLoss: boolean; counters?: FrameCounters }
const feedbackHistory: Record<Side, FeedbackSample[]> = { left: [], right: [] }
const feedbackStats = reactive<Partial<Record<Side, {
  time: number; average: number | null; maximum: number | null; loss: number | null
}>>>({})
const frozen = shallowRef<Record<Side, Sample[]> | null>(null)
const frozenArms = shallowRef<Telemetry['arms']>()
const channel = ref(false)
const selected = ref<number | null>(null)
const seconds = ref(10)
const activeArm = ref<Side>('left')
const phoneLayout = matchMedia('(max-width: 760px), (pointer: coarse) and (max-width: 920px)')
const singlePanel = ref(phoneLayout.matches)
const openPanels = reactive({ charts: true, diagnostics: false, upgrade: false, logs: !singlePanel.value })
let desktopPanels: WorkbenchPanel[] | undefined
const panelInspectorOpen = computed(() => Object.entries(openPanels).some(([panel, open]) => panel !== 'logs' && open))
const workbench = ref<HTMLElement>()
const frontPanel = ref<WorkbenchPanel>('charts')
const { styles: panelStyles, dragging: draggedPanel, start: startPanelDrag, move: movePanelDrag, end: endPanelDrag, stepResize } =
  usePanelMotion(workbench, openPanels, singlePanel)
const introSeenKey = 'omnilink-device-startup-intro'
const development = import.meta.env.DEV
const startupDebugKey = 'omnilink-device-startup-debug'
const startupUrl = new URL(location.href)
const resetStartup = development && startupUrl.searchParams.get('reset-startup') === '1'
if (resetStartup) {
  localStorage.removeItem(introSeenKey)
  startupUrl.searchParams.delete('reset-startup')
  window.history.replaceState(window.history.state, '', startupUrl)
}
const startupDebug = ref(development && localStorage.getItem(startupDebugKey) === 'on')
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)')
const showIntro = ref(!reducedMotion.matches && (startupDebug.value || !localStorage.getItem(introSeenKey)))
const entered = ref(false)
const modelUrl = ref('/urdf/omnilink_lite.urdf')
const startupConnection = ref<Pick<Telemetry, 'port' | 'generation'>>()
const appearanceKey = 'omnilink-theme'
const savedAppearance = localStorage.getItem(appearanceKey)
const appearance = ref<Appearance>(savedAppearance === 'dark' || savedAppearance === 'light' ? savedAppearance : 'system')
const systemScheme = matchMedia('(prefers-color-scheme: dark)')
const systemDark = ref(systemScheme.matches)
const dark = computed(() => appearance.value === 'system' ? systemDark.value : appearance.value === 'dark')
const updateSystemScheme = (event: MediaQueryListEvent) => { systemDark.value = event.matches }
watch(appearance, value => localStorage.setItem(appearanceKey, value))
const paletteKey = 'omnilink-workbench-color'
const defaultColor = '#1c99f2'
const storedColor = localStorage.getItem(paletteKey) ?? ''
const paletteColor = ref(/^#[0-9a-f]{6}$/i.test(storedColor) ? storedColor.toLowerCase() : defaultColor)
const themeStyle = computed(() => paletteStyle(paletteColor.value, dark.value))
watch(paletteColor, color => localStorage.setItem(paletteKey, color))
const port = ref('')
const ports = ref<string[]>([])
const headerPortControls = ref<HTMLElement>()
const headerPortTrigger = ref<HTMLButtonElement>()
const portControls = ref<HTMLElement>()
const dockPortAnchor = ref<HTMLElement>()
const portTrigger = ref<HTMLButtonElement>()
const deviceOptionsAnchor = ref<'header' | 'dock'>()
const deviceOptionsOpen = ref(false)
const openingDeviceOptions = ref(false)
const manualPort = ref(false)
const logEvents = shallowRef<ErrorEvent[]>()
const logError = ref('')
const logFilter = ref('')
const logLevel = ref<'all' | LogSeverity>('all')
const clearingLogs = ref(false)
const calibrating = ref(false)
const busy = ref(false)
const deviceFeedback = reactive({ message: '', error: '' })
const zeroFeedback = reactive({ message: '', error: '' })
const zeroStates = reactive<Partial<Record<Side, ZeroState>>>({})
const zeroState = computed(() => zeroStates[activeArm.value])
const zeroNeedsQuery = reactive({ left: false, right: false })
const zeroSelection = ref<number[]>([])
const zeroSelectionMask = computed(() => zeroSelection.value.reduce((mask, axis) => mask | (1 << (axis - 1)), 0))
const canWriteZero = computed(() => connected.value && !busy.value &&
  !telemetry.value?.upgrading && !zeroNeedsQuery[activeArm.value])
const axes = [1, 2, 3, 4, 5, 6, 7]
let socket: WebSocket | undefined
let retry: number | undefined
let watchdog: number | undefined
let logPoll: number | undefined
let loadingLogs = false
let logRevision = 0
const logTime = new Intl.DateTimeFormat(undefined, { dateStyle: 'short', timeStyle: 'medium' })
const logColumns = ['时间', '级别', '事件码', '来源', '详情']
const severityLabels: Record<LogSeverity, string> = { info: '信息', warning: '警告', error: '错误' }
let closed = false
let lastReceived = 0

const connected = computed(() => channel.value && telemetry.value?.state === 'connected')
const currentPort = computed(() => channel.value ? telemetry.value?.port ?? '' : '')
const deviceSession = computed(() => !!currentPort.value)
const wifiMode = computed(() => telemetry.value?.mode === 'wifi')
const usbWifiSetup = computed(() => connected.value && telemetry.value?.mode === 'usb')
const serialNumber = computed(() => connected.value ? telemetry.value?.serial_number : null)
const serialCopied = ref(false)
let serialCopyTimer: number | undefined
const encoderVersion = computed(() => {
  if (!connected.value) return '—'
  const counts = new Map<string, number>()
  for (const side of sides) {
    for (const version of telemetry.value?.encoder_versions?.[side] ?? []) {
      if (version) counts.set(version, (counts.get(version) ?? 0) + 1)
    }
  }
  const [mostCommon] = [...counts].sort(([a, countA], [b, countB]) =>
    countB - countA || b.localeCompare(a, undefined, { numeric: true }))
  return mostCommon?.[0] ?? '—'
})

async function copySerialNumber(event: MouseEvent) {
  const number = serialNumber.value
  const label = event.currentTarget
  if (!number || !(label instanceof HTMLElement)) return
  try {
    await navigator.clipboard.writeText(number)
  } catch {
    const selection = window.getSelection()
    if (!selection || !label.isConnected || serialNumber.value !== number) return
    const previous = Array.from({ length: selection.rangeCount }, (_, index) => selection.getRangeAt(index))
    const range = document.createRange()
    range.selectNodeContents(label)
    selection.removeAllRanges()
    selection.addRange(range)
    try {
      if (!document.execCommand('copy')) return
    } finally {
      selection.removeAllRanges()
      for (const item of previous) selection.addRange(item)
    }
  }
  serialCopied.value = true
  clearTimeout(serialCopyTimer)
  serialCopyTimer = window.setTimeout(() => { serialCopied.value = false }, 1500)
}
watch(serialNumber, () => { serialCopied.value = false })
const wifiRateRequest = shallowRef<{ generation: number; target: number; confirmed: boolean }>()
let wifiRateConfirmationTimer: number | undefined
const wifiFeedback = reactive({ message: '', error: '' })
const portChoices = computed(() => [...new Set([wifiMode.value ? '' : currentPort.value, ...ports.value].filter(Boolean))])
const advancedPortOptions = computed(() => manualPort.value || !portChoices.value.length)
const portMenuInHeader = computed(() => deviceOptionsAnchor.value === 'header')
const portMenuTarget = computed(() => portMenuInHeader.value ? headerPortControls.value : dockPortAnchor.value)
const demo = computed(() => telemetry.value?.mode === 'demo')
const statusLabel = computed(() => {
  if (!channel.value) return '服务未连接'
  if (telemetry.value?.state === 'reconnecting') return wifiMode.value ? 'Wi-Fi 重连中' : '串口重连中'
  if (connected.value) return demo.value ? '演示模式' : wifiMode.value ? 'Wi-Fi 已连接' : 'USB 已连接'
  return '等待设备连接'
})
const valid = computed(() => sides.reduce((count, side) => count + axes.filter(axis => angle(side, axis) != null).length, 0))
const live = computed(() => valid.value > 0)
const canContinueStartup = computed(() =>
  startupDebug.value && live.value && !!currentPort.value)
const canEnter = computed(() => {
  if (showIntro.value || !live.value || !telemetry.value?.port) return false
  if (!startupDebug.value && !resetStartup) return true
  return startupConnection.value?.port === telemetry.value.port &&
    startupConnection.value?.generation === telemetry.value.generation
})
watch(canEnter, ready => {
  if (!ready || entered.value) return
  if (!telemetry.value?.arms.left.valid_mask && telemetry.value?.arms.right.valid_mask) activeArm.value = 'right'
  entered.value = true
  deviceFeedback.message = ''
})
watch(() => entered.value ? openPanels.logs : null, open => {
  if (open === null) clearInterval(logPoll)
  else pollLogs(open ? 1000 : 5000)
})
const logCount = computed(() => logEvents.value?.length)
const logBadgeLevel = computed(() => {
  const events = logEvents.value ?? []
  if (logError.value) return undefined
  if (events.some(event => (event.severity ?? 'error') === 'error')) return 'error'
  if (events.some(event => event.severity === 'warning')) return 'warning'
})
const filteredLogs = computed(() => {
  const filter = logFilter.value.trim().toLowerCase()
  const events = logEvents.value ?? []
  return events.filter(event => {
    const severity = event.severity ?? 'error'
    return (logLevel.value === 'all' || severity === logLevel.value) && (!filter ||
      [event.code, event.message, eventSummary(event), eventSource(event), severityLabels[severity]]
        .some(value => value.toLowerCase().includes(filter)))
  })
})
const chartSource = computed<ChartSource | null>(previous => {
  const sample = telemetry.value
  if (sample?.state !== 'connected' || sample.upgrading) return null
  const key = [sample.mode, sample.port, sample.generation].join('/')
  let mode: ChartSource['mode'] = 'history'
  if (sample.mode === 'demo') mode = 'demo'
  if (sample.mode === 'wifi' && (sample.wifi_feedback_hz !== 0 || wifiRateRequest.value?.generation === sample.generation)) {
    mode = 'preview'
  }
  return previous?.key === key && previous.mode === mode ? previous : { key, generation: sample.generation, mode }
})
const { history, appendRealtime, startReference } =
  useChartSamples(chartSource, activeArm, computed(() => entered.value && channel.value && openPanels.charts))
const pageSamples = computed(() => (frozen.value ?? history.value)[activeArm.value])
const chartArms = computed(() => frozenArms.value ?? telemetry.value?.arms)

function toggleCurvePause() {
  if (frozen.value) {
    frozen.value = null
    frozenArms.value = undefined
  } else {
    frozen.value = history.value
    frozenArms.value = telemetry.value?.arms
  }
}

function chartAngle(side: Side, axis: number) {
  return chartArms.value?.[side].angles[axis - 1] ?? null
}
const modelSelection = computed(() => selected.value === null ? [] : [selected.value])

function angle(side: Side, axis: number) {
  return connected.value ? telemetry.value?.arms[side].angles[axis - 1] ?? null : null
}

function formatAngle(value: number | null) {
  if (value === null) return '—'
  return (value < 0 ? '−' : '+') + Math.abs(value).toFixed(2)
}

function axisIssue(side: Side, axis: number) {
  return chartArms.value?.[side].diagnostics.find(item => item.mask & (1 << (axis - 1)))
}

function toggleStartupDebug() {
  startupDebug.value = !startupDebug.value
  if (!startupDebug.value) {
    localStorage.removeItem(startupDebugKey)
    return
  }
  localStorage.setItem(startupDebugKey, 'on')
  if (!entered.value) return
  closeDeviceOptions()
  deviceFeedback.message = ''
  startupConnection.value = undefined
  showIntro.value = !reducedMotion.matches
  entered.value = false
}

function continueStartup() {
  if (!canContinueStartup.value || !telemetry.value) return
  const { port, generation } = telemetry.value
  startupConnection.value = { port, generation }
}

function isFresh(arm: Arm | undefined) {
  return connected.value && arm?.age_ms != null
}

function updateFeedbackRates(next: Telemetry, previous?: Telemetry) {
  for (const side of sides) {
    const arm = next.arms[side]
    if (next.state !== 'connected' || arm.sequence == null || arm.device_time_us == null) {
      delete feedbackSamples[side]
      feedbackRates[side] = null
      continue
    }
    const sample = {
      time: next.time_ms, sequence: arm.sequence, deviceTime: arm.device_time_us,
      gaps: arm.gap_events, count: arm.received_frames,
    }
    const base = feedbackSamples[side]
    const elapsed = base ? sample.time - base.time : 0
    if (!base || previous?.generation !== next.generation || previous?.port !== next.port || elapsed < 0 || elapsed > 4000 ||
        (sample.count == null && sample.gaps !== base.gaps)) {
      feedbackSamples[side] = sample
      feedbackRates[side] = null
      continue
    }
    if (elapsed < 1000) continue
    const counted = sample.count != null && base.count != null
    const frames = counted ? sample.count! - base.count! : (sample.sequence - base.sequence) >>> 0
    const elapsedMs = counted ? elapsed : ((sample.deviceTime - base.deviceTime) >>> 0) / 1000
    feedbackRates[side] = frames >= 0 && frames < 0x80000000 && elapsedMs > 0 && elapsedMs <= 4000
      ? Math.round(frames * 1000 / elapsedMs) : null
    feedbackSamples[side] = sample
  }
}

function updateFeedbackStats(next: Telemetry, previous?: Telemetry) {
  const time = next.time_ms
  const sameSession = previous?.state === 'connected' && previous.generation === next.generation &&
    previous.port === next.port && previous.mode === next.mode && time >= previous.time_ms
  const measureLoss = next.mode === 'usb' || (next.mode === 'wifi' && next.wifi_feedback_hz === 0)
  const rateChanged = previous?.wifi_feedback_hz !== next.wifi_feedback_hz

  for (const side of sides) {
    const arm = next.arms[side]
    const samples = feedbackHistory[side]
    if (!sameSession || next.state !== 'connected') {
      samples.length = 0
      delete feedbackStats[side]
    }
    if (next.state !== 'connected') continue

    const counters = measureLoss && arm.sequence != null && arm.received_frames != null
      ? { sequence: arm.sequence, received: arm.received_frames } : undefined
    samples.push({ time, age: arm.age_ms, measureLoss, counters })
    const current = feedbackStats[side]
    if (current && !rateChanged && time - current.time < feedbackRefreshMs) continue

    while (samples.length && samples[0].time < time - feedbackWindowMs) samples.shift()
    let total = 0
    let count = 0
    let maximum = 0
    let first: FrameCounters | undefined
    let last: FrameCounters | undefined
    for (const sample of samples) {
      if (sample.age != null) {
        total += sample.age
        count++
        maximum = Math.max(maximum, sample.age)
      }
      if (!sample.measureLoss) {
        first = last = undefined
      } else if (sample.counters) {
        first ??= sample.counters
        last = sample.counters
      }
    }
    let loss = null
    if (first && last) {
      const sent = (last.sequence - first.sequence) >>> 0
      const received = last.received - first.received
      if (sent > 0 && sent < 0x80000000 && received >= 0) {
        loss = Math.max(0, sent - received) / sent * 100
      }
    }
    feedbackStats[side] = { time, average: count ? total / count : null, maximum: count ? maximum : null, loss }
  }
}

function openSocket() {
  if (closed) return
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
  const connection = new WebSocket(protocol + '//' + location.host + '/ws/workbench')
  socket = connection
  connection.onmessage = event => {
    const next = inJointOrder(JSON.parse(event.data))
    const previous = telemetry.value
    if (previous?.generation === next.generation) {
      for (const side of sides) {
        const arm = next.arms[side]
        const previousEpoch = previous.arms[side].reference_epoch
        if (arm.reference_epoch !== undefined && previousEpoch !== undefined && arm.reference_epoch !== previousEpoch) {
          arm.reference_changed = true
        }
      }
    }
    updateFeedbackRates(next, channel.value ? previous : undefined)
    updateFeedbackStats(next, channel.value ? previous : undefined)
    lastReceived = performance.now()
    channel.value = true
    const referenceChanged = previous && (next.generation !== previous.generation || next.time_ms < previous.time_ms ||
      sides.some(side => next.arms[side].reference_changed))
    if (referenceChanged) {
      frozen.value = null
      frozenArms.value = undefined
      for (const arm of sides) {
        if (next.arms[arm].reference_changed) startReference(arm, next.arms[arm].sequence)
      }
    }
    if (previous && (next.generation !== previous.generation || next.port !== previous.port || next.time_ms < previous.time_ms)) {
      for (const side of sides) {
        delete zeroStates[side]
        zeroNeedsQuery[side] = false
      }
      clearCalibrationFeedback()
    }
    telemetry.value = next
    confirmWifiRate(next)
    appendRealtime(next)
  }
  connection.onclose = () => {
    channel.value = false
    if (closed) return
    retry = window.setTimeout(openSocket, 1300)
  }
  connection.onerror = () => connection.close()
}

class ApiError extends Error {
  constructor(message: string, readonly status: number) { super(message) }
}

function confirmWifiRate(sample: Telemetry) {
  const pending = wifiRateRequest.value
  if (pending && (sample.mode !== 'wifi' || sample.generation !== pending.generation ||
    (pending.confirmed && sample.wifi_feedback_hz === pending.target))) {
    clearTimeout(wifiRateConfirmationTimer)
    wifiRateRequest.value = undefined
  }
}

async function setWifiRate(hz: number): Promise<WifiStatus> {
  const current = telemetry.value
  if (current?.mode !== 'wifi') throw new Error('请先通过 Wi-Fi 连接设备。')
  const pending = { generation: current.generation, target: hz, confirmed: false }
  clearTimeout(wifiRateConfirmationTimer)
  wifiRateRequest.value = pending
  try {
    const status = await api<WifiStatus>('/device/wifi/rate', { hz })
    if (wifiRateRequest.value === pending) {
      pending.confirmed = true
      if (telemetry.value) confirmWifiRate(telemetry.value)
      if (wifiRateRequest.value === pending) {
        wifiRateConfirmationTimer = window.setTimeout(() => { wifiRateRequest.value = undefined }, 1000)
      }
    }
    return status
  } catch (reason) {
    if (wifiRateRequest.value === pending) wifiRateRequest.value = undefined
    throw reason
  }
}

async function api<T>(path: string, body?: object): Promise<T> {
  const headers: Record<string, string> = {}
  if (body) headers['Content-Type'] = body instanceof Blob ? 'application/octet-stream' : 'application/json'
  const response = await fetch('/api' + path, {
    headers,
    ...(body ? { method: 'POST', body: body instanceof Blob ? body : JSON.stringify(body) } : {}),
    cache: 'no-store',
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new ApiError(typeof body.detail === 'string' ? body.detail : '操作失败（' + response.status + '）', response.status)
  }
  return await response.json() as T
}

async function refreshLogs() {
  if (loadingLogs || clearingLogs.value) return
  loadingLogs = true
  const revision = logRevision
  try {
    const result = await api<{ events: ErrorEvent[] }>('/errors')
    if (revision !== logRevision) return
    logEvents.value = result.events.map(event => ({ ...event, mask: reverseAxisMask(event.mask) }))
    logError.value = ''
  } catch (reason) {
    if (revision === logRevision) logError.value = reason instanceof Error ? reason.message : '读取日志失败。'
  } finally {
    loadingLogs = false
  }
}

async function clearLogs() {
  if (clearingLogs.value || !window.confirm('清空这台电脑上的运行日志？')) return
  clearingLogs.value = true
  logRevision++
  try {
    await api('/errors/clear', {})
    logEvents.value = []
    logError.value = ''
  } catch (reason) {
    logError.value = reason instanceof Error ? reason.message : '清空日志失败。'
  } finally {
    clearingLogs.value = false
  }
}

function togglePanel(panel: WorkbenchPanel) {
  const opening = !openPanels[panel]
  if ((panel === 'charts' || (singlePanel.value && opening)) && openPanels.charts && calibrating.value) {
    if (busy.value) return
    exitCalibration()
  }
  if (singlePanel.value && opening) keepOnlyPanel(panel)
  else openPanels[panel] = opening
  if (opening) frontPanel.value = panel
}

function keepOnlyPanel(panel?: WorkbenchPanel) {
  for (const key of Object.keys(openPanels) as WorkbenchPanel[]) openPanels[key] = key === panel
}

function updatePhoneLayout(event: MediaQueryListEvent) {
  const keys = Object.keys(openPanels) as WorkbenchPanel[]
  singlePanel.value = event.matches
  if (!event.matches) {
    desktopPanels?.forEach(key => { openPanels[key] = true })
    desktopPanels = undefined
    return
  }
  desktopPanels = keys.filter(key => openPanels[key])
  const keep = calibrating.value && busy.value ? 'charts' : openPanels[frontPanel.value]
    ? frontPanel.value : desktopPanels[0]
  if (calibrating.value && keep !== 'charts') exitCalibration()
  keepOnlyPanel(keep)
}

async function closePanel(panel: WorkbenchPanel) {
  if (!openPanels[panel]) return
  togglePanel(panel)
  await nextTick()
  if (!openPanels[panel]) document.getElementById(panel + '-trigger')?.focus({ preventScroll: true })
}

function pollLogs(interval: number) {
  clearInterval(logPoll)
  clearTimeout(serialCopyTimer)
  void refreshLogs()
  logPoll = window.setInterval(refreshLogs, interval)
}

function eventSource(event: ErrorEvent) {
  return event.device || /^(CONTROLLER_|ESP32_)/.test(event.code) ? '设备端' : 'SDK'
}

function eventLocation(event: ErrorEvent) {
  if (!event.side) return ''
  const joints = axes.filter(axis => event.mask & (1 << (axis - 1))).map(axis => 'J' + axis)
  return [sideNames[event.side], ...joints].join(' ')
}

const logSummaries: Record<string, string> = {
  WIFI_UDP_STALL: 'Wi-Fi 数据接收短暂停顿，可能是网络不稳定。',
  WIFI_FEEDBACK_DELAY: '角度反馈延迟，可能是 Wi-Fi 网络不稳定。',
  WIFI_DISCONNECTED: '设备的 Wi-Fi 连接已断开。',
  WIFI_LINK_INTERRUPTED: '工作台与设备的 Wi-Fi 连接中断。',
  WIFI_IP_LOST: '设备丢失了 Wi-Fi 地址。',
  WIFI_CONNECTED: '设备已连接 Wi-Fi。',
  WIFI_LINK_RESTORED: 'Wi-Fi 连接已恢复。',
  UDP_SEND_FAILED: '设备暂时无法发送姿态数据。',
  UDP_BACKLOG_SKIPPED: '设备跳过了积压的姿态数据。',
  USB_FEEDBACK_DELAY: 'USB 角度反馈出现延迟。',
  USB_LINK_INTERRUPTED: 'USB 连接中断，可能是线缆松动。',
  USB_PORT_MISSING: '电脑暂时找不到设备串口。',
  USB_PORT_REAPPEARED: '电脑已重新识别设备串口。',
  USB_LINK_RESTORED: 'USB 连接已恢复。',
  SERIAL_IO_ERROR: '串口通信异常。',
  ENCODER_VERSION_MISMATCH: '部分编码器的固件版本不同。',
  ENCODER_NACK: '编码器没有响应。',
  ENCODER_BUS_ERROR: '编码器通信异常。',
  ENCODER_CRC_ERROR: '编码器数据校验失败。',
  ENCODER_INVALID: '这次编码器读数无效。',
  ENCODER_MAGNET_HIGH: '编码器检测到的磁场过强。',
  ENCODER_MAGNET_LOW: '编码器检测到的磁场过弱。',
  STALE_ANGLE_DATA: '关节角度未及时更新。',
  ZERO_STORAGE_FAILURE: '设备未能保存零位。',
  ZERO_STORAGE_LOAD_ERROR: '设备未能读取已保存的零位。',
  ZERO_CHANGE: '设备的零位设置已更改。',
  BUS_RESET: '设备已重置通信总线。',
  BOOT: '控制器已启动。',
  LOG_DROPPED: '部分设备日志未能保存。',
  FIRMWARE_UPGRADE_FAILED: '固件升级未完成。',
}

function eventSummary(event: ErrorEvent) {
  const code = event.code.replace(/^(CONTROLLER_|ESP32_)/, '')
  const summary = (event.device?.flags ?? 0) & 2 ? '此前的异常已恢复。'
    : logSummaries[code] ?? (event.message.split(' · ')[0].slice(0, 56) || '设备记录了一次事件。')
  return [eventLocation(event), summary].filter(Boolean).join(' · ')
}

function exportLogs() {
  if (logError.value || !filteredLogs.value.length) return
  const deviceColumns = filteredLogs.value.some(event => event.device)
  const columns = deviceColumns ? [...logColumns,
    '设备 ID', '日志代次', '事件序号', '启动 ID', '开机后微秒', '时间来源', '同步时间'] : logColumns
  const rows = [columns, ...filteredLogs.value.map(event => {
    const row = [event.timestamp, severityLabels[event.severity ?? 'error'], event.code, eventSource(event),
      [eventLocation(event), event.message].filter(Boolean).join(' · ')]
    if (deviceColumns) {
      const device = event.device
      row.push(...(device ? [device.id, device.epoch, device.sequence, device.boot, String(device.uptime_us),
        device.utc_ms != null ? '设备发生时间' : '同步时间', device.synchronized_at ?? event.timestamp] :
        ['', '', '', '', '', '主机记录时间', '']))
    }
    return row
  })]
  const csv = rows.map(row => row.map(value => {
    const text = /^[\t\r\n]|^\s*[=+@-]/.test(value) ? "'" + value : value
    return '"' + text.replaceAll('"', '""') + '"'
  }).join(',')).join('\r\n')
  const url = URL.createObjectURL(new Blob(['\uFEFF', csv, '\r\n'], { type: 'text/csv;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = 'omnilink-logs-' + new Date().toISOString().slice(0, 19).replaceAll(':', '-') + 'Z.csv'
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

async function run(action: () => Promise<void>, feedback = deviceFeedback) {
  if (busy.value) return
  busy.value = true
  feedback.error = ''
  feedback.message = ''
  try { await action() } catch (reason) {
    feedback.error = reason instanceof Error ? reason.message : '操作失败'
  } finally { busy.value = false }
}

async function loadPorts() {
  await run(async () => {
    const result = await api<{ ports: string[] }>('/ports')
    ports.value = result.ports
  })
}

async function connect(targetPort: string) {
  if (!targetPort.trim() || telemetry.value?.upgrading) return
  await run(async () => {
    startupConnection.value = undefined
    const session = await api<Telemetry>('/device/connect', { port: targetPort.trim() })
    if (entered.value) {
      closeDeviceOptions()
      deviceFeedback.message = '设备已连接。'
    } else {
      startupConnection.value = { port: session.port, generation: session.generation }
      deviceFeedback.message = '串口已打开，等待主臂角度数据…'
    }
  })
}

async function connectWifi(targetAddress: string) {
  if (!targetAddress.trim() || telemetry.value?.upgrading) return
  await run(async () => {
    startupConnection.value = undefined
    const address = targetAddress.trim()
    const session = await api<Telemetry>('/device/connect/wifi', { address })
    if (entered.value) closeDeviceOptions()
    startupConnection.value = { port: session.port, generation: session.generation }
  }, wifiFeedback)
}

async function disconnect() {
  await run(async () => {
    await api('/device/disconnect', {})
    deviceFeedback.message = '设备已断开。'
  })
}

async function toggleDeviceOptions(anchor: 'header' | 'dock') {
  if (deviceOptionsAnchor.value === anchor && (deviceOptionsOpen.value || openingDeviceOptions.value)) {
    closeDeviceOptions()
    return
  }
  if (busy.value) return
  deviceOptionsAnchor.value = anchor
  deviceOptionsOpen.value = false
  manualPort.value = false
  openingDeviceOptions.value = true
  await loadPorts()
  if (openingDeviceOptions.value && !deviceFeedback.error) deviceOptionsOpen.value = true
  openingDeviceOptions.value = false
}

function closeDeviceOptions() {
  deviceOptionsAnchor.value = undefined
  deviceOptionsOpen.value = false
  openingDeviceOptions.value = false
  deviceFeedback.error = ''
}

function dismissDeviceOptions() {
  if (!deviceOptionsAnchor.value) return
  const trigger = portMenuInHeader.value ? headerPortTrigger.value : portTrigger.value
  closeDeviceOptions()
  trigger?.focus({ preventScroll: true })
}

function closeDeviceOptionsOutside(event: Event) {
  const controls = portMenuInHeader.value ? headerPortControls.value : portControls.value
  if (controls && !event.composedPath().includes(controls)) closeDeviceOptions()
}

function startCalibration() {
  calibrating.value = true
  frozen.value = null
  frozenArms.value = undefined
  clearCalibrationFeedback()
}

function exitCalibration() {
  calibrating.value = false
  clearCalibrationFeedback()
}

function switchArm(side: Side) {
  if (side === activeArm.value) return
  activeArm.value = side
  selected.value = null
  clearCalibrationFeedback()
}

function clearCalibrationFeedback() {
  zeroSelection.value = []
  zeroFeedback.error = ''
  zeroFeedback.message = ''
}

async function queryZero() {
  const side = activeArm.value
  await run(async () => {
    zeroStates[side] = zeroInJointOrder(await api<ZeroState>('/zero/' + side))
    zeroNeedsQuery[side] = false
    zeroFeedback.message = '已读取设备零位。'
  }, zeroFeedback)
}

function zeroInJointOrder(state: ZeroState): ZeroState {
  return {
    ...state,
    active_mask: reverseAxisMask(state.active_mask),
    valid_mask: reverseAxisMask(state.valid_mask),
    undo: state.undo && { ...state.undo, mask: reverseAxisMask(state.undo.mask) },
  }
}

async function writeZero(operation: 'set' | 'undo', axis?: number) {
  const side = activeArm.value
  const undo = zeroState.value?.undo
  const mask = operation === 'undo' ? undo?.mask : axis === undefined ? zeroSelectionMask.value : 1 << (axis - 1)
  if (!mask || !canWriteZero.value) return
  const joints = axes.filter(index => mask & (1 << (index - 1)))
  if (operation === 'set' && joints.some(index => angle(side, index) === null)) return
  await run(async () => {
    try {
      zeroStates[side] = zeroInJointOrder(await api<ZeroState>('/zero/' + side + '/' + operation, {
        mask: reverseAxisMask(mask), ...(operation === 'undo' ? { undo_token: undo?.token } : {}),
      }))
      zeroSelection.value = []
      const jointNames = joints.map(index => 'J' + index).join('、')
      zeroFeedback.message = sideNames[side] + ' ' + jointNames + (operation === 'set' ? ' 零点已设置。' : ' 已恢复到设置前的零位。')
    } catch (reason) {
      zeroNeedsQuery[side] = !(reason instanceof ApiError) || reason.status === 504
      if (operation === 'undo' && reason instanceof ApiError && reason.status === 409) delete zeroStates[side]
      throw reason
    }
  }, zeroFeedback)
}

onMounted(() => {
  phoneLayout.addEventListener('change', updatePhoneLayout)
  systemScheme.addEventListener('change', updateSystemScheme)
  if (showIntro.value) localStorage.setItem(introSeenKey, 'seen')
  openSocket()
  void api<{ url: string }>('/model').then(model => { modelUrl.value = model.url }).catch(() => {})
  document.addEventListener('pointerdown', closeDeviceOptionsOutside)
  document.addEventListener('focusin', closeDeviceOptionsOutside)
  void loadPorts()
  watchdog = window.setInterval(() => {
    if (channel.value && performance.now() - lastReceived > 2000) socket?.close()
  }, 500)
})
onBeforeUnmount(() => {
  phoneLayout.removeEventListener('change', updatePhoneLayout)
  systemScheme.removeEventListener('change', updateSystemScheme)
  closed = true
  document.removeEventListener('pointerdown', closeDeviceOptionsOutside)
  document.removeEventListener('focusin', closeDeviceOptionsOutside)
  clearTimeout(retry)
  clearTimeout(wifiRateConfirmationTimer)
  clearInterval(watchdog)
  clearInterval(logPoll)
  socket?.close()
})
</script>

<template>
  <StartupIntro v-if="!entered" :playing="showIntro" class="shell" :data-theme="dark ? 'dark' : 'light'"
    :style="themeStyle" @finish="showIntro = false">
    <section class="startup-connection-card" aria-labelledby="startup-connection-title">
      <header class="startup-connection-head">
        <span class="startup-connection-icon"><Usb :size="22" aria-hidden="true" /></span>
        <div>
          <h1 id="startup-connection-title">设备连接</h1>
          <p class="startup-instruction">识别到主臂后自动进入工作台。</p>
        </div>
      </header>
      <DeviceConnection v-model:port="port" :ports="portChoices" :busy="busy"
        :demo="demo" :message="deviceFeedback.message" :error="deviceFeedback.error"
        @refresh="loadPorts" @connect="connect" />
      <div v-if="development && startupDebug" class="startup-debug-actions">
        <button class="button quiet" type="button" :disabled="busy" @click="toggleStartupDebug">
          <Bug :size="14" aria-hidden="true" />关闭调试启动
        </button>
        <button v-if="canContinueStartup" class="button primary" type="button" @click="continueStartup">进入工作台</button>
      </div>
    </section>
  </StartupIntro>
  <div v-else ref="workbench" class="shell spatial-workbench" :data-theme="dark ? 'dark' : 'light'"
    :class="{ 'dragging-window': draggedPanel, 'single-panel-layout': singlePanel, 'mobile-logs-open': singlePanel && openPanels.logs }" :style="themeStyle"
    @pointermove="movePanelDrag" @pointerup="endPanelDrag" @pointercancel="endPanelDrag" @lostpointercapture="endPanelDrag">
    <header class="site-header">
      <div class="header-inner">
        <div class="brand">
          <a href="https://www.omnix-robot.com/" target="_blank" rel="noreferrer" aria-label="OMNI-X 官网"><img src="/omnix-logo.svg" alt="OMNI-X" /></a>
          <span class="brand-divider"></span>
          <span class="brand-name">OmniLink <strong>Lite</strong></span>
        </div>
        <nav aria-label="工作台浮窗">
          <button id="charts-trigger" type="button" :aria-expanded="openPanels.charts" aria-controls="charts-window"
            :disabled="calibrating && busy" @click="togglePanel('charts')"><Activity :size="15" />关节角度曲线</button>
          <button id="diagnostics-trigger" type="button" :aria-expanded="openPanels.diagnostics" aria-controls="diagnostics-window"
            @click="togglePanel('diagnostics')"><CircleDot :size="15" />设备概况</button>
          <button id="upgrade-trigger" type="button" :aria-expanded="openPanels.upgrade" aria-controls="upgrade-window"
            @click="togglePanel('upgrade')"><Upload :size="15" />设备升级</button>
          <button id="logs-trigger" type="button" :aria-expanded="openPanels.logs" aria-controls="logs-window"
            @click="togglePanel('logs')"><Terminal :size="15" aria-hidden="true" />运行日志</button>
        </nav>
        <div class="header-actions">
          <div ref="headerPortControls" class="page-actions header-port-controls" @keydown.esc="dismissDeviceOptions">
            <button v-if="deviceSession" class="button connect-button" type="button"
              :disabled="busy || telemetry?.upgrading" @click="disconnect"><Unplug :size="15" /> 断开连接</button>
            <button v-else ref="headerPortTrigger" class="button connect-button" type="button"
              :aria-expanded="portMenuInHeader && deviceOptionsOpen" :aria-busy="portMenuInHeader && openingDeviceOptions"
              aria-controls="header-device-options" @click="toggleDeviceOptions('header')"><Usb :size="15" /> 设备连接</button>
          </div>
          <a class="header-doc" href="https://github.com/omnix-robot/omnilink_lite_sdk/blob/main/README.zh-CN.md" target="_blank" rel="noreferrer">SDK 文档 <ArrowUpRight :size="14" /></a>
          <div class="view-actions">
            <PalettePicker v-model="paletteColor" v-model:appearance="appearance" :default-color="defaultColor" />
            <button v-if="development" class="icon-button startup-debug" type="button" title="调试启动" aria-label="调试启动"
              :aria-pressed="startupDebug" :disabled="busy" @click="toggleStartupDebug"><Bug :size="17" aria-hidden="true" /></button>
          </div>
        </div>
      </div>
    </header>

    <main class="dashboard" aria-label="实时监控">
        <section class="panel model-panel" aria-label="三维姿态">
          <RobotView :key="modelUrl" :model-url="modelUrl" :arms="telemetry?.arms" :dark="dark" :selected="modelSelection" :compact="singlePanel"
            :side="activeArm" :live="live" :connected="!!connected"
            :generation="telemetry?.generation"
            :zero-reference="calibrating" @selection-clear="selected = null" />
        </section>

      <div v-show="!singlePanel || panelInspectorOpen" class="inspector-stack">
        <Transition name="inspector" :css="!singlePanel">
        <div v-show="openPanels.charts" data-panel-slot="charts" class="inspector-slot">
        <aside id="charts-window" class="panel chart-sidebar inspector-window workspace-window"
          :class="{ 'front-window': frontPanel === 'charts' }" :style="panelStyles.charts"
          aria-labelledby="charts-title" @keydown.esc.stop="closePanel('charts')"
          @pointerdown.capture="frontPanel = 'charts'" @focusin="frontPanel = 'charts'">
          <div class="panel-head sidebar-head window-drag-handle" data-panel-height @pointerdown="startPanelDrag($event, 'charts')">
            <h2 id="charts-title"><Activity :size="18" aria-hidden="true" />关节角度曲线</h2>
            <div class="window-actions">
              <button v-if="calibrating" class="button quiet" :disabled="busy" @click="exitCalibration">退出校准</button>
              <button v-else class="button quiet" @click="startCalibration"><Crosshair :size="16" /> 零位校准</button>
              <button class="icon-button window-close" type="button" aria-label="关闭关节角度曲线" :disabled="calibrating && busy"
                @click="closePanel('charts')"><X :size="17" /></button>
            </div>
          </div>
          <div class="chart-body">
            <div class="chart-toolbar" data-panel-height>
            <div v-if="calibrating" class="calibration-reference">
              <p>请把固定装置按照图示位置逐轴校准。如果没有固定装置，请按照画面上的 URDF 零位校准。</p>
              <p v-if="!connected" class="notice">请先连接设备。</p>
              <div class="zero-tools">
                <button class="button quiet" :disabled="busy || !connected || telemetry?.upgrading" @click="queryZero">查询零位</button>
                <button v-if="zeroSelection.length" class="button quiet"
                  :disabled="!canWriteZero || zeroSelection.some(axis => angle(activeArm, axis) === null)"
                  @click="writeZero('set')">设置所选 {{ zeroSelection.length }} 轴零点</button>
                <button v-if="zeroState?.undo" class="button quiet"
                  :disabled="!canWriteZero"
                  @click="writeZero('undo')">撤销设置</button>
              </div>
              <p v-if="zeroFeedback.message" class="notice success" role="status">{{ zeroFeedback.message }}</p>
              <p v-if="zeroFeedback.error" class="notice error" role="alert">{{ zeroFeedback.error }}</p>
              <p v-if="zeroNeedsQuery[activeArm]" class="zero-result">请先查询该臂零位，再继续设置。</p>
            </div>
            <div class="sidebar-controls">
              <div class="segmented arm-switch" aria-label="机械臂">
                <button v-for="side in sides" :key="side" :class="side + '-color'" :aria-pressed="activeArm === side"
                  :disabled="calibrating && busy" @click="switchArm(side)"><i class="indicator"></i>{{ sideNames[side] }}</button>
              </div>
              <div class="chart-controls">
                <div class="segmented mono" aria-label="曲线时间范围">
                  <button v-for="value in [10, 30, 60]" :key="value" :aria-pressed="seconds === value" @click="seconds = value">{{ value }}s</button>
                </div>
                <button class="icon-button" :aria-label="frozen ? '继续曲线' : '暂停曲线'" :title="frozen ? '继续曲线' : '暂停曲线'" @click="toggleCurvePause">
                  <Play v-if="frozen" :size="15" /><Pause v-else :size="15" />
                </button>
              </div>
            </div>
            </div>
            <div class="joint-charts" data-panel-height="padding" tabindex="0" :aria-label="sideNames[activeArm] + '关节曲线列表'">
              <section v-for="axis in axes" :key="axis" class="joint-chart" :data-panel-height="axis === axes[0] ? '' : 'remaining-chart'"
                :class="[activeArm + '-color', { selected: selected === axis }]">
                <div class="joint-controls">
                  <h3>
                    <button class="chart-title mono" :aria-label="'高亮' + sideNames[activeArm] + ' J' + axis" :aria-pressed="selected === axis"
                      @click="selected = selected === axis ? null : axis">
                      <span class="axis-mark"><i class="indicator"></i>J{{ axis }}</span>
                      <span class="chart-reading" :class="{ missing: chartAngle(activeArm, axis) === null }" :title="axisIssue(activeArm, axis)?.message">
                        <i v-if="axisIssue(activeArm, axis)" class="axis-error"></i>{{ formatAngle(chartAngle(activeArm, axis)) }}<small v-if="chartAngle(activeArm, axis) !== null">°</small>
                      </span>
                    </button>
                  </h3>
                  <input v-if="calibrating" v-model="zeroSelection" class="zero-axis-checkbox" type="checkbox" :value="axis"
                    :aria-label="'选择 J' + axis + ' 校准'" :disabled="busy || (!zeroSelection.includes(axis) && angle(activeArm, axis) === null)" />
                  <button v-if="calibrating" class="button zero-axis-button" :aria-label="'设置' + sideNames[activeArm] + ' J' + axis + '零点'"
                    :disabled="!canWriteZero || angle(activeArm, axis) === null"
                    @click="writeZero('set', axis)">设置零点</button>
                </div>
                <AngleChart :samples="pageSamples" :side="activeArm" :joint="axis" :seconds="seconds" />
              </section>
            </div>
          </div>
          <PanelResizeHandles label="调整关节曲线窗口大小"
            @resize="(event, edge) => startPanelDrag(event, 'charts', edge)"
            @step="(edge, dx, dy) => stepResize('charts', edge, dx, dy)" />
        </aside>
        </div>
        </Transition>
      <Transition name="inspector" :css="!singlePanel">
      <div v-show="openPanels.diagnostics" data-panel-slot="diagnostics" class="inspector-slot">
      <section id="diagnostics-window" class="panel inspector-window workspace-window"
        :class="{ 'front-window': frontPanel === 'diagnostics' }" :style="panelStyles.diagnostics"
        aria-labelledby="diagnostics-title" @keydown.esc.stop="closePanel('diagnostics')"
        @pointerdown.capture="frontPanel = 'diagnostics'" @focusin="frontPanel = 'diagnostics'">
        <header class="panel-head sidebar-head window-drag-handle" data-panel-height @pointerdown="startPanelDrag($event, 'diagnostics')">
          <h2 id="diagnostics-title"><CircleDot :size="18" aria-hidden="true" />设备概况</h2>
          <button class="icon-button window-close" type="button" aria-label="关闭设备概况" @click="closePanel('diagnostics')"><X :size="17" /></button>
        </header>
        <div class="diagnostics-body" data-panel-height="padding" tabindex="0" aria-label="左右臂诊断详情">
          <div data-panel-height>
          <UsbWifiSetup v-if="connected && !demo && openPanels.diagnostics" :key="telemetry?.generation" :request="api"
            :set-feedback-rate="setWifiRate"
            :wireless="wifiMode" :address="wifiMode ? currentPort : undefined"
            :left-rate="feedbackRates.left" :right-rate="feedbackRates.right"
            :busy="busy || !!telemetry?.upgrading" @switch="connectWifi" />
          <p v-if="usbWifiSetup && wifiFeedback.error" class="notice error diagnostics-error" role="alert">{{ wifiFeedback.error }}</p>
          <p v-if="telemetry?.error" class="notice error diagnostics-error" role="alert">{{ telemetry.error }}</p>
          <section class="diagnostics-card">
            <table class="arm-diagnostics" aria-label="左右臂反馈">
              <thead>
                <tr>
                  <td>角度反馈</td>
                  <th v-for="side in sides" :key="side" scope="col">
                    <span class="status-pill" :class="{ 'has-frames': isFresh(telemetry?.arms[side]) }"
                      :title="isFresh(telemetry?.arms[side]) ? '已收到角度帧' : '等待角度帧'">
                      <i class="indicator"></i>{{ sideNames[side] }}
                    </span>
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <th scope="row" title="最近 10 秒的状态快照中，主机距上次收到该臂角度帧的平均时间">平均反馈年龄（10 秒）</th>
                  <td v-for="side in sides" :key="side" class="mono">{{ connected && feedbackStats[side]?.average != null ? feedbackStats[side].average.toFixed(1) + ' ms' : '—' }}</td>
                </tr>
                <tr>
                  <th scope="row" title="最近 10 秒的状态快照中，主机距上次收到该臂角度帧的最长时间">最大反馈年龄（10 秒）</th>
                  <td v-for="side in sides" :key="side" class="mono">{{ connected && feedbackStats[side]?.maximum != null ? feedbackStats[side].maximum.toFixed(1) + ' ms' : '—' }}</td>
                </tr>
                <tr>
                  <th scope="row" title="适用于 USB 或使用最大速度档位的 Wi-Fi，按反馈帧序号与实收帧数估算">丢包率（10 秒）</th>
                  <td v-for="side in sides" :key="side" class="mono">{{ connected && feedbackStats[side]?.loss != null ? feedbackStats[side].loss.toFixed(2) + '%' : '—' }}</td>
                </tr>
              </tbody>
            </table>
            <dl v-if="connected && wifiMode" class="diagnostic-data">
              <div title="当前连接近一小时内 UDP 反馈间隔达到 100 ms 的次数">
                <dt>UDP 停顿（近 1 小时，≥100 ms）</dt>
                <dd class="mono">{{ telemetry?.wifi_udp_stalls_1h == null ? '—' : telemetry.wifi_udp_stalls_1h + ' 次' }}</dd>
              </div>
            </dl>
            <template v-for="side in sides" :key="side">
              <ul v-if="connected && telemetry?.arms[side].diagnostics.length" class="diagnostic-list" :aria-label="sideNames[side] + '诊断'">
                <li v-for="item in telemetry.arms[side].diagnostics" :key="item.code">
                  <strong>{{ sideNames[side] }} <span class="mono">{{ item.code }}</span></strong><span>{{ item.message }}</span>
                </li>
              </ul>
            </template>
          </section>
          <section class="diagnostics-card" aria-labelledby="device-info-title">
            <h3 id="device-info-title" class="diagnostics-card-title">设备信息</h3>
            <dl class="diagnostic-data">
              <div>
                <dt>设备 SN</dt>
                <dd class="device-serial">
                  <button v-if="serialNumber" type="button" class="device-serial-number mono"
                    :aria-label="'复制设备 SN ' + serialNumber" @click="copySerialNumber">{{ serialNumber }}</button>
                  <span v-else>—</span>
                  <span class="device-serial-copied" role="status">{{ serialCopied ? '已复制' : '' }}</span>
                </dd>
              </div>
              <div><dt>控制器固件版本</dt><dd class="mono">{{ telemetry?.firmware_version ?? '—' }}</dd></div>
              <div>
                <dt>编码器版本</dt>
                <dd class="mono">{{ encoderVersion }}</dd>
              </div>
            </dl>
          </section>
          </div>
        </div>
        <PanelResizeHandles label="调整设备概况窗口大小"
          @resize="(event, edge) => startPanelDrag(event, 'diagnostics', edge)"
          @step="(edge, dx, dy) => stepResize('diagnostics', edge, dx, dy)" />
      </section>
      </div>
      </Transition>
      <Transition name="inspector" :css="!singlePanel">
      <div v-show="openPanels.upgrade" data-panel-slot="upgrade" class="inspector-slot">
        <section id="upgrade-window" class="panel inspector-window workspace-window"
          :class="{ 'front-window': frontPanel === 'upgrade' }" :style="panelStyles.upgrade"
          aria-labelledby="upgrade-title" @keydown.esc.stop="closePanel('upgrade')"
          @pointerdown.capture="frontPanel = 'upgrade'" @focusin="frontPanel = 'upgrade'">
          <header class="panel-head sidebar-head window-drag-handle" data-panel-height @pointerdown="startPanelDrag($event, 'upgrade')">
            <h2 id="upgrade-title"><Upload :size="18" aria-hidden="true" />设备升级</h2>
            <button class="icon-button window-close" type="button" aria-label="关闭设备升级" @click="closePanel('upgrade')"><X :size="17" /></button>
          </header>
          <DeviceUpgrade :open="openPanels.upgrade" :telemetry="telemetry" :request="api" @model-updated="modelUrl = $event" />
          <PanelResizeHandles label="调整设备升级窗口大小"
            @resize="(event, edge) => startPanelDrag(event, 'upgrade', edge)"
            @step="(edge, dx, dy) => stepResize('upgrade', edge, dx, dy)" />
        </section>
      </div>
      </Transition>
      </div>
    </main>

    <div data-panel-slot="logs" class="console-slot" :class="{ 'logs-expanded': openPanels.logs }">
    <footer class="console-dock" :class="{ 'logs-open': openPanels.logs, 'front-window': frontPanel === 'logs' }"
      :style="openPanels.logs ? panelStyles.logs : undefined" @keydown.esc="closePanel('logs')" @pointerdown.capture="frontPanel = 'logs'" @focusin="frontPanel = 'logs'">
      <header v-if="openPanels.logs" class="dock-toolbar window-drag-handle" data-panel-height @pointerdown="startPanelDrag($event, 'logs')">
        <h2 id="log-title"><Terminal :size="15" /> 运行日志</h2>
        <span class="mono log-count" :data-level="logBadgeLevel" title="最近记录数">
          {{ logError ? '—' : logCount ?? '—' }}
        </span>
        <select v-model="logLevel" class="log-level-filter" aria-label="日志级别">
          <option value="all">全部级别</option>
          <option v-for="(label, level) in severityLabels" :key="level" :value="level">{{ label }}</option>
        </select>
        <label class="log-filter">
          <Search :size="14" />
          <input v-model="logFilter" type="search" placeholder="筛选日志" aria-label="筛选日志" />
        </label>
        <button class="button log-export" type="button" aria-label="导出日志" title="导出当前筛选结果为 CSV"
          :disabled="!!logError || !filteredLogs.length" @click="exportLogs"><Download :size="14" aria-hidden="true" />导出</button>
        <button class="button log-clear" type="button" :disabled="clearingLogs || !logCount"
          @click="clearLogs">清空</button>
        <button class="icon-button window-close" type="button" aria-label="关闭运行日志" :aria-expanded="true"
          aria-controls="logs-window" @click="closePanel('logs')"><X :size="17" /></button>
      </header>
      <div class="console-status" data-panel-height aria-label="控制台状态">
        <div ref="portControls" class="console-link" @keydown.esc.stop="dismissDeviceOptions">
          <span class="status-pill" :class="{ connected, demo }" :title="currentPort || undefined">
            <i class="indicator"></i>{{ statusLabel }}
          </span>
          <div ref="dockPortAnchor" class="console-port-control">
            <button ref="portTrigger" class="console-device mono" type="button"
              :aria-expanded="!portMenuInHeader && deviceOptionsOpen" :aria-busy="!portMenuInHeader && openingDeviceOptions"
              aria-controls="device-options" :aria-label="'选择串口' + (currentPort ? ' · ' + currentPort : '')" @click="toggleDeviceOptions('dock')">
              <Usb :size="13" aria-hidden="true" /><span>{{ currentPort || '选择串口' }}</span>
              <ChevronDown :size="13" aria-hidden="true" />
            </button>
            <span v-if="deviceFeedback.message && !deviceOptionsOpen" class="sr-only" role="status">{{ deviceFeedback.message }}</span>
          </div>
        </div>
        <div v-if="!singlePanel || !openPanels.logs" class="console-metrics">
          <span class="console-pose" :class="{ live: live && !calibrating, reference: calibrating }">
            <i class="indicator"></i>{{ calibrating ? 'URDF 零位 · 14 轴 0°' : live ? '姿态同步' : '等待数据' }}
          </span>
          <span class="mono console-axes">{{ valid }}/14 <span class="status-caption">有效轴</span></span>
          <span class="console-rates" role="group" aria-label="设备反馈帧率">
            <span v-for="side in sides" :key="side" class="console-rate">
              {{ sideNames[side] }}
              <span class="mono">{{ connected && feedbackRates[side] !== null ? feedbackRates[side] + ' Hz' : '—' }}</span>
            </span>
          </span>
        </div>
      </div>
      <div v-show="openPanels.logs" id="logs-window" class="log-scroll" tabindex="0" role="region" aria-label="日志记录">
        <div data-panel-height="log-preview">
        <p v-if="logError" class="log-empty" role="alert">{{ logError }}</p>
        <p v-else-if="!logEvents" class="log-empty">正在读取运行日志…</p>
        <p v-else-if="!logEvents.length" class="log-empty">暂无运行记录</p>
        <p v-else-if="!filteredLogs.length" class="log-empty">没有匹配的日志</p>
        <ul v-else-if="singlePanel" class="mobile-log-list">
          <li v-for="event in filteredLogs" :key="event.id">
            <div class="mobile-log-meta">
              <span class="log-severity" :data-level="event.severity ?? 'error'">{{ severityLabels[event.severity ?? 'error'] }}</span>
              <time :datetime="event.timestamp">{{ logTime.format(new Date(event.timestamp)) }}{{ event.device && event.device.utc_ms == null ? ' · 同步' : '' }}</time>
            </div>
            <div class="mobile-log-details">
              <span>{{ eventSource(event) }}</span><span class="mono">{{ event.code }}</span>
            </div>
            <p>{{ eventSummary(event) }}</p>
          </li>
        </ul>
        <table v-else class="log-table">
          <thead><tr><th v-for="column in logColumns" :key="column" scope="col">{{ column }}</th></tr></thead>
          <tbody>
            <tr v-for="event in filteredLogs" :key="event.id">
              <td class="mono" :title="event.device ? '启动 ' + event.device.boot + ' · 开机后 ' + (event.device.uptime_us / 1e6).toFixed(3) + ' s' : undefined">
                <time :datetime="event.timestamp">{{ logTime.format(new Date(event.timestamp)) }}</time>
                <small v-if="event.device && event.device.utc_ms == null" class="log-time-kind">同步时间</small>
              </td>
              <td><span class="log-severity" :data-level="event.severity ?? 'error'">{{ severityLabels[event.severity ?? 'error'] }}</span></td>
              <td class="mono">{{ event.code }}</td><td>{{ eventSource(event) }}</td><td>{{ eventSummary(event) }}</td>
            </tr>
          </tbody>
        </table>
        </div>
      </div>
      <PanelResizeHandles v-if="openPanels.logs" label="调整运行日志窗口大小"
        @resize="(event, edge) => startPanelDrag(event, 'logs', edge)"
        @step="(edge, dx, dy) => stepResize('logs', edge, dx, dy)" />
    </footer>
    </div>
    <Teleport v-if="portMenuTarget" :to="portMenuTarget">
      <div v-if="deviceOptionsOpen" :id="portMenuInHeader ? 'header-device-options' : 'device-options'"
        class="port-dropdown" :class="{ advanced: advancedPortOptions, 'header-port-dropdown': portMenuInHeader }"
        role="group" aria-label="设备连接">
        <DeviceConnection v-if="advancedPortOptions" v-model:port="port" :ports="ports" :manual="true"
          :busy="busy || !!telemetry?.upgrading"
          :demo="demo" :message="deviceFeedback.message" :error="deviceFeedback.error"
          @refresh="loadPorts" @connect="connect" />
        <template v-else>
          <button v-for="choice in portChoices" :key="choice" class="port-option mono" type="button"
            :aria-current="choice === currentPort ? 'true' : undefined"
            :disabled="busy || !!telemetry?.upgrading || (connected && choice === currentPort)"
            @click="connect(choice)">
            {{ choice }} <span v-if="choice === currentPort">当前</span>
          </button>
          <button class="port-option" type="button" :disabled="busy || !!telemetry?.upgrading" @click="manualPort = true">手动输入</button>
          <p v-if="deviceFeedback.error" class="port-details error" role="alert">{{ deviceFeedback.error }}</p>
        </template>
      </div>
      <p v-else-if="deviceFeedback.error" class="port-dropdown port-details error" :class="{ 'header-port-dropdown': portMenuInHeader }"
        role="alert">{{ deviceFeedback.error }}</p>
    </Teleport>
  </div>
</template>
