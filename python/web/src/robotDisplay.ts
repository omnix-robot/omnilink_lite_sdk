import { CanvasTexture, Mesh, MeshBasicMaterial, PlaneGeometry, SRGBColorSpace } from 'three'

export function createRobotDisplay() {
  const canvas = document.createElement('canvas')
  canvas.width = 164
  canvas.height = 201
  const context = canvas.getContext('2d')!
  const texture = new CanvasTexture(canvas)
  texture.colorSpace = SRGBColorSpace
  const mesh = new Mesh(
    new PlaneGeometry(0.034, 0.0416),
    new MeshBasicMaterial({ map: texture, toneMapped: false }),
  )
  // The upper face of the base_link housing slopes up 15° toward the rear.
  mesh.position.set(0, -0.012, 0.6335)
  mesh.rotation.x = Math.PI / 12
  let previous = ''

  function update(mode: 'waiting' | 'connected' | 'calibrating', masks: readonly number[]) {
    const key = mode + masks.join(',')
    if (previous === key) return false
    previous = key
    const active = mode === 'connected' && masks.some(Boolean)
    const label = mode === 'calibrating' ? '零位校准' : active ? '监控中' : '等待连接'
    context.fillStyle = '#0b1018'
    context.fillRect(0, 0, 164, 201)
    context.strokeStyle = '#303a48'
    context.lineWidth = 2
    context.strokeRect(2, 2, 160, 197)
    context.textAlign = 'center'
    context.font = '600 15px system-ui'
    context.fillStyle = '#d4dee9'
    context.fillText('OMNI-X', 82, 29)
    context.fillStyle = mode === 'calibrating' ? '#ff9a54' : active ? '#dceeff' : '#8997a8'
    for (const x of [38, 97]) {
      context.beginPath()
      context.roundRect(x, active ? 55 : 69, 29, active ? 37 : 9, 5)
      context.fill()
    }
    context.font = '600 17px system-ui'
    context.fillText(label, 82, 122)
    for (const [side, mask] of masks.entries()) {
      for (let joint = 0; joint < 7; joint++) {
        context.fillStyle = mask & (1 << joint) ? '#7eb8ff' : '#273345'
        context.fillRect(24 + joint * 17, 141 + side * 17, 12, 6)
      }
    }
    texture.needsUpdate = true
    return true
  }

  return { mesh, texture, update }
}
