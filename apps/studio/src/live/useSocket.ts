import { useCallback, useEffect, useRef, useState } from 'react'

const RETRY_MS = 4000

/** A JSON WebSocket that reconnects by itself. */
export function useSocket(url: string, onMessage: (msg: any) => void) {
  const [connected, setConnected] = useState(false)
  const socketRef = useRef<WebSocket | null>(null)
  const handlerRef = useRef(onMessage)
  handlerRef.current = onMessage

  useEffect(() => {
    let closed = false
    let retry = 0
    const connect = () => {
      const ws = new WebSocket(url)
      socketRef.current = ws
      ws.onopen = () => setConnected(true)
      ws.onclose = () => {
        if (closed) return
        setConnected(false)
        retry = window.setTimeout(connect, RETRY_MS)
      }
      ws.onmessage = (evt) => {
        if (closed) return
        try {
          handlerRef.current(JSON.parse(evt.data))
        } catch (err) {
          console.error(`Could not handle a message from ${url}`, err)
        }
      }
    }
    connect()
    return () => {
      closed = true
      window.clearTimeout(retry)
      socketRef.current?.close()
    }
  }, [url])

  const send = useCallback((msg: unknown): boolean => {
    const ws = socketRef.current
    if (ws?.readyState !== WebSocket.OPEN) return false
    ws.send(JSON.stringify(msg))
    return true
  }, [])

  return { connected, send }
}
