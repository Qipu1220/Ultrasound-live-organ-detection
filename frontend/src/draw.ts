import type { Detection } from './protocol'
import { nameOf, percent } from './text'

const PEAK_BOX_SCORE = 0.65

/** Canvas pixels are frame pixels, so detection coordinates are used as they are. */
export function draw(context: CanvasRenderingContext2D, image: ImageBitmap, detection?: Detection) {
  const { canvas } = context
  if (canvas.width !== image.width) canvas.width = image.width
  if (canvas.height !== image.height) canvas.height = image.height
  context.drawImage(image, 0, 0)
  if (!detection) return

  const box = (corners: number[], color: string, label: string, below = false) => {
    const [x1, y1, x2, y2] = corners
    context.strokeStyle = context.fillStyle = color
    context.strokeRect(x1, y1, x2 - x1, y2 - y1)
    context.fillText(label, x1, below ? Math.min(canvas.height - 4, y2 + 17) : Math.max(15, y1 - 7))
  }
  context.lineWidth = 2
  context.font = '15px Inter, system-ui, sans-serif'
  for (const item of detection.items) {
    if (item.mask) {
      const [x1, y1, x2, y2] = item.mask.bbox ?? [0, 0, canvas.width, canvas.height]
      context.drawImage(item.mask.image, x1, y1, x2 - x1, y2 - y1)
    }
    for (const heatmap of item.heatmaps) {
      const [x1, y1, x2, y2] = heatmap.bbox
      context.globalAlpha = 0.4
      context.drawImage(heatmap.image, x1, y1, x2 - x1, y2 - y1)
      context.globalAlpha = 1
      for (const { point: [x, y], score } of heatmap.peaks)
        if (score >= PEAK_BOX_SCORE)
          box([x - 13, y - 13, x + 13, y + 13], '#fff3bd', `${nameOf(heatmap.class_name)} ${percent(score)}`)
    }
    box(item.bbox, '#43edb3', `${nameOf(item.name)} ${percent(item.score)}`)
    for (const finding of item.findings)
      if (finding.bbox?.length === 4) box(finding.bbox, '#ffca5f', nameOf(finding.class_name), true)
  }
  // Last, so that masks and boxes never cover the measurement lines.
  context.strokeStyle = '#ffe18a'
  for (const [from, to] of detection.items.flatMap((item) => item.lines)) {
    context.beginPath()
    context.moveTo(...from)
    context.lineTo(...to)
    context.stroke()
  }
  if (detection.doppler) {
    context.fillStyle = '#7cc4ff'
    context.fillText('Color Doppler', 12, 24)
  }
}
