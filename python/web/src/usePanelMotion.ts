import { onBeforeUnmount, onMounted, reactive, shallowRef, watch, type Ref } from 'vue'
import { panelResistance, panelsOverlap, placePanel, pushPanel, recoverPanel, reflowPanels, resistedSize, resizePanel, type PanelRect, type Rect, type ResizeEdge } from './panelLayout'

export type WorkbenchPanel = 'charts' | 'diagnostics' | 'upgrade' | 'logs'

interface Point { x: number; y: number }
type Size = Pick<Rect, 'width' | 'height'>
interface WindowBox {
  key: WorkbenchPanel
  slot: HTMLElement
  home: PanelRect
  rect: PanelRect
  fittedSize?: Pick<Rect, 'width' | 'height'>
}

const panelKeys = ['charts', 'diagnostics', 'upgrade', 'logs'] as const
const compressedHeights = { charts: 148, diagnostics: 98, upgrade: 124, logs: 133 }
const compressedWidths = { charts: 250, diagnostics: 240, upgrade: 240, logs: 280 }
const dimensions = { x: 'width', y: 'height' } as const
const defaultDimensions = { x: 'minWidth', y: 'minHeight' } as const
const contentSelector = '[data-panel-height]'

function contentHeights(slot: HTMLElement) {
  const panel = slot.firstElementChild as HTMLElement
  let height = panel.offsetHeight - panel.clientHeight
  let remaining = 0
  for (const element of panel.querySelectorAll<HTMLElement>(contentSelector)) {
    if (element.dataset.panelHeight === 'padding') {
      const style = getComputedStyle(element)
      height += parseFloat(style.paddingTop) + parseFloat(style.paddingBottom)
    } else if (element.dataset.panelHeight === 'log-preview') {
      const rows = element.querySelector<HTMLTableElement>('table')?.rows
      height += rows?.length
        ? rows[0].offsetHeight + (rows[1]?.offsetHeight ?? 0)
        : element.offsetHeight
    } else if (element.dataset.panelHeight === 'remaining-chart') {
      remaining += element.getBoundingClientRect().height
    } else {
      height += element.getBoundingClientRect().height
    }
  }
  return { minimum: Math.ceil(height), full: Math.ceil(height + remaining) }
}

export function usePanelMotion(workbench: Ref<HTMLElement | undefined>, open: Record<WorkbenchPanel, boolean>, singlePanel: Ref<boolean>) {
  const styles = reactive<Partial<Record<WorkbenchPanel, { position: 'fixed'; left: string; top: string; width: string; height: string }>>>({})
  const dragging = shallowRef<WorkbenchPanel>()
  const motion = matchMedia('(prefers-reduced-motion: reduce)')
  const previousBoxes = new Map<WorkbenchPanel, WindowBox>()
  const desktopLayout = new Map<WorkbenchPanel, { size: Size; reference: Size; position: Rect; bounds: Rect }>()
  const preferredSizes = new Map<WorkbenchPanel, Partial<Pick<Rect, 'width' | 'height'>>>()
  let boxes: WindowBox[] = []
  let bounds: Rect = { x: 0, y: 0, width: 0, height: 0 }
  let wasSingle = singlePanel.value
  let stageOrigin: Point = { x: 0, y: 0 }
  let frame = 0
  let lastFrame = 0
  let observer: ResizeObserver | undefined
  let drag: { key: WorkbenchPanel; pointer: number; origin: Point; pointerStart: Point; pointerPosition: Point;
    resize?: { edge: ResizeEdge; width: number; height: number } } | undefined
  let resizeRecovery: { key: WorkbenchPanel; edge: ResizeEdge } | undefined

  function heightLimits(key: WorkbenchPanel, slot: HTMLElement, slotHeight: number) {
    // The overview scrolls when expanded details exceed its default height.
    const contentLimit = key === 'diagnostics' ? slotHeight : bounds.height
    const content = contentHeights(slot)
    const maxHeight = key === 'charts' ? Math.min(bounds.height, content.full) : bounds.height
    const minHeight = Math.min(maxHeight, contentLimit, content.minimum)
    return { minHeight, maxHeight, compressedHeight: Math.min(slotHeight, compressedHeights[key], minHeight * 0.85) }
  }

  function updateContentLimits() {
    for (const { key, slot, home, rect } of boxes) {
      const limits = heightLimits(key, slot, home.height)
      if (limits.minHeight === home.minHeight && limits.maxHeight === home.maxHeight) continue
      const previousMinimum = home.minHeight
      const preferred = preferredSizes.get(key)
      if (!drag && preferred?.height !== undefined && preferred.height <= previousMinimum &&
        limits.minHeight < previousMinimum && Math.abs(rect.height - previousMinimum) < 0.5) {
        rect.height = preferred.height === previousMinimum ? limits.minHeight : Math.max(preferred.height, limits.minHeight)
        preferred.height = rect.height
      }
      Object.assign(home, limits)
      Object.assign(rect, limits)
      if (rect.height > limits.maxHeight) rect.height = limits.maxHeight
    }
    schedule()
  }

  function paint() {
    for (const box of boxes) {
      const { key, rect } = box
      previousBoxes.set(key, box)
      const left = (rect.x + stageOrigin.x).toFixed(2) + 'px'
      const top = (rect.y + stageOrigin.y).toFixed(2) + 'px'
      const width = rect.width.toFixed(2) + 'px'
      const height = rect.height.toFixed(2) + 'px'
      const style = styles[key]
      if (style?.left !== left || style?.top !== top || style?.width !== width || style?.height !== height) {
        styles[key] = { position: 'fixed', left, top, width, height }
      }
    }
  }

  function rememberDesktop(keepSize = false) {
    if (singlePanel.value) return
    for (const box of boxes) {
      const { key, rect } = box
      const saved = desktopLayout.get(key)
      const size = keepSize && saved ? saved.size : {
        width: Math.max(rect.width, recoverySize(box, 'x')),
        height: Math.max(rect.height, recoverySize(box, 'y')),
      }
      const reference = keepSize && saved ? saved.reference : { width: bounds.width, height: bounds.height }
      desktopLayout.set(key, { size, reference, position: { ...rect }, bounds: { ...bounds } })
    }
  }

  function viewportRect(key: WorkbenchPanel, home: PanelRect): PanelRect {
    const saved = desktopLayout.get(key)
    if (!saved) return { ...home, height: Math.min(bounds.height, Math.max(home.height, home.minHeight)) }
    const { size: preferred, reference, position: rect, bounds: before } = saved
    const fitted = { ...home }
    for (const axis of ['x', 'y'] as const) {
      const size = dimensions[axis]
      const leading = Math.max(0, rect[axis] - before[axis])
      const trailing = Math.max(0, before[size] - leading - rect[size])
      const nearEdge = 32
      const originalExtent = reference[size]
      if (originalExtent - preferred[size] <= 2 * nearEdge &&
          leading <= nearEdge && trailing <= nearEdge && bounds[size] > leading + trailing) {
        fitted[axis] = bounds[axis] + leading
        fitted[size] = bounds[size] - leading - trailing
        continue
      }
      fitted[size] = preferred[size] * Math.min(1, bounds[size] / originalExtent)
      const available = bounds[size] - fitted[size]
      const offset = leading <= nearEdge && leading <= trailing ? leading : trailing <= nearEdge ? available - trailing
        : available * leading / (leading + trailing)
      fitted[axis] = bounds[axis] + Math.max(0, Math.min(available, offset))
    }
    return fitted
  }

  function refresh() {
    const stage = workbench.value
    if (!stage) return
    if (singlePanel.value) {
      if (!wasSingle || boxes.length) cancel()
      wasSingle = true
      boxes = []
      for (const key of panelKeys) delete styles[key]
      return
    }
    const shell = stage.getBoundingClientRect()
    stageOrigin = { x: shell.left, y: shell.top }
    const header = stage.querySelector('.site-header')?.getBoundingClientRect()
    const top = Math.max(shell.top, header?.bottom ?? shell.top, 0)
    const left = Math.max(0, shell.left)
    const nextBounds = { x: left - shell.left, y: top - shell.top,
      width: Math.min(window.innerWidth, shell.right) - left,
      height: Math.min(window.innerHeight, shell.bottom) - top,
    }
    if (nextBounds.width <= 0 || nextBounds.height <= 0) return
    const relayout = wasSingle !== singlePanel.value || bounds.x !== nextBounds.x || bounds.y !== nextBounds.y ||
      bounds.width !== nextBounds.width || bounds.height !== nextBounds.height
    const slots = new Map(panelKeys.map(key => [key, stage.querySelector<HTMLElement>('[data-panel-slot="' + key + '"]')]))
    if (relayout && panelKeys.some(key => open[key] && !slots.get(key)?.offsetWidth)) return
    wasSingle = singlePanel.value
    if (relayout) cancel()
    bounds = nextBounds
    const next: WindowBox[] = []
    const opening: WindowBox[] = []
    for (const key of panelKeys) {
      const slot = slots.get(key)
      if (!open[key] || !slot?.offsetWidth) continue
      const existing = boxes.find(box => box.key === key)
      if (existing && !relayout) {
        next.push(existing)
        continue
      }
      const area = slot.getBoundingClientRect()
      const measured = { x: area.left - shell.left, y: area.top - shell.top, width: Math.min(area.width, bounds.width), height: area.height,
        minWidth: Math.min(bounds.width, area.width),
        compressedWidth: Math.min(area.width, compressedWidths[key]),
      }
      const previous = previousBoxes.get(key)
      const defaults = previous && !relayout ? previous.home : measured
      const home = { ...defaults, ...heightLimits(key, slot, defaults.height) }
      const preferred = relayout || !previous ? viewportRect(key, home) : previous.rect
      const rect = { ...preferred, minWidth: home.minWidth, minHeight: home.minHeight,
        compressedWidth: home.compressedWidth, compressedHeight: home.compressedHeight,
        maxHeight: home.maxHeight, height: Math.min(preferred.height, home.maxHeight) }
      const fittedSize = relayout ? { width: rect.width, height: rect.height } : previous?.fittedSize
      const box = { key, slot, home, rect: placePanel(rect, [], bounds), fittedSize }
      next.push(box)
      if (!existing) opening.push(box)
    }
    // Only newly opened windows look for space. Existing windows keep their geometry.
    const placed = next.filter(box => !opening.includes(box)).map(box => box.rect)
    if (!relayout) {
      for (const box of opening) {
        box.rect = placePanel(box.rect, placed, bounds)
        placed.push(box.rect)
      }
    }
    const overlaps = opening.some(box => next.some(other => other !== box && panelsOverlap(box.rect, other.rect)))
    if (relayout || overlaps) {
      const arranged = reflowPanels(next.map(box => box.rect), bounds, next.findIndex(box => box.key === 'logs'))
      for (const [index, box] of next.entries()) {
        const rect = arranged[index]
        // A tighter arrangement can compress windows while their restoration size stays available.
        const preferred = box.fittedSize ?? box.rect
        box.fittedSize = { width: Math.max(preferred.width, rect.width), height: Math.max(preferred.height, rect.height) }
        box.rect = rect
      }
    }
    boxes = next
    if (drag && !open[drag.key]) cancel()
    updateContentLimits()
    paint()
    rememberDesktop(true)
  }

  function schedule() {
    if (!frame && boxes.length) {
      lastFrame = 0
      frame = requestAnimationFrame(tick)
    }
  }

  function recoverySize({ key, home, fittedSize }: WindowBox, axis: 'x' | 'y') {
    const size = dimensions[axis]
    const minimum = home[defaultDimensions[axis]]
    const maximum = axis === 'y' ? home.maxHeight ?? bounds.height : bounds.width
    const preferred = preferredSizes.get(key)
    return Math.min(maximum, Math.max(minimum, fittedSize?.[size] ?? preferred?.[size] ?? home[size]))
  }

  function tick(now: number) {
    frame = 0
    const elapsed = lastFrame ? Math.min(now - lastFrame, 32) : 16
    lastFrame = now
    const rects = boxes.map(box => box.rect)
    const active = drag && boxes.find(box => box.key === drag?.key)?.rect
    let moving = false
    if (drag && active) {
      const { key, origin, pointerStart, pointerPosition, resize: start } = drag
      const dx = pointerPosition.x - pointerStart.x
      const dy = pointerPosition.y - pointerStart.y
      if (start) {
        const offset = (axis: 'x' | 'y', panel: PanelRect, delta: number) => {
          const side = start.edge[axis]
          const size = dimensions[axis]
          const requested = start[size] + delta * side
          const pointerSize = resistedSize(panel, axis, start[size], requested)
          const movingEdge = panel[axis] + (side > 0 ? panel[size] : 0)
          return side ? origin[axis] + (pointerSize - start[size]) * side - movingEdge : 0
        }
        resize(key, rects, active, start.edge, offset('x', active, dx), offset('y', active, dy), true)
      } else {
        const target = { x: origin.x + dx, y: origin.y + dy }
        for (const axis of ['x', 'y'] as const) {
          const delta = target[axis] - active[axis]
          if (Math.abs(delta) < 0.18) continue
          const resistance = panelResistance(rects, active, axis, delta)
          const rate = motion.matches ? 1 : 1 - Math.exp(-elapsed * resistance / 65)
          const moved = pushPanel(rects, active, axis, delta * rate, bounds)
          if (moved > 0.02 && Math.abs(target[axis] - active[axis]) >= 0.18) moving = true
        }
      }
    }
    for (const box of boxes) {
      const { key, home, rect } = box
      if (drag && rect === active) continue
      for (const axis of ['x', 'y'] as const) {
        const size = dimensions[axis]
        const target = recoverySize(box, axis)
        const missing = target - rect[size]
        if (missing < 0.02) continue
        const amount = motion.matches || missing < 0.5 ? missing : missing * (1 - Math.exp(-elapsed / 80))
        const direction = resizeRecovery?.key === key ? resizeRecovery.edge[axis] || 1 : 1
        if (recoverPanel(rects, rect, axis, amount, bounds, direction) > 0.01) moving = true
      }
      if (resizeRecovery?.key === key &&
        (!resizeRecovery.edge.x || rect.width >= home.minWidth - 0.02) &&
        (!resizeRecovery.edge.y || rect.height >= home.minHeight - 0.02)) resizeRecovery = undefined
    }
    paint()
    if (moving) frame = requestAnimationFrame(tick)
  }

  function start(event: PointerEvent, key: WorkbenchPanel, edge?: ResizeEdge) {
    if (singlePanel.value || event.button !== 0 || !event.isPrimary || dragging.value) return
    if (!edge && event.target instanceof Element && event.target.closest('button, input, select, textarea, a, label')) return
    const box = boxes.find(item => item.key === key)
    if (!box) return
    const handle = event.currentTarget as HTMLElement
    handle.setPointerCapture(event.pointerId)
    const origin = {
      x: box.rect.x + (edge?.x === 1 ? box.rect.width : 0),
      y: box.rect.y + (edge?.y === 1 ? box.rect.height : 0),
    }
    const pointer = { x: event.clientX, y: event.clientY }
    drag = { key, pointer: event.pointerId, origin, pointerStart: pointer, pointerPosition: pointer,
      resize: edge ? { edge, width: box.rect.width, height: box.rect.height } : undefined }
    dragging.value = key
    event.preventDefault()
  }

  function move(event: PointerEvent) {
    if (!drag || drag.pointer !== event.pointerId) return
    drag.pointerPosition = { x: event.clientX, y: event.clientY }
    schedule()
  }

  function end(event: PointerEvent) {
    if (!drag || drag.pointer !== event.pointerId) return
    const { key, resize: resizing } = drag
    if (frame || resizing) {
      cancelAnimationFrame(frame)
      tick(performance.now())
    }
    if (resizing) {
      const { edge } = resizing
      const rect = boxes.find(box => box.key === key)?.rect
      if (rect && ((edge.x && rect.width < rect.minWidth - 0.02) || (edge.y && rect.height < rect.minHeight - 0.02))) {
        resizeRecovery = { key, edge }
      }
    }
    drag = undefined
    dragging.value = undefined
    rememberDesktop()
    schedule()
  }

  function resize(key: WorkbenchPanel, rects: PanelRect[], rect: PanelRect, edge: ResizeEdge, dx: number, dy: number, elastic = false) {
    const { width, height } = rect
    if (!resizePanel(rects, rect, edge, dx, dy, bounds, elastic)) return
    const preferred = preferredSizes.get(key) ?? {}
    if (rect.width !== width) preferred.width = Math.max(rect.minWidth, rect.width)
    if (rect.height !== height) preferred.height = Math.max(rect.minHeight, rect.height)
    preferredSizes.set(key, preferred)
    const fitted = boxes.find(box => box.key === key)?.fittedSize
    if (fitted && rect.width !== width) fitted.width = preferred.width ?? fitted.width
    if (fitted && rect.height !== height) fitted.height = preferred.height ?? fitted.height
  }

  function stepResize(key: WorkbenchPanel, edge: ResizeEdge, dx: number, dy: number) {
    if (singlePanel.value) return
    const box = boxes.find(item => item.key === key)
    if (!box) return
    resize(key, boxes.map(item => item.rect), box.rect, edge, dx, dy)
    paint()
    rememberDesktop()
    schedule()
  }

  function cancel() {
    cancelAnimationFrame(frame)
    frame = 0
    drag = undefined
    resizeRecovery = undefined
    dragging.value = undefined
  }

  function observeContent(stage: HTMLElement) {
    for (const element of stage.querySelectorAll(contentSelector + ':not([data-panel-height="padding"])')) {
      observer?.observe(element)
    }
  }

  watch(workbench, stage => {
    observer?.disconnect()
    boxes = []
    if (!stage) {
      cancel()
      return
    }
    observer = new ResizeObserver(entries => {
      if (entries.some(entry => !entry.target.matches(contentSelector))) refresh()
      else updateContentLimits()
    })
    observer.observe(stage)
    for (const slot of stage.querySelectorAll('[data-panel-slot]')) observer.observe(slot)
    observeContent(stage)
    refresh()
  }, { flush: 'post' })
  watch([open, singlePanel], () => {
    if (workbench.value) observeContent(workbench.value)
    refresh()
  }, { flush: 'post' })
  const refreshViewport = () => refresh()
  onMounted(() => window.addEventListener('resize', refreshViewport))
  onBeforeUnmount(() => {
    window.removeEventListener('resize', refreshViewport)
    observer?.disconnect()
    cancel()
  })

  return { styles, dragging, start, move, end, stepResize }
}
