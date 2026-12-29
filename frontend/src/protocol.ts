// Messages from the backend. The frame header is written by backend/ultrasound_live/hub.py.

export type Status = 'disconnected' | 'connecting' | 'connected' | 'error'
export type Link = { status: Status; error: string }
export type ModelKey = 'organs' | 'gallbladder_lld' | 'gallbladder_supine'
export type State = {
  device: Link
  ai: Link
  model: ModelKey
  generation: number
  demo_source: boolean
  demo_ai: boolean
}

export type Packet = { seq: number; ts: number; jpeg: Uint8Array<ArrayBuffer> }
type Box = [number, number, number, number]
type Finding = { class_name: string; score?: number; bbox?: Box }
type Peak = { point: [number, number]; score: number }
type Line = [[number, number], [number, number]]
type Heatmap = { class_name: string; bbox: Box; peaks: Peak[]; image: HTMLImageElement }
export type Measurement = Record<string, unknown>
export type Item = {
  name: string
  score: number
  bbox: Box
  measurement?: Measurement
  lines: Line[]
  findings: Finding[]
  mask?: { image: OffscreenCanvas; bbox?: Box } // Without a box it covers the whole frame.
  heatmaps: Heatmap[]
  /** Checks that did not run, so their absence does not mean that nothing was found. */
  failed: string[]
}
export type Detection = { seq: number; ts: number; latency: number; micronsPerPixel: number; doppler: boolean; items: Item[] }

type RawHeatmap = { data?: string; peaks?: Peak[]; bbox?: Box }
type RawOrgan = { class_name?: string; score?: number; bbox?: Box }
type RawResult = RawOrgan & {
  measurement?: Measurement
  metadata?: Finding[] | { seg_mask_b64?: string; seg_mask_shape?: [number, number] }
  heatmap?: (RawHeatmap & { class_name: string })[]
}
/** Schema v2: everything about an organ is a typed entry in `metadata`. */
type RawResultV2 = RawOrgan & { metadata?: RawEntry[]; failed?: string[] }
type RawEntry =
  | { type: 'findings'; items: { label: string; score?: number; bbox?: Box }[] }
  | ({ type: 'heatmap'; label: string } & RawHeatmap)
  | { type: 'segmentation'; mask?: { data?: string; width?: number; height?: number } }
  | { type: 'measurements'; items: { name: string; value: number; unit: string; points?: unknown }[] }
  | { type: 'view' | 'quality' }
export type RawStep = {
  schema_version?: number
  output_type?: string
  doppler?: { doppler?: boolean } | null
  results?: (RawResult | RawResultV2)[]
}
export type RawDetection = {
  step_generation: number
  frame_seq: number
  capture_ts: number
  latency_ms: number
  microns_per_pixel: number
  results: { class_name: string; result: Record<string, RawStep> | RawStep[] }[]
}

const HEADER_SIZE = 22

export function parsePacket(buffer: ArrayBuffer): Packet | undefined {
  const view = new DataView(buffer)
  if (buffer.byteLength < HEADER_SIZE || view.getUint8(0) !== 1 || view.getUint8(1) !== 1) return
  return {
    seq: view.getUint32(2, true),
    ts: Number(view.getBigInt64(6, true)),
    jpeg: new Uint8Array(buffer, HEADER_SIZE),
  }
}

export async function parseDetection(raw: RawDetection): Promise<Detection> {
  const items: Item[] = []
  for (const entry of raw.results)
    for (const step of Object.values(entry.result ?? {}))
      for (const result of step?.results ?? []) {
        if (result.bbox?.length !== 4) continue
        const { bbox } = result
        const { heatmaps, ...details } =
          step.schema_version === 2 ? readV2(result as RawResultV2, bbox) : readV1(result as RawResult)
        const item: Item = {
          name: result.class_name || entry.class_name,
          score: result.score ?? 0,
          bbox,
          ...details,
          heatmaps: [],
        }
        for (const heatmap of heatmaps) {
          if (!heatmap.data || !Array.isArray(heatmap.peaks)) continue
          const image = new Image()
          image.src = `data:image/png;base64,${heatmap.data}`
          const loaded = await image.decode().then(() => true, () => false)
          if (loaded)
            item.heatmaps.push({ class_name: heatmap.class_name, bbox: heatmap.bbox ?? bbox, peaks: heatmap.peaks, image })
        }
        items.push(item)
      }
  return {
    seq: raw.frame_seq,
    ts: raw.capture_ts,
    latency: raw.latency_ms,
    micronsPerPixel: raw.microns_per_pixel,
    // The pipeline checks each frame for color; a missing or null check means not Doppler.
    doppler: raw.results.some((entry) => Object.values(entry.result ?? {})[0]?.doppler?.doppler === true),
    items,
  }
}

type Details = Pick<Item, 'measurement' | 'lines' | 'findings' | 'mask' | 'failed'> & {
  heatmaps: (RawHeatmap & { class_name: string })[]
}

function readV1({ measurement, metadata, heatmap = [] }: RawResult): Details {
  const image =
    metadata && !Array.isArray(metadata) ? maskImage(metadata.seg_mask_b64, metadata.seg_mask_shape) : undefined
  return {
    measurement,
    lines: measurementLines(measurement),
    findings: Array.isArray(metadata) ? metadata : [],
    mask: image && { image },
    heatmaps: heatmap,
    failed: [],
  }
}

function readV2({ metadata = [], failed = [] }: RawResultV2, bbox: Box): Details {
  const details: Details = { lines: [], findings: [], heatmaps: [], failed }
  for (const entry of metadata) {
    if (entry.type === 'findings') {
      details.findings.push(...entry.items.map(({ label, ...finding }) => ({ ...finding, class_name: label })))
    } else if (entry.type === 'heatmap') {
      details.heatmaps.push({ ...entry, class_name: entry.label })
    } else if (entry.type === 'segmentation' && entry.mask?.height && entry.mask.width) {
      const image = maskImage(entry.mask.data, [entry.mask.height, entry.mask.width])
      details.mask = image && { image, bbox }
    } else if (entry.type === 'measurements') {
      details.measurement = Object.fromEntries(entry.items.map(({ name, unit, value }) => [`${name}_${unit}`, value]))
      details.lines = entry.items.map((item) => item.points).filter(isLine)
    }
  }
  return details
}

function measurementLines(measurement?: Measurement): Line[] {
  return ['length_line', 'wall_line', 'diameter_line'].map((key) => measurement?.[key]).filter(isLine)
}

function isLine(value: unknown): value is Line {
  return (
    Array.isArray(value) &&
    value.length === 2 &&
    value.every((point) => Array.isArray(point) && point.length === 2 && point.every(Number.isFinite))
  )
}

function maskImage(base64?: string, [height, width]: [number, number] | [] = []): OffscreenCanvas | undefined {
  if (!base64 || !width || !height) return
  let bytes: string
  try {
    bytes = atob(base64)
  } catch {
    return
  }
  if (bytes.length !== width * height) return
  const layer = new OffscreenCanvas(width, height)
  const context = layer.getContext('2d')!
  const pixels = context.createImageData(width, height)
  for (let i = 0; i < bytes.length; i++) if (bytes.charCodeAt(i)) pixels.data.set([67, 237, 179, 60], i * 4)
  context.putImageData(pixels, 0, 0)
  return layer
}
