import type { Measurement, ModelKey, Status } from './protocol'

export const LINK_TEXT: Record<Status, string> = {
  disconnected: 'not connected',
  connecting: 'connecting',
  connected: 'connected',
  error: 'error, retrying',
}

export const MODELS: [ModelKey, string][] = [
  ['organs', 'Kidney, liver, spleen'],
  ['gallbladder_lld', 'Gallbladder, LLD'],
  ['gallbladder_supine', 'Gallbladder, supine'],
]

const NAMES: Record<string, string> = {
  kidney: 'Kidney',
  liver: 'Liver',
  spleen: 'Spleen',
  gallbladder: 'Gallbladder',
  stone: 'Stone',
  cysts: 'Cyst',
  tumors: 'Tumor',
  bladder_mfg7: 'Bladder',
  heart: 'Heart',
  lung: 'Lung',
  simple_cyst: 'Simple cyst',
  complex_cyst: 'Complex cyst',
  hydronephrosis: 'Hydronephrosis',
  solid_mass: 'Solid mass',
  aml: 'AML',
  other_lesion: 'Other lesion',
  // Checks that schema v2 can report as failed.
  findings: 'lesions',
  heatmap: 'stones',
  measurements: 'measurements',
}

// Shown instead of the raw error; the original stays in the tooltip and server log.
const ERRORS: [RegExp, string][] = [
  [/unknown model:/, 'The Triton server does not have this model. Choose another model or load it on Triton.'],
  [/SDK unavailable: run/, 'The Clarius SDK is not installed. Run tools/setup-cast.sh, then connect again.'],
  [/triton health check/, 'Cannot reach the Triton server. Check the address and the network.'],
]

export const nameOf = (key: string) => NAMES[key] ?? key
export const percent = (score: number) => `${Math.round(score > 1 ? score : score * 100)}%`
export const explain = (error: string) => ERRORS.find(([pattern]) => pattern.test(error))?.[1] ?? error

export function measurementText(measurement: Measurement | undefined, micronsPerPixel: number): string {
  if (!measurement) return ''
  const parts: [string, string][] = [
    ['Length', 'length'],
    ['Wall', 'wall_thickness'],
    ['Diameter', 'diameter'],
  ]
  return parts
    .flatMap(([label, key]) => {
      const px = measurement[`${key}_px`]
      const mm = measurement[`${key}_mm`]
      if (typeof mm === 'number') return [`${label} ${mm.toFixed(1)} mm`]
      if (typeof px !== 'number') return []
      if (micronsPerPixel > 0) return [`${label} ${((px * micronsPerPixel) / 1000).toFixed(1)} mm`]
      return [`${label} ${Math.round(px)} px`]
    })
    .join(', ')
}
