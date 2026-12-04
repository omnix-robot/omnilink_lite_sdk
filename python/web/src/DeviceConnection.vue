<script setup lang="ts">
import { RefreshCw } from '@lucide/vue'
import { ref } from 'vue'

defineProps<{
  ports: string[]
  busy: boolean
  manual?: boolean
  demo: boolean
  message: string
  error: string
}>()
const port = defineModel<string>('port', { required: true })
const emit = defineEmits<{ refresh: []; connect: [port: string] }>()
const showManual = ref(false)
</script>

<template>
  <div v-if="!manual && ports.length" class="field">
    <div class="field-row serial-heading">
      <span id="available-ports">串口</span>
      <button type="button" class="icon-button" title="刷新串口" aria-label="刷新串口" :disabled="busy"
        @click="emit('refresh')"><RefreshCw :size="16" /></button>
    </div>
    <div class="serial-choices" role="group" aria-labelledby="available-ports">
      <button v-for="choice in ports" :key="choice" type="button" class="button quiet mono"
        :disabled="busy" @click="emit('connect', choice)">{{ choice }}</button>
      <button v-if="!showManual" type="button" class="button quiet" :disabled="busy"
        @click="showManual = true">手动输入</button>
    </div>
  </div>
  <form v-if="manual || showManual || !ports.length" class="field device-options-form"
    @submit.prevent="port.trim() && !busy && emit('connect', port)">
    <label for="serial-port">串口</label>
    <div class="field-row">
      <input id="serial-port" v-model="port" :placeholder="demo ? 'DEMO' : '手动输入串口'"
        :disabled="busy" />
      <button v-if="manual || !ports.length" type="button" class="icon-button" title="刷新串口" aria-label="刷新串口" :disabled="busy"
        @click="emit('refresh')"><RefreshCw :size="16" /></button>
    </div>
    <p v-if="!ports.length && !busy">未自动发现 OmniLink Lite，可手动输入串口。</p>
    <div class="dialog-actions">
      <button class="button primary" :disabled="!port.trim() || busy">连接设备</button>
    </div>
  </form>
  <p v-if="message" class="notice success" role="status">{{ message }}</p>
  <p v-if="error" class="notice error" role="alert">{{ error }}</p>
</template>
