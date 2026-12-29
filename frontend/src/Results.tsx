import type { Detection, Item } from './protocol'
import { measurementText, nameOf, percent } from './text'

export function Results({ detection }: { detection?: Detection }) {
  if (!detection) return <p className="empty">No results yet.</p>
  return (
    <>
      {detection.doppler && <p className="doppler">Color Doppler frame</p>}
      {detection.items.length === 0 && <p className="empty">No organs detected in this frame.</p>}
      <ul className="results">
        {detection.items.map((item, index) => (
          <Organ key={index} item={item} micronsPerPixel={detection.micronsPerPixel} />
        ))}
      </ul>
    </>
  )
}

function Organ({ item, micronsPerPixel }: { item: Item; micronsPerPixel: number }) {
  const heatmaps = item.heatmaps.map(({ class_name, peaks }) => ({
    class_name,
    score: Math.max(0, ...peaks.map((peak) => peak.score)),
  }))
  const measured = measurementText(item.measurement, micronsPerPixel)
  return (
    <li>
      <Row name={item.name} score={item.score} />
      {[...item.findings, ...heatmaps.filter(({ score }) => score > 0)].map(({ class_name, score = 0 }, index) => (
        <Row key={index} name={class_name} score={score} finding />
      ))}
      {item.failed.length > 0 && <div className="finding">Not checked: {item.failed.map(nameOf).join(', ')}</div>}
      {measured && <div className="detail">{measured}</div>}
    </li>
  )
}

function Row({ name, score, finding = false }: { name: string; score: number; finding?: boolean }) {
  return (
    <div className={finding ? 'row finding' : 'row'}>
      <span>{nameOf(name)}</span>
      <span>{percent(score)}</span>
    </div>
  )
}
