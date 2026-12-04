<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import parts from './startup-logo.json'

const props = defineProps<{ playing: boolean }>()
const emit = defineEmits<{ finish: [] }>()
const letters = ['O', 'M', 'N', 'I', 'dash', 'X'] as const
const skip = ref<HTMLButtonElement>()
let timeout: number | undefined

onMounted(() => {
  if (!props.playing) return
  skip.value?.focus({ preventScroll: true })
  timeout = window.setTimeout(() => { if (props.playing) emit('finish') }, 2700)
})
onBeforeUnmount(() => clearTimeout(timeout))
</script>

<template>
  <main class="startup-intro" :class="{ playing }" aria-label="OmniLink Lite"
    @keydown.esc="playing && emit('finish')">
    <div class="startup-stage">
      <div class="startup-mark" aria-hidden="true">
      <svg viewBox="0 0 3898 2005" fill="currentColor">
        <defs>
          <clipPath id="startup-top"><rect class="startup-reveal top" x="1760" y="0" width="1560" height="700" /></clipPath>
          <clipPath id="startup-bottom"><rect class="startup-reveal bottom" x="410" y="1400" width="1580" height="620" /></clipPath>
        </defs>
        <g clip-path="url(#startup-top)">
          <path :d="parts.swoosh_top.d" :transform="`translate(${parts.swoosh_top.tx} ${parts.swoosh_top.ty})`" />
        </g>
        <g clip-path="url(#startup-bottom)">
          <path :d="parts.swoosh_bottom.d" :transform="`translate(${parts.swoosh_bottom.tx} ${parts.swoosh_bottom.ty})`" />
        </g>
        <g v-for="(letter, index) in letters" :key="letter" class="startup-letter"
          :style="{ animationDelay: 650 + 60 * index + 'ms' }">
          <path :d="parts[letter].d" :transform="`translate(${parts[letter].tx} ${parts[letter].ty})`" />
        </g>
      </svg>
      <div class="startup-name">OmniLink <span>Lite</span></div>
      <div class="startup-line"></div>
      </div>
      <div class="startup-controls" :inert="playing">
        <div class="startup-controls-inner"><slot /></div>
      </div>
    </div>
    <button v-if="playing" ref="skip" class="startup-skip" type="button" @click="emit('finish')">跳过动画</button>
  </main>
</template>

<style scoped>
.startup-intro {
  position: relative;
  display: flex;
  min-height: 100dvh;
  height: auto;
  padding: 24px 16px;
  isolation: isolate;
  background: var(--stage-background);
  color: var(--text);
  --ease-out: cubic-bezier(.22, .61, .36, 1);
  transition: color 440ms var(--ease-out);
}

.startup-intro::before {
  position: absolute;
  z-index: -1;
  inset: 0;
  content: '';
  background: #000;
  opacity: 0;
  transition: opacity 440ms var(--ease-out);
}

.startup-intro.playing { color: #fff; }
.startup-intro.playing::before { opacity: 1; }

.startup-stage {
  display: grid;
  grid-template-rows: auto 1fr;
  width: min(100%, 448px);
  margin: auto;
  transition: grid-template-rows 540ms var(--ease-out);
}
.playing .startup-stage { grid-template-rows: auto 0fr; }
.startup-mark {
  width: min(188px, 57vw);
  margin-inline: auto;
  text-align: center;
  transition: width 540ms var(--ease-out);
}
.playing .startup-mark { width: min(300px, 73vw); }
.startup-controls { min-height: 0; }
.playing .startup-controls { overflow: hidden; }
.startup-controls-inner {
  padding-top: 24px;
  opacity: 1;
  transform: translateY(0);
  transition: opacity 330ms var(--ease-out) 130ms, transform 450ms var(--ease-out) 70ms;
}
.playing .startup-controls-inner { opacity: 0; transform: translateY(16px); transition: none; }

.startup-mark svg { display: block; width: 100%; height: auto; overflow: visible; }
.startup-reveal {
  transform-box: fill-box;
}
.playing .startup-reveal { animation: intro-reveal 700ms var(--ease-out) 200ms both; }
.startup-reveal.top { transform-origin: left center; }
.startup-reveal.bottom { transform-origin: right center; }
.playing .startup-letter { animation: intro-letter 500ms var(--ease-out) both; }
.startup-name {
  margin-top: 13px;
  font-size: clamp(17px, 4vw, 22px);
  font-weight: 650;
}
.playing .startup-name { animation: intro-name 400ms var(--ease-out) 1250ms both; }
.startup-name span { font-weight: 500; color: var(--muted); }
.playing .startup-name span { color: #a0a4a9; }
.startup-line {
  width: 40px;
  height: 3px;
  margin: 13px auto 0;
  border-radius: 2px;
  background: var(--nav-active);
}
.playing .startup-line {
  background: #ff6a13;
  animation: intro-reveal 400ms var(--ease-out) 1350ms both;
}
.startup-skip {
  position: absolute;
  right: max(20px, env(safe-area-inset-right));
  bottom: max(19px, env(safe-area-inset-bottom));
  padding: 8px 11px;
  border: 1px solid transparent;
  border-radius: 4px;
  background: transparent;
  color: #aeb3b9;
  font-size: 12px;
}
.startup-skip:hover, .startup-skip:focus-visible {
  border-color: #65686d;
  outline: none;
  color: #fff;
}

@keyframes intro-reveal { from { transform: scaleX(0); } to { transform: scaleX(1); } }
@keyframes intro-letter {
  from { opacity: 0; transform: translateY(160px); }
  to { opacity: 1; transform: translateY(0); }
}
@keyframes intro-name {
  from { opacity: 0; transform: translateY(8px); }
  to { opacity: 1; transform: translateY(0); }
}

@media (prefers-reduced-motion: reduce) {
  .startup-intro, .startup-intro::before, .startup-stage, .startup-mark, .startup-controls-inner { transition: none; }
}
</style>
