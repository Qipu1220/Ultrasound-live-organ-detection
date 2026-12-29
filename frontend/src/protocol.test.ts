import { expect, test } from 'vitest'
import { parseDetection, parsePacket, type RawDetection, type RawStep } from './protocol'
import { explain, measurementText, percent } from './text'

test('reads the frame header written by the backend', () => {
  // FRAME_HEADER.pack(1, 1, 7, 1700000000000000, 640, 480, 100.0) + b"jpeg"
  const hex = '010107000000' + bigint(1_700_000_000_000_000n) + '8002e0010000c842' + '6a706567'
  const bytes = Uint8Array.from(hex.match(/../g)!, (pair) => parseInt(pair, 16))
  const packet = parsePacket(bytes.buffer)!
  expect(packet.seq).toBe(7)
  expect(packet.ts).toBe(1_700_000_000_000_000)
  expect(new TextDecoder().decode(packet.jpeg)).toBe('jpeg')
  expect(parsePacket(new ArrayBuffer(4))).toBeUndefined()
})

function bigint(value: bigint) {
  const bytes = new Uint8Array(8)
  new DataView(bytes.buffer).setBigInt64(0, value, true)
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
}

test('keeps results that have a box and their findings', async () => {
  const raw: RawDetection = {
    step_generation: 1,
    frame_seq: 3,
    capture_ts: 9,
    latency_ms: 80,
    microns_per_pixel: 0,
    results: [
      {
        class_name: 'organs',
        result: {
          '0': {
            output_type: 'detection',
            results: [
              { class_name: 'kidney', score: 0.9, bbox: [1, 2, 3, 4], metadata: [{ class_name: 'stone', score: 0.8 }] },
              { class_name: 'liver', score: 0.9 },
            ],
          },
        },
      },
    ],
  }
  const { items, seq } = await parseDetection(raw)
  expect(seq).toBe(3)
  expect(items.map((item) => item.name)).toEqual(['kidney'])
  expect(items[0].findings[0].class_name).toBe('stone')
})

function rawStep(step: RawStep): RawDetection {
  return {
    step_generation: 1,
    frame_seq: 1,
    capture_ts: 1,
    latency_ms: 1,
    microns_per_pixel: 0,
    results: [{ class_name: 'organs', result: { '0': step } }],
  }
}

test('reports Doppler only when the pipeline says so', async () => {
  const check = async (doppler?: { doppler?: boolean } | null) => (await parseDetection(rawStep({ doppler }))).doppler
  expect(await check({ doppler: true })).toBe(true)
  expect(await check({ doppler: false })).toBe(false)
  expect(await check(null)).toBe(false)
  expect(await check()).toBe(false)
})

test('keeps complete measurement lines and skips the rest', async () => {
  const measurement = {
    length_line: [[1, 2], [3, 4]],
    wall_line: null,
    diameter_line: [[1, 2], [3, null]],
  }
  const { items } = await parseDetection(rawStep({ results: [{ bbox: [0, 0, 9, 9], measurement }, { bbox: [0, 0, 9, 9] }] }))
  expect(items.map((item) => item.lines)).toEqual([[[[1, 2], [3, 4]]], []])
})

test('reads schema v2', async () => {
  const raw = rawStep({})
  raw.results[0].result = [
    {
      schema_version: 2,
      doppler: { doppler: true },
      results: [
        {
          class_name: 'kidney',
          score: 0.9,
          bbox: [0, 0, 9, 9],
          metadata: [{ type: 'findings', items: [{ label: 'simple_cyst', score: 0.7, bbox: [1, 1, 2, 2] }] }],
          failed: ['heatmap'],
        },
        {
          class_name: 'gallbladder',
          score: 0.8,
          bbox: [0, 0, 9, 9],
          metadata: [
            { type: 'view' },
            {
              type: 'measurements',
              items: [
                { name: 'length', value: 320, unit: 'px', points: [[1, 2], [3, 4]] },
                { name: 'wall_thickness', value: 3, unit: 'px' },
              ],
            },
          ],
        },
      ],
    },
  ]
  const { doppler, items } = await parseDetection(raw)
  expect(doppler).toBe(true)
  expect(items[0].findings).toEqual([{ class_name: 'simple_cyst', score: 0.7, bbox: [1, 1, 2, 2] }])
  expect(items[0].failed).toEqual(['heatmap'])
  expect(items[1].lines).toEqual([[[1, 2], [3, 4]]])
  expect(measurementText(items[1].measurement, 0)).toBe('Length 320 px, Wall 3 px')
})

test('shows measurements in mm when the scale is known', () => {
  expect(measurementText({ length_px: 320, wall_thickness_mm: 3.04, diameter_px: null }, 100)).toBe(
    'Length 32.0 mm, Wall 3.0 mm',
  )
  expect(measurementText({ length_px: 320 }, 0)).toBe('Length 320 px')
})

test('formats scores and known errors', () => {
  expect([percent(0.914), percent(91.4)]).toEqual(['91%', '91%'])
  expect(explain("triton inference failed: NOT_FOUND: Request for unknown model: 'x'")).toMatch(/does not have this model/)
  expect(explain('something else')).toBe('something else')
})
