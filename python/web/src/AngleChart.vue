<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { sideNames, type Sample, type Side } from './types'

const props = defineProps<{ samples: Sample[], side: Side, joint: number, seconds: number }>()
const canvas = ref<HTMLCanvasElement>()
let resize: ResizeObserver | undefined
let visibility: IntersectionObserver | undefined
let visible = true
let animation = 0

function draw() {
  animation = 0
  const element = canvas.value
  const context = element?.getContext('2d')
  if (!element || !context) return
  const width = element.clientWidth
  const height = element.clientHeight
  if (!width || !height) return
  const scale = Math.min(window.devicePixelRatio || 1, 2)
  if (element.width !== Math.round(width * scale) || element.height !== Math.round(height * scale)) {
    element.width = Math.round(width * scale)
    element.height = Math.round(height * scale)
  }
  context.setTransform(scale, 0, 0, scale, 0, 0)
  context.clearRect(0, 0, width, height)

  const end = props.samples.at(-1)?.time ?? 0
  const start = end - props.seconds * 1000
  const samples = props.samples
  const axis = props.joint - 1
  let first = samples.length
  let lowest = Infinity, highest = -Infinity
  while (first > 0 && samples[first - 1].time >= start) {
    const angle = samples[--first].angles[axis]
    if (angle !== null) {
      lowest = Math.min(lowest, angle)
      highest = Math.max(highest, angle)
    }
  }
  const lower = Number.isFinite(lowest) ? Math.floor(lowest / 5) * 5 - 5 : -30
  const upper = Number.isFinite(highest) ? Math.ceil(highest / 5) * 5 + 5 : 30
  const left = 36, right = 18, top = 9, bottom = height - 18
  const x = (time: number) => left + (time - start) / (end - start) * (width - left - right)
  const y = (angle: number) => top + (upper - angle) / (upper - lower) * (bottom - top)
  context.font = '10px Geist Mono, monospace'
  context.textBaseline = 'middle'
  context.textAlign = 'right'
  context.fillStyle = '#c5daf1'
  context.strokeStyle = 'rgba(188, 218, 248, 0.28)'
  context.lineWidth = 1
  for (const angle of [upper, (upper + lower) / 2, lower]) {
    const row = y(angle)
    context.fillText(angle + '°', left - 5, row)
    context.beginPath()
    context.moveTo(left, row)
    context.lineTo(width - right, row)
    context.stroke()
  }
  context.textAlign = 'center'
  for (const fraction of [0, 0.5, 1]) {
    const column = x(start + fraction * (end - start))
    context.beginPath()
    context.moveTo(column, top)
    context.lineTo(column, bottom)
    context.stroke()
    context.fillText(fraction === 1 ? '0s' : '−' + (1 - fraction) * props.seconds + 's', column, height - 7)
  }
  const signal = props.side === 'left' ? '#b6dfef' : '#a8cffa'
  context.strokeStyle = signal
  context.lineWidth = 1.6
  context.beginPath()
  let previous: number | null = null
  let previousTime = 0
  let column = -1, bucketMin = 0, bucketMax = 0
  // A screen pixel can represent many device samples. Keep both extrema and the final value.
  function finishColumn() {
    if (column >= 0 && previous !== null) {
      if (bucketMin !== bucketMax) {
        context!.lineTo(column, y(bucketMin))
        context!.lineTo(column, y(bucketMax))
      }
      context!.lineTo(column, y(previous))
    }
  }
  for (let i = first; i < samples.length; i++) {
    const sample = samples[i]
    const angle = sample.angles[axis]
    const nextColumn = Math.round(x(sample.time))
    const gap = previous === null || angle === null || sample.discontinuity ||
      Math.abs(angle - previous) > 180 || sample.time - previousTime > 250
    if (gap || nextColumn !== column) {
      finishColumn()
      column = -1
    }
    if (angle !== null) {
      if (column < 0) {
        column = nextColumn
        bucketMin = bucketMax = angle
        if (gap) context.moveTo(column, y(angle))
        else context.lineTo(column, y(angle))
      } else {
        bucketMin = Math.min(bucketMin, angle)
        bucketMax = Math.max(bucketMax, angle)
      }
    }
    previous = angle
    previousTime = sample.time
  }
  finishColumn()
  context.stroke()
  if (previous !== null) {
    context.fillStyle = signal
    context.beginPath()
    context.arc(x(previousTime), y(previous), 2.5, 0, 2 * Math.PI)
    context.fill()
  }
}

function schedule() {
  if (visible && !animation) animation = requestAnimationFrame(draw)
}

watch(() => [props.samples, props.side, props.joint, props.seconds], schedule)
onMounted(() => {
  if (!canvas.value) return
  resize = new ResizeObserver(schedule)
  resize.observe(canvas.value)
  visibility = new IntersectionObserver(entries => {
    visible = entries[0]?.isIntersecting ?? false
    schedule()
  })
  visibility.observe(canvas.value)
  schedule()
})
onBeforeUnmount(() => {
  resize?.disconnect()
  visibility?.disconnect()
  cancelAnimationFrame(animation)
})
</script>

<template><canvas ref="canvas" class="angle-canvas" role="img" :aria-label="sideNames[side] + ' J' + joint + ' 最近 ' + seconds + ' 秒角度曲线'"></canvas></template>
