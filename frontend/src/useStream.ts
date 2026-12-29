import { useEffect, useRef, useState } from 'react'
import { isSignedIn } from './api'
import { parseDetection, parsePacket, type Detection, type Packet, type State } from './protocol'

type Stream = {
  /** False after a connection was lost, undefined while the first one is opening. */
  online?: boolean
  state?: State
  detection?: Detection
}

/**
 * Follows the backend's WebSocket and reconnects when it closes. Frames go straight to `onPacket`
 * instead of React state, so the page does not re-render for every picture.
 */
export function useStream(onPacket: (packet: Packet) => void, onSignedOut: () => void): Stream {
  const [stream, setStream] = useState<Stream>({})
  const callbacks = useRef({ onPacket, onSignedOut })
  useEffect(() => {
    callbacks.current = { onPacket, onSignedOut }
  })

  useEffect(() => {
    let closed = false
    let socket: WebSocket
    let timer: ReturnType<typeof setTimeout>
    let retryMs = 500
    let detectionOrder = 0

    function open() {
      socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`)
      socket.binaryType = 'arraybuffer'
      socket.onopen = () => {
        retryMs = 500
      }
      socket.onmessage = async ({ data }: MessageEvent<ArrayBuffer | string>) => {
        if (closed) return
        if (typeof data !== 'string') {
          const packet = parsePacket(data)
          if (packet) callbacks.current.onPacket(packet)
          return
        }
        const { type, payload } = JSON.parse(data)
        if (type === 'state') {
          const state: State = payload
          setStream((last) => {
            const valid = last.state?.generation === state.generation && state.device.status === 'connected'
            return { online: true, state, detection: valid ? last.detection : undefined }
          })
        }
        if (type === 'detection') {
          const order = ++detectionOrder
          const detection = await parseDetection(payload)
          if (closed || order !== detectionOrder) return
          setStream((last) => (last.state?.generation === payload.step_generation ? { ...last, detection } : last))
        }
      }
      socket.onclose = async () => {
        if (closed) return
        detectionOrder++
        setStream({ online: false })
        // After a server restart the session is no longer valid.
        const signedIn = await isSignedIn().catch(() => true)
        if (closed) return
        if (!signedIn) return callbacks.current.onSignedOut()
        timer = setTimeout(open, retryMs)
        retryMs = Math.min(retryMs * 2, 5000)
      }
    }
    open()
    return () => {
      closed = true
      clearTimeout(timer)
      socket.close()
    }
  }, [])

  return stream
}
