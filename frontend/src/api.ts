import { useEffect, useRef, useState } from 'react'
import type { LivePayload, LogLine } from './types'

export async function api<T = unknown>(method: string, url: string, body?: unknown): Promise<T> {
  const response = await fetch(url, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await response.text()
  let data: any = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = text
  }
  if (!response.ok) {
    const detail = data?.detail
    const message = typeof detail === 'string'
      ? detail
      : Array.isArray(detail) ? detail.map((d: any) => d.msg).join('；') : `请求失败（HTTP ${response.status}）`
    throw new Error(message)
  }
  return data as T
}

const MAX_LOGS = 2000

export function useLive() {
  const [data, setData] = useState<LivePayload | null>(null)
  const [connected, setConnected] = useState(false)
  const [logs, setLogs] = useState<LogLine[]>([])
  const lastSeq = useRef(0)
  const session = useRef<string | null>(null)

  useEffect(() => {
    let ws: WebSocket | null = null
    let stopped = false
    let retry = 0
    let watchdog = 0
    const connect = () => {
      ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`)
      ws.onopen = () => setConnected(true)
      ws.onmessage = (event) => {
        const payload: LivePayload = JSON.parse(event.data)
        window.clearTimeout(watchdog)
        watchdog = window.setTimeout(() => ws?.close(), 6000)
        if (payload.runtime.session !== session.current) {
          session.current = payload.runtime.session
          setLogs([])
        }
        const fresh = payload.logs.filter((line) => line.seq > lastSeq.current)
        if (fresh.length) {
          lastSeq.current = fresh[fresh.length - 1].seq
          setLogs((old) => {
            const merged = old.concat(fresh)
            return merged.length > MAX_LOGS ? merged.slice(-MAX_LOGS) : merged
          })
        }
        setData(payload)
      }
      ws.onclose = () => {
        setConnected(false)
        window.clearTimeout(watchdog)
        if (!stopped) retry = window.setTimeout(connect, 1500)
      }
    }
    connect()
    return () => {
      stopped = true
      window.clearTimeout(retry)
      window.clearTimeout(watchdog)
      ws?.close()
    }
  }, [])

  return { data, connected, logs }
}

export function useNow(intervalMs = 1000) {
  const [now, setNow] = useState(() => Date.now() / 1000)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now() / 1000), intervalMs)
    return () => window.clearInterval(timer)
  }, [intervalMs])
  return now
}
