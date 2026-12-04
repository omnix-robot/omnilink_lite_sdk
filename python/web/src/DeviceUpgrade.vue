<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Upload } from '@lucide/vue'
import { type Telemetry } from './types'

type Kind = 'esp32' | 'urdf' | 'sdk'
type Source = 'local' | 'online'
type Release = {
  status: 'available' | 'current' | 'unpublished' | 'unsupported'
  current_version?: string | null
  version?: string | null
  size?: number | null
  sha256?: string | null
  target?: string
  message?: string
  release_notes?: string | null
  local_control?: boolean
  generation?: number
}
type SdkStatus = { instance: string; current_version?: string; state: string; error?: string }
type Job = {
  kind: Kind
  source: Source
  state: 'running' | 'done' | 'failed'
  phase: string
  progress: number
  error: string | null
  demo: boolean
}

const props = defineProps<{
  open: boolean
  telemetry?: Telemetry
  request: <T>(path: string, body?: object) => Promise<T>
}>()
const emit = defineEmits<{ modelUpdated: [url: string] }>()

const source = ref<Source>('online')
const kind = ref<Kind>('esp32')
const file = ref<File>()
const fileInput = ref<HTMLInputElement>()
const draggingFile = ref(false)
const release = ref<Release>()
const installedVersion = ref<string | null>()
const sdkLocalInstall = ref(false)
const checking = ref(false)
let releaseRequest = 0
const job = ref<Job | null>(null)
const pending = ref(false)
const error = ref('')
const message = ref('')
const sdkRestart = ref<{ instance: string; version: string; deadline: number }>()
const deviceTarget = computed(() => kind.value === 'esp32')
const currentVersion = computed(() => deviceTarget.value
  ? props.telemetry?.firmware_version || release.value?.current_version
  : installedVersion.value || release.value?.current_version)
const sameVersion = computed(() => release.value?.status === 'current' && !!currentVersion.value && currentVersion.value === release.value.version)
const busy = computed(() => pending.value || !!sdkRestart.value || !!props.telemetry?.upgrading || job.value?.state === 'running')
const needsOta = computed(() => props.telemetry?.mode !== 'demo' &&
  (kind.value === 'esp32' || props.telemetry?.mode === 'wifi'))
const canStart = computed(() => !busy.value
  && (!deviceTarget.value || (props.telemetry?.state === 'connected' && (!needsOta.value || !!props.telemetry?.app_ota_supported)))
  && (source.value === 'local' ? !!file.value && (kind.value !== 'sdk' || sdkLocalInstall.value) : release.value?.status === 'available'
    && !!release.value.sha256 && release.value.local_control !== false
    && (!deviceTarget.value || release.value.generation === props.telemetry?.generation)))
const labels: Record<Kind, string> = {
  esp32: '主控固件', urdf: 'URDF', sdk: 'SDK',
}
const localPackage = computed(() => ({
  esp32: { extension: '.bin', label: '应用固件 firmware.bin', limit: 4 },
  urdf: { extension: '.zip', label: '模型包 OmniLink-Lite-URDF-X.Y.Z.zip', limit: 512 },
  sdk: { extension: '.whl', label: 'SDK 安装包（.whl）', limit: 512 },
})[kind.value])
const targetLabel = computed(() => {
  const target = release.value?.target || ''
  const names: Record<string, string> = { 'windows-x64': 'Windows x64', 'linux-x64': 'Linux x64' }
  return names[target] || ''
})
const endpoint = computed(() => deviceTarget.value ? `/upgrade/${kind.value}/release` : `/updates/${kind.value}`)
let timer: number | undefined
let mounted = true

function sizeText(size: number) {
  return size >= 1024 * 1024 ? `${(size / (1024 * 1024)).toFixed(2)} MiB` : `${(size / 1024).toFixed(1)} KiB`
}

function schedule() {
  clearTimeout(timer)
  if (mounted && (props.open || sdkRestart.value || job.value?.state === 'running')) {
    timer = window.setTimeout(refresh, sdkRestart.value ? 750 : job.value?.state === 'running' ? 350 : 1500)
  }
}

async function refresh() {
  try {
    if (sdkRestart.value) {
      await pollSdk()
    } else {
      const state = await props.request<{ job: Job | null }>('/upgrade')
      if (!pending.value) job.value = state.job
    }
  } catch {
    // Keep the last progress visible during a temporary service interruption.
  } finally {
    schedule()
  }
}

async function pollSdk() {
  const restart = sdkRestart.value
  if (!restart) return
  if (Date.now() >= restart.deadline) {
    sdkRestart.value = undefined
    message.value = ''
    error.value = '仍未确认 SDK 安装结果，请重新检查在线版本。'
    return
  }
  try {
    const state = await props.request<SdkStatus>('/updates/sdk/status')
    if (state.state === 'failed') {
      sdkRestart.value = undefined
      message.value = ''
      error.value = state.error || 'SDK 安装失败。'
    } else if (state.instance !== restart.instance && state.current_version === restart.version) {
      window.location.reload()
    }
  } catch (reason) {
    if (typeof reason === 'object' && reason !== null && 'status' in reason && reason.status === 404) {
      // A previously released SDK can serve the workbench before it supports update status.
      const health = await props.request<Telemetry>('/status')
      if (typeof health.state === 'string') window.location.reload()
    }
  }
}

async function checkRelease() {
  const requestId = ++releaseRequest
  const checkedGeneration = deviceTarget.value ? props.telemetry?.generation : undefined
  error.value = ''
  message.value = ''
  checking.value = true
  release.value = undefined
  if (!deviceTarget.value) {
    const installed = kind.value === 'sdk' ? '/updates/sdk/status' : '/model'
    void props.request<{ current_version?: string; version?: string; local_install?: boolean }>(installed).then(result => {
      if (requestId === releaseRequest) {
        installedVersion.value = result.current_version || result.version
        sdkLocalInstall.value = !!result.local_install
      }
    }).catch(() => {})
  }
  try {
    const result = await props.request<Release>(`${endpoint.value}?channel=stable`)
    if (requestId === releaseRequest && (!deviceTarget.value || (
      checkedGeneration === props.telemetry?.generation && result.generation === checkedGeneration
    ))) release.value = result
  } catch (reason) {
    if (requestId === releaseRequest && source.value === 'online') error.value = reason instanceof Error ? reason.message : '无法获取在线版本。'
  } finally {
    if (requestId === releaseRequest) checking.value = false
  }
}

function selectFile(files: FileList | null | undefined) {
  if (busy.value || !files?.length) return
  const selectedFile = files[0]
  const { extension, limit } = localPackage.value
  if (files.length !== 1 || !selectedFile.name.toLowerCase().endsWith(extension) || !selectedFile.size || selectedFile.size > limit * 1024 * 1024) {
    file.value = undefined
    error.value = `请选择一个不超过 ${limit} MiB 的 ${extension} 文件。`
    return
  }
  file.value = selectedFile
  error.value = ''
}

function chooseFile(event: Event) {
  const input = event.target as HTMLInputElement
  selectFile(input.files)
  input.value = ''
}

function dragOver(event: DragEvent) {
  if (!event.dataTransfer?.types.includes('Files')) return
  draggingFile.value = !busy.value
  event.dataTransfer.dropEffect = draggingFile.value ? 'copy' : 'none'
}

function dropFile(event: DragEvent) {
  draggingFile.value = false
  selectFile(event.dataTransfer?.files)
}

async function start() {
  if (!canStart.value) return
  const selected = release.value
  const details = source.value === 'online' && selected ? [
    labels[kind.value], targetLabel.value,
    `${selected.current_version || '未识别'} → ${selected.version}`, selected.size != null ? sizeText(selected.size) : '',
  ] : [labels[kind.value], file.value?.name, file.value ? sizeText(file.value.size) : '']
  if (deviceTarget.value) details.push('请确认双臂已经停止运动，并在升级期间保持停止。')
  if (!window.confirm(details.filter(Boolean).join('\n'))) return
  error.value = ''
  message.value = ''
  pending.value = true
  const local = source.value === 'local'
  const packagePath = local ? `/local?filename=${encodeURIComponent(file.value!.name)}` : ''
  const packageBody = local ? file.value : { channel: 'stable', sha256: selected?.sha256 }
  try {
    if (deviceTarget.value) {
      const generation = source.value === 'online' ? selected?.generation : props.telemetry?.generation
      const query = new URLSearchParams({ source: source.value, generation: String(generation) })
      if (source.value === 'online' && selected?.sha256) {
        query.set('sha256', selected.sha256)
        query.set('channel', 'stable')
      }
      job.value = await props.request<Job>(`/upgrade/${kind.value}?${query}`, source.value === 'local' ? file.value : {})
    } else if (kind.value === 'urdf') {
      const model = await props.request<{ url: string; version: string }>('/updates/urdf' + packagePath, packageBody)
      emit('modelUpdated', model.url)
      installedVersion.value = model.version
      if (!local && selected) release.value = { ...selected, status: 'current', current_version: model.version }
      if (local) release.value = undefined
      message.value = `已安装 URDF ${model.version}。`
    } else {
      const result = await props.request<{ instance: string; version: string }>('/updates/sdk' + packagePath, packageBody)
      sdkRestart.value = { ...result, deadline: Date.now() + 5 * 60 * 1000 }
      message.value = 'SDK 正在安装，服务恢复后会重新打开工作台。'
    }
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '升级任务提交失败。'
  } finally {
    pending.value = false
    schedule()
  }
}

watch([source, kind], () => {
  error.value = ''
  message.value = ''
  file.value = undefined
  draggingFile.value = false
})
watch([() => props.open, kind, source,
  () => deviceTarget.value ? props.telemetry?.generation : undefined,
  () => deviceTarget.value ? props.telemetry?.state : undefined,
  () => deviceTarget.value ? props.telemetry?.firmware_version : undefined], () => {
  ++releaseRequest
  installedVersion.value = undefined
  sdkLocalInstall.value = false
  release.value = undefined
  checking.value = false
  if (props.open && (!deviceTarget.value || props.telemetry?.state === 'connected')) void checkRelease()
}, { immediate: true })
watch(() => [props.open, props.telemetry?.upgrading] as const, ([open, upgrading]) => {
  if (open || upgrading || sdkRestart.value || job.value?.state === 'running') void refresh()
  else clearTimeout(timer)
}, { immediate: true })
onBeforeUnmount(() => {
  mounted = false
  clearTimeout(timer)
})
</script>

<template>
  <div class="diagnostics-body upgrade-body" data-panel-height="padding" tabindex="0" aria-label="产品更新">
    <div data-panel-height>
    <dl class="upgrade-connection">
      <dt>设备连接</dt>
      <dd class="mono">{{ telemetry?.mode === 'demo' ? '演示模式' : telemetry?.port || '未连接' }}</dd>
    </dl>
    <form class="upgrade-form" @submit.prevent="start">
      <div class="upgrade-tabs" aria-label="升级方式">
        <button type="button" :aria-pressed="source === 'online'" :disabled="busy" @click="source = 'online'">在线升级</button>
        <button type="button" :aria-pressed="source === 'local'" :disabled="busy" @click="source = 'local'">本地升级</button>
      </div>
      <label class="upgrade-field">
        <span>升级对象</span>
        <select v-model="kind" :disabled="busy">
          <option value="esp32">{{ labels.esp32 }}</option>
          <option value="urdf">{{ labels.urdf }}</option>
          <option value="sdk">{{ labels.sdk }}</option>
        </select>
      </label>
      <dl class="upgrade-release-detail" aria-label="版本信息">
        <dt>当前版本</dt>
        <dd><span class="mono">{{ currentVersion || '—' }}</span><span v-if="sameVersion">（已是最新版本）</span></dd>
        <template v-if="!sameVersion">
          <dt>最新版本</dt><dd class="mono">{{ release?.version || (checking ? '查询中…' : '—') }}</dd>
        </template>
      </dl>
      <div v-if="source === 'local'" class="upgrade-field">
        <span>{{ localPackage.label }}</span>
        <button class="upgrade-file" type="button" :class="{ 'is-dragging': draggingFile }"
          :disabled="busy" @click="fileInput?.click()"
          @dragover.prevent="dragOver" @dragleave="draggingFile = false" @drop.prevent="dropFile">
          <Upload :size="16" aria-hidden="true" />
          <span :class="{ mono: file }">{{ file?.name || (deviceTarget ? '拖入或选择固件' : '拖入或选择安装包') }}</span>
        </button>
        <input ref="fileInput" hidden type="file" :accept="localPackage.extension" @change="chooseFile" />
        <p v-if="kind === 'sdk' && !sdkLocalInstall" class="notice">请在运行 SDK 的电脑上打开本工作台以安装。</p>
      </div>
      <template v-else>
        <div class="upgrade-release">
          <button class="button quiet" type="button" :disabled="busy || checking" @click="checkRelease">检查在线版本</button>
          <a v-if="kind === 'urdf'" class="button quiet" href="/api/model/download" download>下载 URDF</a>
          <span v-if="release?.status === 'unpublished'">暂无可用版本</span>
          <span v-else-if="release?.status === 'unsupported' && (!deviceTarget || telemetry?.state === 'connected')">{{ release.message || '当前目标暂不支持在线升级' }}</span>
        </div>
        <dl v-if="release?.status === 'available' && (targetLabel || release.size != null)" class="upgrade-release-detail">
          <dt v-if="targetLabel">发布目标</dt><dd v-if="targetLabel">{{ targetLabel }}</dd>
          <dt v-if="release.size != null">下载大小</dt><dd v-if="release.size != null" class="mono">{{ sizeText(release.size) }}</dd>
        </dl>
        <section v-if="release?.status === 'available' && release.version" class="upgrade-notes" aria-label="更新日志">
          <h3>更新日志</h3>
          <p>{{ release.release_notes || '暂无此版本的更新说明。' }}</p>
        </section>
        <p v-if="release?.status === 'available' && release.message" class="notice">{{ release.message }}</p>
        <p v-if="release?.status === 'available' && release.local_control === false && kind === 'sdk'" class="notice">请在运行 SDK 的电脑上打开本工作台以安装。</p>
      </template>
      <p v-if="deviceTarget && telemetry?.state !== 'connected' && !busy" class="notice">请先连接设备。</p>
      <p v-else-if="deviceTarget && telemetry?.state === 'connected' && needsOta && !telemetry.app_ota_supported && release?.status !== 'unsupported' && release?.status !== 'current'" class="notice">
        {{ source === 'online' ? '当前固件不支持在线升级' : '当前固件不支持此升级方式' }}
      </p>
      <p v-if="error" class="notice error" role="alert">{{ error }}</p>
      <p v-if="message" class="notice" role="status">{{ message }}</p>
      <button v-if="source === 'local' || release?.status !== 'current'" class="button primary" type="submit" :disabled="!canStart">{{ pending ? '正在处理' : '开始升级' }}</button>
    </form>
    <section v-if="job && deviceTarget" class="upgrade-job" aria-label="升级进度" aria-live="polite">
      <div><strong>{{ job.phase }}</strong><span class="mono">{{ job.progress }}%</span></div>
      <progress :value="job.progress" max="100" aria-label="固件升级进度" />
      <p v-if="job.demo">本次为演示升级。</p>
      <p v-if="job.error" class="notice error" role="alert">{{ job.error }}</p>
    </section>
    </div>
  </div>
</template>
