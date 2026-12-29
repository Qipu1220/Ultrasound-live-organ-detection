import { useState, type FormEvent } from 'react'
import { post, SignedOut } from './api'
import type { State } from './protocol'
import { explain, MODELS } from './text'

type Props = { state?: State; onSignedOut: () => void }

function useAction(onSignedOut: () => void) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function run(action: () => Promise<void>) {
    setBusy(true)
    setError('')
    try {
      await action()
    } catch (failure) {
      if (failure instanceof SignedOut) onSignedOut()
      else setError((failure as Error).message)
    }
    setBusy(false)
  }
  return { busy, error, run }
}

function ErrorText({ text = '' }: { text?: string }) {
  return text ? (
    <p className="error" role="alert" title={text}>
      {explain(text)}
    </p>
  ) : null
}

export function ProbeForm({ state, onSignedOut }: Props) {
  const [ip, setIp] = useState(() => localStorage.getItem('ip') ?? '')
  const [port, setPort] = useState(() => localStorage.getItem('port') ?? '')
  const { busy, error, run } = useAction(onSignedOut)
  const active = state !== undefined && state.device.status !== 'disconnected'

  function submit(event: FormEvent) {
    event.preventDefault()
    run(async () => {
      if (active) return post('/api/disconnect')
      localStorage.setItem('ip', ip.trim())
      localStorage.setItem('port', port)
      await post('/api/connect', { ip: ip.trim(), port: Number(port) })
    })
  }

  return (
    <form onSubmit={submit}>
      <h2>Clarius probe</h2>
      <div className="fields">
        <label>
          IP address
          <input
            required
            placeholder="192.168.1.1"
            autoComplete="off"
            value={ip}
            disabled={active}
            onChange={(event) => setIp(event.target.value)}
          />
        </label>
        <label>
          Port
          <input
            required
            type="number"
            min={1}
            max={65535}
            autoComplete="off"
            value={port}
            disabled={active}
            onChange={(event) => setPort(event.target.value)}
          />
        </label>
      </div>
      <button className="primary" disabled={busy || !state}>
        {active ? 'Disconnect' : 'Connect'}
      </button>
      <ErrorText text={error || state?.device.error} />
    </form>
  )
}

export function ModelPicker({ state, onSignedOut }: Props) {
  const { error, run } = useAction(onSignedOut)
  return (
    <section>
      <h2>Model</h2>
      <div className="models">
        {MODELS.map(([model, label]) => (
          <button
            key={model}
            type="button"
            disabled={!state}
            aria-pressed={state?.model === model}
            onClick={() => run(() => post('/api/model', { model }))}
          >
            {label}
          </button>
        ))}
      </div>
      <ErrorText text={error || state?.ai.error} />
    </section>
  )
}
