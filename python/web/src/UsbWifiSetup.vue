<script setup lang="ts">
import { Search } from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import type { WifiStatus } from './types'

interface WifiNetwork { ssid: string; rssi: number; channel: number; secure: boolean; saved: boolean }

const props = defineProps<{
  busy: boolean
  wireless: boolean
  address?: string
  leftRate: number | null
  rightRate: number | null
  request: <T>(path: string, body?: object) => Promise<T>
  setFeedbackRate: (hz: number) => Promise<WifiStatus>
}>()
const emit = defineEmits<{ switch: [address: string] }>()
const endpoint = '/device/wifi'
const rates = [15, 25, 40, 50, 0]
const status = shallowRef<WifiStatus>()
const ssid = ref('')
const password = ref('')
const loading = ref(false)
const submitting = ref(false)
const error = ref('')
const submitError = ref('')
const networks = shallowRef<WifiNetwork[]>()
const filter = ref('')
const editingNetwork = ref(false)
const scanning = ref(false)
const scanError = ref('')
const manual = ref(false)
const selection = shallowRef<WifiNetwork>()
const matchingNetworks = computed(() => networks.value?.filter(network =>
  network.ssid.toLowerCase().includes(filter.value.trim().toLowerCase())))
const disabled = computed(() => submitting.value || props.busy)
const encoder = new TextEncoder()
const inputError = computed(() => {
  if (!ssid.value || encoder.encode(ssid.value).length > 32) return '请输入 1–32 字节的网络名称。'
  const passwordSize = encoder.encode(password.value).length
  if (selection.value?.secure && passwordSize === 0) return '请输入 Wi-Fi 密码。'
  return passwordSize && (passwordSize < 8 || passwordSize > 63) ? '密码须为 8–63 字节，开放网络可留空。' : ''
})
const reasonText: Record<number, string> = {
  15: '认证握手超时', 200: '超出网络覆盖或信号较弱', 201: '找不到该网络',
  202: '认证失败，请检查密码', 203: '设备无法加入该网络', 204: '认证握手超时',
}
const failure = computed(() => {
  const info = status.value
  if (!info) return ''
  if (info.dhcp_failed || info.failed_dhcp) return '未获取到 IP 地址，请检查路由器 DHCP。'
  const reason = info.failed_reason || (info.state === 'failed' ? info.reason : 0)
  if (reason) return (reasonText[reason] ?? '设备连接失败') + '（原因码 ' + reason + '）'
  return ''
})
let active = false
let timer: number | undefined

async function refresh() {
  if (!active || loading.value || submitting.value) return
  clearTimeout(timer)
  if (props.busy) {
    timer = window.setTimeout(refresh, 1500)
    return
  }
  loading.value = true
  try {
    status.value = await props.request<WifiStatus>(endpoint)
    error.value = ''
    if (active) timer = window.setTimeout(refresh, status.value.state === 'connecting' ? 1000 : 3000)
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '无法读取设备 Wi-Fi 状态。'
    if (active) timer = window.setTimeout(refresh, 3000)
  } finally {
    loading.value = false
  }
}

async function configure(saved = false) {
  if (disabled.value || loading.value || (!saved && inputError.value)) return
  clearTimeout(timer)
  submitting.value = true
  error.value = ''
  submitError.value = ''
  try {
    status.value = saved
      ? await props.request<WifiStatus>(endpoint + '/saved', { ssid: ssid.value })
      : await props.request<WifiStatus>(endpoint, { ssid: ssid.value, password: password.value })
    password.value = ''
  } catch (reason) {
    submitError.value = reason instanceof Error ? reason.message : '无法提交 Wi-Fi 设置。'
  } finally {
    submitting.value = false
    if (active) timer = window.setTimeout(refresh, 1500)
  }
}

async function changeRate(hz: number) {
  if (disabled.value || loading.value || status.value?.feedback_hz === hz) return
  clearTimeout(timer)
  submitting.value = true
  submitError.value = ''
  try {
    status.value = await props.setFeedbackRate(hz)
    error.value = ''
  } catch (reason) {
    submitError.value = reason instanceof Error ? reason.message : '无法调整反馈速率。'
  } finally {
    submitting.value = false
    if (active) timer = window.setTimeout(refresh, 1500)
  }
}

async function scan() {
  if (scanning.value || disabled.value) return
  scanning.value = true
  scanError.value = ''
  try {
    const result = await props.request<{ networks: WifiNetwork[] }>(endpoint + '/scan', {})
    networks.value = result.networks
  } catch (reason) {
    scanError.value = reason instanceof Error ? reason.message : '无法扫描附近的 Wi-Fi。'
  } finally {
    scanning.value = false
  }
}

function toggleNetworkEditor() {
  editingNetwork.value = !editingNetwork.value
  if (editingNetwork.value && networks.value === undefined) void scan()
}

function chooseNetwork(network?: WifiNetwork) {
  selection.value = network
  manual.value = !network
  ssid.value = network?.ssid ?? ''
  password.value = ''
  submitError.value = ''
}

onMounted(() => {
  active = true
  void refresh()
})
onBeforeUnmount(() => {
  active = false
  clearTimeout(timer)
})
</script>

<template>
  <section class="diagnostics-card usb-wifi-setup" aria-labelledby="usb-wifi-title">
    <header class="panel-head">
      <h2 id="usb-wifi-title">{{ wireless ? '已通过 Wi-Fi 连接' : '已通过串口连接' }}</h2>
      <div class="wifi-actions">
        <button v-if="status?.address && !wireless" type="button" class="button quiet" :disabled="disabled"
          @click="emit('switch', status.address)">切换到 Wi-Fi 链接</button>
        <button v-if="!wireless" type="button" class="button quiet" :disabled="disabled || !status"
          :aria-expanded="editingNetwork" aria-controls="wifi-network-editor" @click="toggleNetworkEditor">更改 Wi-Fi 网络</button>
      </div>
    </header>
    <section class="wifi-network-details" aria-labelledby="wifi-network-title">
      <h3 id="wifi-network-title" class="diagnostics-card-title">网络详情</h3>
      <dl class="diagnostic-data">
        <div v-if="status?.ssid"><dt>网络名称</dt><dd>{{ status.ssid }}</dd></div>
        <div><dt>设备 IP</dt><dd class="mono">{{ status?.address || address || '未获取' }}</dd></div>
        <div v-if="status?.mac"><dt>Wi-Fi MAC</dt><dd class="mono">{{ status.mac }}</dd></div>
        <div v-if="status?.rssi != null"><dt>信号强度</dt><dd class="mono">{{ status.rssi }} dBm</dd></div>
      </dl>
      <p v-if="wireless" class="notice">要更改设备网络，请先在「设备连接」中切换到 USB。</p>
    </section>
    <div v-if="wireless" class="wifi-feedback-rates">
      <div class="wifi-rate-readings">
        <span>实际反馈率</span>
        <span class="mono">左臂 {{ leftRate === null ? '—' : leftRate + ' Hz' }}</span>
        <span class="mono">右臂 {{ rightRate === null ? '—' : rightRate + ' Hz' }}</span>
      </div>
      <div v-if="status?.feedback_hz != null" class="wifi-rate-picker" role="group" aria-label="发送档位">
        <div class="segmented">
          <button v-for="hz in rates" :key="hz" type="button" :class="{ mono: hz > 0 }"
            :aria-pressed="status.feedback_hz === hz" :disabled="disabled || loading"
            @click="changeRate(hz)">{{ hz === 0 ? '最大速度' : hz + ' Hz' }}</button>
        </div>
      </div>
    </div>
    <p v-if="submitError || error" class="notice error" role="alert">{{ submitError || error }}</p>
    <p v-else-if="failure" class="notice error" role="status">{{ failure }}</p>
    <div v-if="status && !wireless" v-show="editingNetwork" id="wifi-network-editor" class="usb-wifi-action">
      <div class="wifi-scan-controls">
        <div class="wifi-search field-row">
          <Search :size="15" aria-hidden="true" />
          <input v-model="filter" type="search" placeholder="搜索网络名称" aria-label="搜索网络名称" />
        </div>
        <button type="button" class="button quiet" :disabled="scanning || disabled" @click="scan">
          {{ scanning ? '扫描中…' : '重新扫描' }}
        </button>
      </div>
      <p v-if="scanError" class="notice error" role="alert">{{ scanError }}</p>
      <p v-if="!scanning && !scanError && !matchingNetworks?.length" class="notice">
        {{ networks?.length ? '没有匹配的网络' : '未发现附近网络' }}
      </p>
      <ul v-if="matchingNetworks?.length" class="wifi-scan-list">
        <li v-for="network in matchingNetworks" :key="network.ssid + ':' + network.secure">
          <button type="button" class="button quiet" :aria-pressed="selection === network || (selection?.ssid === network.ssid && selection?.secure === network.secure)"
            :disabled="disabled" @click="chooseNetwork(network)">
            <span>{{ network.ssid }}</span>
            <small>{{ network.saved ? '已保存' : network.secure ? '加密' : '开放' }} · {{ network.rssi }} dBm</small>
          </button>
        </li>
      </ul>
      <button type="button" class="button quiet wifi-manual" :disabled="disabled" @click="chooseNetwork()">
        手动输入网络名称
      </button>
      <form v-if="selection || manual" class="field" @submit.prevent="configure()">
        <p v-if="selection" class="wifi-selection">{{ selection.ssid }}</p>
        <button v-if="selection?.saved" type="button" class="button primary" :disabled="disabled || loading"
          @click="configure(true)">使用已保存的密码连接</button>
        <template v-if="manual">
          <label for="usb-wifi-ssid">网络名称</label>
          <div class="field-row">
            <input id="usb-wifi-ssid" v-model="ssid" :disabled="disabled" placeholder="SSID" autocomplete="off"
              autocapitalize="off" spellcheck="false" required />
          </div>
        </template>
        <template v-if="manual || selection?.secure">
          <label for="usb-wifi-password">{{ selection?.saved ? '更改密码' : '密码' }}</label>
          <div class="field-row">
            <input id="usb-wifi-password" v-model="password" :disabled="disabled" type="password" autocomplete="off"
              :placeholder="manual ? '开放网络可留空' : '输入密码'" />
          </div>
        </template>
        <p v-if="ssid && inputError" class="notice">{{ inputError }}</p>
        <button type="submit" class="button primary" :disabled="disabled || loading || !!inputError">
          {{ submitting ? '正在提交…' : '加入网络' }}
        </button>
      </form>
    </div>
  </section>
</template>

<style scoped>
.usb-wifi-setup .panel-head { align-items: center; flex-wrap: wrap; }
.wifi-actions { display: flex; align-items: center; gap: 6px; margin-left: auto; }
.wifi-network-details { margin-top: 8px; }
#wifi-network-title { color: var(--inspector-text); }
.usb-wifi-setup :is(.notice, .usb-wifi-action) { margin-top: 8px; }
.usb-wifi-action summary { width: fit-content; color: var(--inspector-text); cursor: pointer; font-size: 13px; }
.usb-wifi-action .field { margin-top: 8px; }
.usb-wifi-action .field > button { justify-self: start; }
.wifi-scan-controls { display: flex; gap: 6px; margin-top: 8px; }
.wifi-search { flex: 1; position: relative; }
.wifi-search svg { position: absolute; left: 11px; color: var(--inspector-muted); pointer-events: none; }
.wifi-scan-controls > button { flex: none; }
.wifi-scan-list { max-height: 12rem; overflow: auto; list-style: none; margin: 6px 0; padding: 0; }
.wifi-scan-list button { display: flex; width: 100%; justify-content: space-between; gap: 8px; text-align: left; }
.wifi-scan-list button span { overflow-wrap: anywhere; }
.wifi-scan-list button small { white-space: nowrap; }
.wifi-scan-list button[aria-pressed="true"] { border-color: currentColor; }
.wifi-manual { margin-top: 6px; }
.wifi-selection { font-weight: 600; overflow-wrap: anywhere; }
.wifi-feedback-rates { display: grid; gap: 8px; margin-top: 8px; }
.wifi-rate-readings {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px 10px;
  color: var(--inspector-muted);
  font-size: 12px;
}
.wifi-rate-readings .mono { color: var(--inspector-text); }
.wifi-rate-picker { display: grid; gap: 6px; min-width: 0; color: var(--inspector-muted); font-size: 12px; }
.wifi-rate-picker .segmented { display: grid; grid-template-columns: repeat(auto-fit, minmax(45px, 1fr)); }
.wifi-rate-picker .segmented button { min-height: 33px; padding-inline: 2px; white-space: nowrap; }
@media (pointer: coarse) {
  .wifi-rate-picker .segmented button { min-height: 44px; }
}
</style>
