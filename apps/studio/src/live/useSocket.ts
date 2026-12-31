import { useCallback, useEffect, useRef, useState } from 'react'

const RETRY_MS = 4000

/**
 * A JSON WebSocket that reconnects by itself. With `silenceMs`, it also does so when nothing has
 * arrived for that long: a phone that slept or changed networks keeps dead connections open.
 */
export function useSocket(url: string, onMessage: (msg: any) => void, silenceMs = 0) {
  const [connected, setConnected] = useState(false)
  const socketRef = useRef<WebSocket | null>(null)
  const handlerRef = useRef(onMessage)
  handlerRef.current = onMessage

  useEffect(() => {
    let closed = false
    let retry = 0
    let heardAt = 0
    const connect = () => {
      const ws = new WebSocket(url)
      socketRef.current = ws
      heardAt = Date.now()
      ws.onopen = () => ws === socketRef.current && setConnected(true)
      ws.onclose = () => {
        if (closed || ws !== socketRef.current) return
        setConnected(false)
        retry = window.setTimeout(connect, RETRY_MS)
      }
      ws.onmessage = (evt) => {
        if (closed || ws !== socketRef.current) return
        heardAt = Date.now()
        try {
          handlerRef.current(JSON.parse(evt.data))
        } catch (err) {
          console.error(`Could not handle a message from ${url}`, err)
        }
      }
    }
    connect()
    const reconnect = () => {
      if (document.hidden || Date.now() - heardAt < silenceMs) return
      const old = socketRef.current
      if (old && old.readyState > WebSocket.OPEN) return // the retry is already waiting
      setConnected(false)
      connect()
      old?.close()
    }
    const watch = silenceMs ? window.setInterval(reconnect, 1000) : 0
    if (silenceMs) document.addEventListener('visibilitychange', reconnect)
    return () => {
      closed = true
      window.clearInterval(watch)
      document.removeEventListener('visibilitychange', reconnect)
      window.clearTimeout(retry)
      socketRef.current?.close()
    }
  }, [url, silenceMs])

  const send = useCallback((msg: unknown): boolean => {
    const ws = socketRef.current
    if (ws?.readyState !== WebSocket.OPEN) return false
    ws.send(JSON.stringify(msg))
    return true
  }, [])

  return { connected, send }
}
