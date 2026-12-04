<script setup lang="ts">
import type { ResizeEdge } from './panelLayout'

defineProps<{ label: string }>()
const emit = defineEmits<{
  resize: [event: PointerEvent, edge: ResizeEdge]
  step: [edge: ResizeEdge, x: number, y: number]
}>()

const handles: { name: string; edge: ResizeEdge }[] = [
  { name: 'n', edge: { x: 0, y: -1 } },
  { name: 's', edge: { x: 0, y: 1 } },
  { name: 'w', edge: { x: -1, y: 0 } },
  { name: 'e', edge: { x: 1, y: 0 } },
  { name: 'nw', edge: { x: -1, y: -1 } },
  { name: 'ne', edge: { x: 1, y: -1 } },
  { name: 'sw', edge: { x: -1, y: 1 } },
  { name: 'se', edge: { x: 1, y: 1 } },
]

function nudge(event: KeyboardEvent, edge: ResizeEdge) {
  const distance = event.shiftKey ? 32 : 12
  const x = event.key === 'ArrowLeft' ? -distance : event.key === 'ArrowRight' ? distance : 0
  const y = event.key === 'ArrowUp' ? -distance : event.key === 'ArrowDown' ? distance : 0
  if (!x && !y) return
  event.preventDefault()
  emit('step', edge, x, y)
}
</script>

<template>
  <component
    :is="handle.name === 'se' ? 'button' : 'span'"
    v-for="handle in handles"
    :key="handle.name"
    class="panel-resize-handle"
    :data-edge="handle.name"
    :type="handle.name === 'se' ? 'button' : undefined"
    :aria-label="handle.name === 'se' ? label : undefined"
    :aria-hidden="handle.name === 'se' ? undefined : true"
    @pointerdown.stop="emit('resize', $event, handle.edge)"
    @keydown="nudge($event, handle.edge)"
  />
</template>
