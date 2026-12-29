import { useEffect, useRef, useState } from 'react'
import { isSignedIn } from './api'
import { ModelPicker, ProbeForm } from './Controls'
import { Login } from './Login'
import type { Link } from './protocol'
import { Results } from './Results'
import { LINK_TEXT } from './text'
import { useStream } from './useStream'
import { Viewer, type ViewerHandle } from './Viewer'

export function App() {
  const [signedIn, setSignedIn] = useState<boolean>()
  useEffect(() => {
    // If the server cannot be reached, show the main page: it reports that and keeps retrying.
    isSignedIn().then(setSignedIn, () => setSignedIn(true))
  }, [])
  if (signedIn === undefined) return null
  return signedIn ? <Live onSignedOut={() => setSignedIn(false)} /> : <Login onSignedIn={() => setSignedIn(true)} />
}

function Live({ onSignedOut }: { onSignedOut: () => void }) {
  const viewer = useRef<ViewerHandle>(null)
  const { online, state, detection } = useStream((packet) => viewer.current?.push(packet), onSignedOut)
  return (
    <>
      <header>
        <h1>Ultrasound Live</h1>
        <div className="links" role="status">
          {online && state ? (
            <>
              <LinkStatus name="Clarius" link={state.device} />
              <LinkStatus name="Triton" link={state.ai} />
            </>
          ) : (
            <span className="link" data-status={online === false ? 'error' : 'connecting'}>
              {online === false ? 'No connection to the server, retrying' : 'Connecting to the server'}
            </span>
          )}
        </div>
      </header>
      <main>
        <Viewer ref={viewer} online={online} state={state} detection={detection} />
        <aside>
          <ProbeForm state={state} onSignedOut={onSignedOut} />
          <ModelPicker state={state} onSignedOut={onSignedOut} />
          <section>
            <h2>Results</h2>
            <Results detection={detection} />
          </section>
        </aside>
      </main>
    </>
  )
}

function LinkStatus({ name, link }: { name: string; link: Link }) {
  return (
    <span className="link" data-status={link.status}>
      {name}: {LINK_TEXT[link.status]}
    </span>
  )
}
