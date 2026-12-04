export interface Rect {
  x: number
  y: number
  width: number
  height: number
}

export interface PanelRect extends Rect {
  minWidth: number
  minHeight: number
  maxHeight?: number
  compressedWidth: number
  compressedHeight: number
}

type Axis = 'x' | 'y'
export interface ResizeEdge { x: -1 | 0 | 1; y: -1 | 0 | 1 }
const extent = { x: 'width', y: 'height' } as const
const minimum = { x: 'minWidth', y: 'minHeight' } as const
const compressionLimit = { x: 'compressedWidth', y: 'compressedHeight' } as const
const panelGap = 8

function across(a: Rect, b: Rect, axis: Axis) {
  const cross = axis === 'x' ? 'y' : 'x'
  const size = extent[cross]
  return a[cross] < b[cross] + b[size] - 0.01 && b[cross] < a[cross] + a[size] - 0.01
}

function clamp(value: number, min: number, max: number) {
  return Math.max(min, Math.min(max, value))
}

export function panelsOverlap(a: Rect, b: Rect) {
  return across(a, b, 'x') && across(a, b, 'y')
}

export function reflowPanels(panels: PanelRect[], bounds: Rect, dockIndex: number) {
  const placed: PanelRect[] = []
  for (const panel of panels) {
    placed.push(placePanel(panel, placed, bounds))
  }
  if (!placed.some((panel, index) => placed.slice(0, index).some(other => panelsOverlap(panel, other)))) return placed

  const count = panels.length - (dockIndex < 0 ? 0 : 1)
  const dockHeight = dockIndex < 0 ? 0 : Math.min(panels[dockIndex].height, bounds.height * 0.24)
  const columns = Math.min(count, 2)
  const rows = Math.ceil(count / columns)
  const gap = Math.min(panelGap, bounds.width / 12, bounds.height / 12)
  const cellWidth = (bounds.width - gap * (columns - 1)) / columns
  const spaceAboveDock = bounds.height - (dockHeight ? dockHeight + gap : 0)
  const cellHeight = (spaceAboveDock - gap * (rows - 1)) / rows
  let index = 0

  return panels.map((panel, slot) => {
    if (slot === dockIndex) {
      return { ...panel, x: bounds.x, y: bounds.y + bounds.height - dockHeight, width: bounds.width, height: dockHeight }
    }
    const column = index % columns
    const row = Math.floor(index++ / columns)
    return { ...panel, width: Math.min(panel.width, cellWidth), height: Math.min(panel.height, cellHeight),
      x: bounds.x + column * (cellWidth + gap), y: bounds.y + row * (cellHeight + gap) }
  })
}

export function placePanel(preferred: PanelRect, placed: Rect[], bounds: Rect): PanelRect {
  const xs = [preferred.x, ...placed.flatMap(rect => [rect.x - preferred.width - panelGap, rect.x + rect.width + panelGap])]
  const ys = [preferred.y, ...placed.flatMap(rect => [rect.y - preferred.height - panelGap, rect.y + rect.height + panelGap])]
  let nearest = preferred
  let leastOverlap = Infinity
  let distance = Infinity
  for (const x of xs) {
    for (const y of ys) {
      const rect = { ...preferred,
        x: clamp(x, bounds.x, bounds.x + bounds.width - preferred.width),
        y: clamp(y, bounds.y, bounds.y + bounds.height - preferred.height),
      }
      const overlap = placed.reduce((area, other) => {
        const width = Math.min(rect.x + rect.width, other.x + other.width) - Math.max(rect.x, other.x)
        const height = Math.min(rect.y + rect.height, other.y + other.height) - Math.max(rect.y, other.y)
        return area + Math.max(0, width) * Math.max(0, height)
      }, 0)
      const score = (rect.x - preferred.x) ** 2 + (rect.y - preferred.y) ** 2
      if (overlap > leastOverlap || (overlap === leastOverlap && score >= distance)) continue
      nearest = rect
      leastOverlap = overlap
      distance = score
    }
  }
  return nearest
}

// Measuring from the moving edge lets the same sweep handle all four directions.
function sweep(panels: PanelRect[], active: PanelRect, axis: Axis, amount: number, bounds: Rect,
  grow: boolean, recovering = false) {
  if (Math.abs(amount) < 0.01) return 0
  const size = extent[axis]
  const forward = amount > 0
  const startOf = (rect: Rect) => forward ? rect[axis] : -(rect[axis] + rect[size])
  const limit = forward ? bounds[axis] + bounds[size] : -bounds[axis]

  function limitEnd(panel: PanelRect, end: number, requestedEnd: number) {
    let nextEnd = Math.min(limit, requestedEnd)
    const ahead = panels.filter(other => other !== panel && across(panel, other, axis) && startOf(other) >= end - 0.01)
      .sort((a, b) => startOf(a) - startOf(b))
    for (const other of ahead) {
      const gap = clamp(startOf(other) - end, 0, panelGap)
      if (startOf(other) < nextEnd + gap) nextEnd = Math.min(nextEnd, advance(other, nextEnd + gap) - gap)
    }
    return Math.max(end, nextEnd)
  }

  function advance(panel: PanelRect, requested: number): number {
    const start = startOf(panel)
    if (recovering) return start
    const end = start + panel[size]
    const minSize = panel !== active ? Math.min(panel[size], panel[compressionLimit[axis]]) : panel[size]
    const nextEnd = limitEnd(panel, end, requested + panel[size])
    const nextStart = Math.max(start, Math.min(requested, nextEnd - minSize))
    panel[size] = Math.max(minSize, nextEnd - nextStart)
    panel[axis] = forward ? nextStart : -nextStart - panel[size]
    return nextStart
  }

  const start = startOf(active)
  if (!grow) return advance(active, start + Math.abs(amount)) - start
  const end = start + active[size]
  const growth = limitEnd(active, end, end + Math.abs(amount)) - end
  active[size] += growth
  if (!forward) active[axis] -= growth
  return growth
}

export function pushPanel(panels: PanelRect[], active: PanelRect, axis: Axis, amount: number, bounds: Rect) {
  return sweep(panels, active, axis, amount, bounds, false)
}

export function recoverPanel(panels: PanelRect[], panel: PanelRect, axis: Axis, amount: number, bounds: Rect, direction = 1) {
  const recovered = sweep(panels, panel, axis, direction * amount, bounds, true, true)
  return recovered + sweep(panels, panel, axis, -direction * (amount - recovered), bounds, true, true)
}

export function resistedSize(panel: PanelRect, axis: Axis, initial: number, requested: number) {
  const threshold = Math.min(initial, panel[minimum[axis]])
  const available = Math.max(0, threshold - panel[compressionLimit[axis]])
  const excess = threshold - requested
  if (excess <= 0) return requested
  return threshold - available * (excess / (available + excess))
}

export function resizePanel(panels: PanelRect[], panel: PanelRect, edge: ResizeEdge, dx: number, dy: number, bounds: Rect,
  allowCompression = false) {
  const offsets = { x: dx, y: dy }
  let changed = false
  for (const axis of ['x', 'y'] as const) {
    const side = edge[axis]
    const requested = offsets[axis] * side
    const amount = axis === 'y' && requested > 0 && panel.maxHeight !== undefined
      ? Math.min(requested, Math.max(0, panel.maxHeight - panel.height))
      : requested
    if (!side || Math.abs(amount) < 0.01) continue
    if (amount > 0) {
      changed = sweep(panels, panel, axis, amount * side, bounds, true) > 0.01 || changed
      continue
    }
    const size = extent[axis]
    const minimumSize = panel[(allowCompression ? compressionLimit : minimum)[axis]]
    const shrink = Math.min(-amount, Math.max(0, panel[size] - minimumSize))
    panel[size] -= shrink
    if (side < 0) panel[axis] += shrink
    changed = shrink > 0.01 || changed
  }
  return changed
}

export function panelResistance(panels: PanelRect[], active: PanelRect, axis: Axis, delta: number) {
  const size = extent[axis]
  let distance = 40
  for (const other of panels) {
    if (other === active || !across(active, other, axis)) continue
    const gap = delta > 0 ? other[axis] - active[axis] - active[size] : active[axis] - other[axis] - other[size]
    if (gap >= -0.01) distance = Math.min(distance, gap)
  }
  return 0.45 + 0.55 * clamp(distance / 40, 0, 1)
}
