import { useEffect, useImperativeHandle, useRef, useState, type Ref } from 'react'
import { draw } from './draw'
import type { Detection, Packet, State, Status } from './protocol'

// A live overlay is hidden once the picture has moved this far past the analyzed frame.
const MAX_OVERLAY_AGE_US = 500_000
const REMEMBERED_FRAMES = 150

const PLACEHOLDER: Record<Status, string> = {
  disconnected: 'No image yet. Enter the Clarius IP and port, then click Connect.',
  connecting: 'Connecting to Clarius…',
  connected: 'Connected. Waiting for images from the probe.',
  error: 'Cannot connect to Clarius. Check the Wi-Fi, IP and port. Retrying automatically.',
}

export type ViewerHandle = { push: (packet: Packet) => void }
type Props = { ref: Ref<ViewerHandle>; online?: boolean; state?: State; detection?: Detection }

export function Viewer({ ref, online, state, detection }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const [overlay, setOverlay] = useState(true)
  const [synced, setSynced] = useState(false)
  const [hasImage, setHasImage] = useState(false)
  const [rate, setRate] = useState({ fps: 0, stalled: false })
  const connected = online === true && state?.device.status === 'connected'

  // Pictures bypass React: they live here and are painted directly on the canvas.
  const picture = useRef({
    shown: undefined as (Packet & { image: ImageBitmap }) | undefined,
    waiting: undefined as Packet | undefined,
    decoding: false,
    recent: new Map<number, Packet>(),
    times: [] as number[],
  }).current
  const view = useRef({ overlay, synced, connected, detection })

  function paint() {
    const { shown } = picture
    const context = canvas.current?.getContext('2d')
    if (!shown || !context) return
    const { overlay, synced, detection } = view.current
    const matches =
      detection && (synced ? detection.seq === shown.seq : Math.abs(shown.ts - detection.ts) <= MAX_OVERLAY_AGE_US)
    draw(context, shown.image, overlay && matches ? detection : undefined)
  }

  /** Decodes one image at a time and keeps only the newest waiting one. */
  async function show(packet: Packet) {
    picture.waiting = packet
    if (picture.decoding) return
    picture.decoding = true
    while (picture.waiting) {
      const current: Packet = picture.waiting
      picture.waiting = undefined
      // A damaged frame is skipped; the next one replaces it.
      const image = await createImageBitmap(new Blob([current.jpeg], { type: 'image/jpeg' })).catch(() => undefined)
      if (!image) continue
      if (!view.current.connected) {
        image.close()
        continue
      }
      picture.shown?.image.close()
      picture.shown = { ...current, image }
      setHasImage(true)
      paint()
    }
    picture.decoding = false
  }

  useImperativeHandle(ref, () => ({
    push(packet) {
      picture.times.push(performance.now())
      picture.recent.set(packet.seq, packet)
      if (picture.recent.size > REMEMBERED_FRAMES) picture.recent.delete(picture.recent.keys().next().value!)
      if (!view.current.synced) show(packet)
    },
  }))

  useEffect(() => {
    view.current = { overlay, synced, connected, detection }
    const analyzed = synced && detection && picture.recent.get(detection.seq)
    if (analyzed && picture.shown?.seq !== analyzed.seq) show(analyzed)
    else paint()
  }, [overlay, synced, connected, detection])

  useEffect(() => {
    if (connected) return
    picture.shown?.image.close()
    picture.shown = picture.waiting = undefined
    picture.recent.clear()
    picture.times = []
    setHasImage(false)
    const context = canvas.current?.getContext('2d')
    context?.clearRect(0, 0, context.canvas.width, context.canvas.height)
  }, [connected])

  useEffect(() => {
    const timer = setInterval(() => {
      const now = performance.now()
      picture.times = picture.times.filter((time) => now - time < 2000)
      const next = { fps: Math.round(picture.times.length / 2), stalled: picture.times.length === 0 }
      setRate((last) => (last.fps === next.fps && last.stalled === next.stalled ? last : next))
    }, 500)
    return () => clearInterval(timer)
  }, [])

  const demo = [state?.demo_source && 'simulated images', state?.demo_ai && 'simulated AI'].filter(Boolean).join(', ')
  return (
    <section className="viewer" aria-label="Ultrasound image">
      <div className="stage">
        <canvas ref={canvas} width={640} height={480} />
        {!hasImage && <p className="placeholder">{PLACEHOLDER[state?.device.status ?? 'disconnected']}</p>}
        {demo && <span className="demo">DEMO: {demo}</span>}
      </div>
      <div className="bar">
        <span className="metrics">
          {!hasImage ? '–' : rate.stalled ? 'Image paused' : `${rate.fps} fps`}
          {hasImage && detection && `, AI ${detection.latency} ms`}
        </span>
        <label>
          <input type="checkbox" checked={overlay} onChange={(event) => setOverlay(event.target.checked)} /> Show AI
          results on the image
        </label>
        <label title="Shows only analyzed frames, so the overlay matches exactly but the picture updates less often">
          <input type="checkbox" checked={synced} onChange={(event) => setSynced(event.target.checked)} /> Show only
          analyzed frames
        </label>
      </div>
    </section>
  )
}
