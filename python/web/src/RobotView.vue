<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Layers3, ScanLine, RotateCcw } from '@lucide/vue'
import * as THREE from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import URDFLoader, { type URDFRobot } from 'urdf-loader'
import { createRobotDisplay } from './robotDisplay'
import { PoseBuffer } from './poseBuffer'
import { sides, type Side, type Telemetry } from './types'

const props = defineProps<{
  modelUrl: string
  arms?: Telemetry['arms']
  dark: boolean
  live: boolean
  connected: boolean
  zeroReference: boolean
  compact: boolean
  selected: readonly number[]
  side: Side
  generation?: number
}>()
const emit = defineEmits<{ selectionClear: [] }>()
const surface = ref<HTMLElement>()
const ready = ref(false)
const error = ref('')
const view = ref<'iso' | 'front' | 'top'>('iso')
let observer: ResizeObserver | undefined
let renderer: THREE.WebGLRenderer | undefined
let controls: OrbitControls | undefined
let scene: THREE.Scene | undefined
let camera: THREE.PerspectiveCamera | undefined
let robot: URDFRobot | undefined
let grid: THREE.GridHelper | undefined
let display: ReturnType<typeof createRobotDisplay> | undefined
let needsRender = true
let needsInitialFrame = true
let fitPose = true
let disposed = false
let frameDistance = 1
let baseDistance = 1
let visibleAspect = 1
const target = new THREE.Vector3()
const rendererSize = new THREE.Vector2()
const inverseCamera = new THREE.Quaternion()
const corner = new THREE.Vector3()
const visualMeshes: THREE.Mesh[] = []
const raycaster = new THREE.Raycaster()
const pointer = new THREE.Vector2()
let pointerStart: { id: number; x: number; y: number; moved: boolean; fit: boolean } | undefined
const highlights: Record<Side, THREE.Color> = {
  left: new THREE.Color('#4b81ce'), right: new THREE.Color('#6e69c6'),
}
const bodyColor = new THREE.Color('#525861')
const jointMaterials = new Map<string, THREE.MeshStandardMaterial[]>()
const motionReduced = matchMedia('(prefers-reduced-motion: reduce)')
const jointAngles = new Map<string, number>()
const poseBuffer = new PoseBuffer()
const renderIntervalMs = 1000 / 60
let nextRenderMs = 0

function renderAt60Hz(time: number) {
  if (time + 0.5 < nextRenderMs) return
  nextRenderMs = Math.max(nextRenderMs + renderIntervalMs, time + renderIntervalMs / 2)
  renderFrame()
}

function updateDisplay() {
  const mode = props.zeroReference ? 'calibrating' : props.connected ? 'connected' : 'waiting'
  const masks = sides.map(side => props.connected ? props.arms?.[side].valid_mask ?? 0 : 0)
  if (display?.update(mode, masks)) needsRender = true
}

function startPointer(event: PointerEvent) {
  if (event.button !== 0 || !event.isPrimary) return
  pointerStart = { id: event.pointerId, x: event.clientX, y: event.clientY, moved: false, fit: fitPose }
}

function movePointer(event: PointerEvent) {
  if (pointerStart?.id !== event.pointerId) return
  if (Math.hypot(event.clientX - pointerStart.x, event.clientY - pointerStart.y) > 5) pointerStart.moved = true
}

function endPointer(event: PointerEvent) {
  if (pointerStart?.id !== event.pointerId) return
  movePointer(event)
  const { moved, fit } = pointerStart
  pointerStart = undefined
  if (!moved) fitPose = fit
  if (moved || !props.selected.length || !camera || !robot || !surface.value) return
  const bounds = surface.value.getBoundingClientRect()
  pointer.set((event.clientX - bounds.left) / bounds.width * 2 - 1, 1 - (event.clientY - bounds.top) / bounds.height * 2)
  camera.updateMatrixWorld()
  robot.updateMatrixWorld(true)
  raycaster.setFromCamera(pointer, camera)
  if (!raycaster.intersectObjects(visualMeshes, false).length) emit('selectionClear')
}

function drawJoint(name: string, angle: number) {
  const wrapped = THREE.MathUtils.euclideanModulo(angle + Math.PI, 2 * Math.PI) - Math.PI
  if (jointAngles.get(name) === wrapped) return
  jointAngles.set(name, wrapped)
  if (robot?.setJointValue(name, wrapped)) needsRender = true
}

function drawPose(from: Telemetry['arms'], to = from, progress = 0) {
  for (const side of sides) {
    for (let index = 0; index < 7; index++) {
      const angle = from[side].angles[index]
      if (angle == null || !Number.isFinite(angle)) continue
      const next = to[side].angles[index]
      let value = angle
      if (progress > 0 && next != null && Number.isFinite(next) && next !== angle) {
        const delta = THREE.MathUtils.euclideanModulo(next - angle + 180, 360) - 180
        value += delta * progress
      }
      drawJoint(side + '_joint_' + (index + 1), THREE.MathUtils.degToRad(value))
    }
  }
}

function syncPose(immediate = false) {
  const { arms, zeroReference, connected, live } = props
  if (immediate || motionReduced.matches || !connected || !live || zeroReference) poseBuffer.clear()
  if (!robot || !arms || !connected || !live || zeroReference) return
  if (immediate || motionReduced.matches) drawPose(arms)
  if (!motionReduced.matches) poseBuffer.push(arms, performance.now())
}

function applyTheme() {
  needsRender = true
  for (const [name, materials] of jointMaterials) {
    const side = name.startsWith('left') ? 'left' : 'right'
    const selected = props.selected.some(axis => name === props.side + '_link_' + axis)
    const color = selected ? highlights[side] : bodyColor
    materials.forEach(material => material.color.copy(color))
  }
  if (grid) {
    const materials = Array.isArray(grid.material) ? grid.material : [grid.material]
    materials.forEach(material => {
      material.transparent = true
      material.opacity = props.dark ? 0.37 : 0.48
    })
  }
}

function resetPose() {
  jointAngles.clear()
  poseBuffer.clear()
  if (!robot) return
  needsRender = true
  for (const side of sides) {
    for (let axis = 1; axis <= 7; axis++) robot.setJointValue(side + '_joint_' + axis, 0)
  }
}

function setView(next: typeof view.value) {
  view.value = next
  if (!camera || !controls) return
  fitPose = true
  const directions = {
    front: new THREE.Vector3(0, 0.03, 1),
    iso: new THREE.Vector3(0.76, 0.45, 1.4),
    top: new THREE.Vector3(0.07, 1, 0.12),
  }
  const direction = directions[next]
  camera.position.copy(target).addScaledVector(direction.normalize(), frameDistance)
  controls.target.copy(target)
  controls.update()
  if (props.compact) keepPoseInView(true)
}

function keepPoseInView(refit = false) {
  if (!fitPose || !robot || !camera || !controls) return
  const verticalFov = Math.tan(THREE.MathUtils.degToRad(camera.fov / 2))
  const vertical = verticalFov
  const horizontal = verticalFov * visibleAspect
  const focus = controls.target
  const currentDistance = camera.position.distanceTo(focus)
  let distance = refit ? controls.minDistance : currentDistance
  inverseCamera.copy(camera.quaternion).invert()
  robot.updateMatrixWorld(true)
  for (const mesh of visualMeshes) {
    const bounds = mesh.geometry.boundingBox
    if (!bounds) continue
    for (let i = 0; i < 8; i++) {
      corner.set(
        i & 1 ? bounds.max.x : bounds.min.x,
        i & 2 ? bounds.max.y : bounds.min.y,
        i & 4 ? bounds.max.z : bounds.min.z,
      ).applyMatrix4(mesh.matrixWorld).sub(focus).applyQuaternion(inverseCamera)
      distance = Math.max(distance, corner.z + Math.max(
        Math.abs(corner.x) / (horizontal * 0.94),
        Math.abs(corner.y) / (vertical * 0.96),
      ))
    }
  }
  if (refit || distance > currentDistance) {
    camera.position.sub(focus).setLength(distance).add(focus)
    controls.update()
  }
}

function fitCamera() {
  if (!renderer || !camera || !surface.value) return
  const { clientWidth: width, clientHeight: height } = surface.value
  if (!width || !height) return
  visibleAspect = width / height
  camera.aspect = visibleAspect
  camera.updateProjectionMatrix()
  renderer.getSize(rendererSize)
  if (rendererSize.x !== width || rendererSize.y !== height) renderer.setSize(width, height, false)
  needsRender = true
  if (robot) {
    const aspectScale = Math.max(1, 1.40 / visibleAspect)
    const previousDistance = frameDistance
    frameDistance = baseDistance * aspectScale
    if (controls) {
      controls.minDistance = frameDistance * 0.32
      controls.maxDistance = frameDistance * 3.5
      if (!needsInitialFrame && previousDistance !== frameDistance) {
        camera.position.sub(controls.target).multiplyScalar(frameDistance / previousDistance).add(controls.target)
      }
    }
    if (needsInitialFrame) {
      needsInitialFrame = false
      setView(view.value)
    } else if (props.compact && fitPose) {
      keepPoseInView(true)
    }
  }
}

function renderFrame() {
  const pose = poseBuffer.sample(performance.now())
  if (pose) drawPose(pose.from, pose.to, pose.progress)
  controls?.update()
  if (!needsRender || !renderer || !scene || !camera) return
  keepPoseInView()
  renderer.render(scene, camera)
  needsRender = false
}

watch(
  () => [props.arms, props.connected, props.live, props.generation, props.zeroReference] as const,
  ([arms, connected, live, generation, zeroReference], [, wasConnected, wasLive, oldGeneration, wasZeroReference]) => {
    if (generation !== oldGeneration || (zeroReference && !wasZeroReference)) resetPose()
    const referenceChanged = sides.some(side => arms?.[side].reference_changed)
    syncPose(referenceChanged || (connected && !wasConnected) || (live && !wasLive) ||
      generation !== oldGeneration || zeroReference !== wasZeroReference)
    updateDisplay()
  },
)
watch(() => [props.dark, props.side, props.selected, props.zeroReference], applyTheme)

function disposeModel(model: THREE.Object3D) {
  model.traverse(node => {
    if (node instanceof THREE.Mesh) {
      node.geometry.dispose()
      const materials = Array.isArray(node.material) ? node.material : [node.material]
      materials.forEach(material => material.dispose())
    }
  })
}

onMounted(async () => {
  if (!surface.value) return
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true })
  } catch {
    error.value = '当前浏览器无法启用 WebGL 2'
    return
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.65))
  renderer.setClearColor(0x000000, 0)
  renderer.toneMapping = THREE.ACESFilmicToneMapping
  renderer.outputColorSpace = THREE.SRGBColorSpace
  renderer.domElement.setAttribute('aria-label', 'OmniLink Lite 双臂三维模型')
  surface.value.append(renderer.domElement)

  scene = new THREE.Scene()
  camera = new THREE.PerspectiveCamera(36, 1, 0.01, 20)
  controls = new OrbitControls(camera, renderer.domElement)
  controls.addEventListener('change', () => { needsRender = true })
  controls.addEventListener('start', () => { fitPose = false })
  controls.enableDamping = true
  controls.enablePan = true
  controls.minPolarAngle = 0.05
  controls.maxPolarAngle = Math.PI * 0.51
  scene.add(new THREE.HemisphereLight('#ffffff', '#858585', 2.3))
  const key = new THREE.DirectionalLight('#ffffff', 2.7)
  key.position.set(2, 3, 4)
  const fill = new THREE.DirectionalLight('#eeeeee', 1.6)
  fill.position.set(-3, 1, -3)
  scene.add(key, fill)

  observer = new ResizeObserver(fitCamera)
  observer.observe(surface.value)
  fitCamera()

  const manager = new THREE.LoadingManager()
  let meshFailure = false
  manager.onError = () => { meshFailure = true }
  const meshes = new Promise<void>(resolve => { manager.onLoad = resolve })
  try {
    const modelRoot = props.modelUrl.slice(0, props.modelUrl.lastIndexOf('/'))
    const loader = new URDFLoader(manager)
    loader.packages = { omnix_assembly_description: modelRoot }
    const model = await loader.loadAsync(props.modelUrl)
    await meshes
    if (disposed) { disposeModel(model); return }
    if (meshFailure) { disposeModel(model); throw new Error('mesh') }
    robot = model
    robot.rotation.x = -Math.PI / 2
    const bounds = new THREE.Box3().setFromObject(robot)
    const size = bounds.getSize(new THREE.Vector3())
    bounds.getCenter(target)
    baseDistance = Math.max(size.y * 1.83, size.x * 1.9)
    const floor = bounds.min.y - 0.006
    grid = new THREE.GridHelper(Math.max(size.x, size.y) * 4, 32, '#93969b', '#aeb1b7')
    grid.position.y = floor
    scene.add(grid)
    for (const [joint, link] of Object.entries(robot.links)) {
      const materials: THREE.MeshStandardMaterial[] = []
      link.children.filter(node => node.type === 'URDFVisual').forEach(visual => {
        visual.traverse(node => {
          if (node instanceof THREE.Mesh) {
            visualMeshes.push(node)
            const previous = node.material
            const material = new THREE.MeshStandardMaterial({
              color: bodyColor, roughness: 0.54, metalness: 0.22,
            })
            node.material = material
            if (previous instanceof THREE.Material) previous.dispose()
            materials.push(material)
          }
        })
      })
      jointMaterials.set(joint, materials)
    }
    display = createRobotDisplay()
    robot.links.base_link.add(display.mesh)
    visualMeshes.push(display.mesh)
    updateDisplay()
    scene.add(robot)
    applyTheme()
    syncPose(true)
    fitCamera()
    renderFrame()
    renderer.setAnimationLoop(renderAt60Hz)
    ready.value = true
  } catch {
    if (!disposed) error.value = '模型加载失败，请刷新页面重试'
  }
})

onBeforeUnmount(() => {
  disposed = true
  renderer?.setAnimationLoop(null)
  observer?.disconnect()
  controls?.dispose()
  if (robot) disposeModel(robot)
  display?.texture.dispose()
  if (grid) grid.dispose()
  renderer?.dispose()
})
</script>

<template>
  <div class="robot-view" :data-ready="ready">
    <div ref="surface" class="robot-surface" @pointerdown.capture="startPointer" @pointermove="movePointer" @pointerup="endPointer"
      @pointercancel="pointerStart = undefined"></div>
    <div v-if="!ready" class="model-placeholder">
      <img src="/omnilink-lite.webp" alt="" />
      <p>{{ error || '正在加载双臂模型…' }}</p>
    </div>
    <div v-if="ready" class="view-controls">
      <button class="icon-button" type="button" title="正视图" aria-label="正视图" :aria-pressed="view === 'front'" @click="setView('front')"><ScanLine :size="17" /></button>
      <button class="icon-button" type="button" title="俯视图" aria-label="俯视图" :aria-pressed="view === 'top'" @click="setView('top')"><Layers3 :size="16" /></button>
      <button class="icon-button" type="button" title="复位视角" aria-label="复位视角" :aria-pressed="view === 'iso'" @click="setView('iso')"><RotateCcw :size="16" /></button>
    </div>
  </div>
</template>
