import { useEffect, useRef, useState } from 'react'
import { api, useLive, useNow } from './api'
import { RUNTIME_LABEL } from './format'
import { ConfigPage } from './pages/ConfigPage'
import { MonitorPage } from './pages/MonitorPage'
import type { Settings, SettingsMeta } from './types'

type Page = 'config' | 'monitor'

export function App() {
  const { data: live, connected, logs } = useLive()
  const [settings, setSettings] = useState<Settings | null>(null)
  const [meta, setMeta] = useState<SettingsMeta | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [page, setPage] = useState<Page>('config')
  const autoSwitched = useRef(false)
  const now = useNow(1000)
  const state = live?.runtime.state
  const active = state === 'starting' || state === 'running' || state === 'stopping'

  const loadSettings = () =>
    api<{ settings: Settings; meta: SettingsMeta }>('GET', '/api/settings')
      .then((r) => {
        setSettings(r.settings)
        setMeta(r.meta)
        setLoadError(null)
      })
      .catch((e: Error) => setLoadError(e.message))

  useEffect(() => {
    loadSettings()
  }, [])

  useEffect(() => {
    if (live && !autoSwitched.current) {
      autoSwitched.current = true
      if (active) setPage('monitor')
    }
  }, [live, active])

  if (!settings || !meta) {
    return (
      <div className="loading">
        {loadError ? <>无法连接操作台服务：{loadError}<button type="button" className="btn" onClick={loadSettings}>重试</button></> : '正在加载…'}
      </div>
    )
  }

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo">◉</span>
          <div>
            <strong>{settings.station?.name || '视觉检测站'}</strong>
            <small>链轨压叠 / 方向视觉检测系统</small>
          </div>
        </div>
        <nav>
          <button type="button" className={page === 'config' ? 'active' : ''} onClick={() => setPage('config')}>
            <span>1</span>参数配置
          </button>
          <button type="button" className={page === 'monitor' ? 'active' : ''} onClick={() => setPage('monitor')}>
            <span>2</span>检测监控
          </button>
        </nav>
        <div className="top-status">
          <span className={'run-chip ' + (connected ? state ?? 'stopped' : 'offline')}>
            <i />{connected ? (state ? RUNTIME_LABEL[state] : '—') : '服务未连接'}
          </span>
          <time>{new Date(now * 1000).toLocaleString('zh-CN', { hour12: false })}</time>
        </div>
      </header>
      <main>
        <div hidden={page !== 'config'}>
          <ConfigPage saved={settings} meta={meta} readonly={active}
            onSaved={(s) => setSettings(s)} onStarted={() => setPage('monitor')} />
        </div>
        {page === 'monitor' && (
          <MonitorPage live={live} connected={connected} logs={logs} settings={settings} onGoConfig={() => setPage('config')} />
        )}
      </main>
    </div>
  )
}
