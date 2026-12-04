<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { Palette } from '@lucide/vue'
import type { Appearance } from './palette'

const props = defineProps<{ defaultColor: string }>()
const color = defineModel<string>({ required: true })
const appearance = defineModel<Appearance>('appearance', { required: true })
const open = ref(false)
const picker = ref<HTMLElement>()
const trigger = ref<HTMLButtonElement>()
const appearances = [
  { value: 'system', label: '跟随系统' },
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
] as const
const presets = [
  { label: '默认蓝', color: props.defaultColor },
  { label: '天蓝', color: '#4292cb' },
  { label: '深蓝', color: '#234d82' },
  { label: '青蓝', color: '#2b7e96' },
]

function closeOutside(event: Event) {
  if (open.value && picker.value && !event.composedPath().includes(picker.value)) open.value = false
}

function closeOnEscape(event: KeyboardEvent) {
  if (!open.value) return
  event.stopPropagation()
  open.value = false
  trigger.value?.focus()
}

onMounted(() => {
  document.addEventListener('pointerdown', closeOutside)
  document.addEventListener('focusin', closeOutside)
})

onUnmounted(() => {
  document.removeEventListener('pointerdown', closeOutside)
  document.removeEventListener('focusin', closeOutside)
})
</script>

<template>
  <div ref="picker" class="palette-picker" @keydown.esc="closeOnEscape">
    <button ref="trigger" type="button" class="icon-button palette-trigger" title="界面配色"
      aria-label="界面配色" :aria-expanded="open" aria-controls="workbench-palette" @click="open = !open">
      <Palette :size="17" aria-hidden="true" />
    </button>
    <div v-show="open" id="workbench-palette" class="palette-panel" role="group" aria-label="界面配色">
      <div class="palette-appearance" role="group" aria-label="外观">
        <button v-for="option in appearances" :key="option.value" type="button" class="button"
          :aria-pressed="appearance === option.value" @click="appearance = option.value">{{ option.label }}</button>
      </div>
      <div class="palette-presets">
        <button v-for="preset in presets" :key="preset.color" type="button" class="button palette-preset"
          :aria-pressed="color === preset.color" @click="color = preset.color">
          <span class="palette-swatch" :style="{ backgroundColor: preset.color }" aria-hidden="true"></span>
          {{ preset.label }}
        </button>
      </div>
      <label class="palette-custom">
        <span>自定义颜色</span>
        <span class="mono palette-value" aria-hidden="true">{{ color.toUpperCase() }}</span>
        <input v-model="color" type="color" />
      </label>
    </div>
  </div>
</template>

<style scoped>
.palette-picker { position: relative; }

.view-actions .palette-trigger[aria-expanded="true"] {
  color: var(--accent);
  background: var(--accent-bg);
}

.palette-panel {
  position: absolute;
  top: calc(100% + 9px);
  right: 0;
  width: min(248px, calc(100vw - 28px));
  padding: 10px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--panel);
  box-shadow: var(--float-shadow);
}

.palette-presets { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }
.palette-appearance { display: grid; grid-template-columns: 1.4fr 1fr 1fr; gap: 4px; margin-bottom: 9px; }
.palette-appearance .button { padding-inline: 5px; border-radius: 8px; }
.palette-preset { justify-content: flex-start; padding-inline: 7px; border-radius: 8px; }
.palette-panel .button[aria-pressed="true"] { border-color: var(--accent); color: var(--accent); background: var(--accent-bg); }
.palette-swatch { width: 12px; height: 12px; border-radius: 50%; flex: none; }

.palette-custom {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 9px;
  padding: 8px 2px 0;
  border-top: 1px solid var(--line);
  font-size: 12px;
  cursor: pointer;
}

.palette-value { margin-left: auto; color: var(--muted); }

.palette-custom input {
  width: 38px;
  height: 30px;
  padding: 3px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--button-base);
  cursor: pointer;
}
</style>
