type Rgb = readonly [red: number, green: number, blue: number]

function hexToRgb(hex: string): Rgb {
  return [
    Number.parseInt(hex.slice(1, 3), 16),
    Number.parseInt(hex.slice(3, 5), 16),
    Number.parseInt(hex.slice(5, 7), 16),
  ]
}

function mix(color: Rgb, base: string, weight: number): Rgb {
  const [red, green, blue] = hexToRgb(base)
  return [
    Math.round(color[0] * weight + red * (1 - weight)),
    Math.round(color[1] * weight + green * (1 - weight)),
    Math.round(color[2] * weight + blue * (1 - weight)),
  ]
}

function rgb(color: Rgb, alpha = 1): string {
  return `rgba(${color.join(', ')}, ${alpha})`
}

export type Appearance = 'system' | 'light' | 'dark'

export function paletteStyle(hex: string, dark: boolean): Record<string, string> {
  const color = hexToRgb(hex)
  const brightness = color[0] * .2126 + color[1] * .7152 + color[2] * .0722
  // Limit the tint from bright selections to keep text legible on the panel.
  const surface = mix(color, '#20232a', Math.min(.55, 62 / Math.max(brightness - 35, 62)))
  const shaded = mix(surface, '#101b2a', .78)
  const inspector = dark ? mix(surface, '#141e2b', .86) : surface
  const inspectorDeep = dark ? mix(surface, '#141e2b', .62) : shaded

  return {
    '--palette-color': hex,
    '--compat-palette-surface': rgb(surface),
    '--compat-palette-dark': rgb(shaded),
    '--compat-palette-light': rgb(mix(surface, '#f7faff', .3)),
    '--compat-float-surface': dark
      ? rgb(mix(surface, '#1a2737', .24), .92)
      : rgb(mix(surface, '#fbfdff', .07), .88),
    '--compat-accent-bg': rgb(dark ? mix(surface, '#212833', .35) : mix(surface, '#f7faff', .12)),
    '--compat-stage-start': rgb(dark ? mix(surface, '#293445', .43) : mix(surface, '#fbfcff', .05)),
    '--compat-stage-end': rgb(dark ? mix(surface, '#141e2b', .19) : mix(surface, '#f5f8fc', .16)),
    '--compat-dock-toolbar': rgb(dark ? mix(surface, '#1a2737', .3) : mix(surface, '#f8fbff', .09)),
    '--compat-inspector': rgb(inspector),
    '--compat-inspector-deep': rgb(inspectorDeep),
    '--compat-inspector-muted': rgb(mix(surface, '#f7faff', .16)),
    '--compat-inspector-focus': rgb(mix(surface, '#f7faff', .37)),
    '--compat-inspector-control-surface': rgb(inspectorDeep, .55),
    '--compat-inspector-input-surface': rgb(inspectorDeep, .68),
    '--compat-inspector-selected': rgb(mix(surface, '#f7faff', .23)),
  }
}
