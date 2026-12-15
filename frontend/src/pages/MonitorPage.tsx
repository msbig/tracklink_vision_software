import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { api, useNow } from '../api'
import { FrameView } from '../components/FrameView'
import { Confirm, Modal } from '../components/Modal'
import { ago, clock, duration, LINE_STATE_LABEL, lineName, monitorLogText, RUNTIME_LABEL, splitReasons, translateReason } from '../format'
import type { FrameMeta, LineStats, LivePayload, LogLine, ResultRecord, Settings, StatusLine } from '../types'

type Props = {
  live: LivePayload | null
  connected: boolean
  logs: LogLine[]
  settings: Settings
  onGoConfig: () => void
}

export function MonitorPage({ live, connected, logs, settings, onGoConfig }: Props) {
  const now = useNow(1000)
  const [confirmStop, setConfirmStop] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [panelOpen, setPanelOpen] = useState(true)
  const runtime = live?.runtime
  const status = live?.status ?? null
  const running = runtime?.state === 'running'
  const active = runtime && ['starting', 'running', 'stopping'].includes(runtime.state)
  const lineIds = runtime?.lines.length ? runtime.lines : settings.lines.filter((l) => l.enabled).map((l) => l.line_id)

  const call = async (url: string) => {
    setError(null)
    try {
      await api('POST', url)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const verdict = overallVerdict(live, connected)
  const link = status?.plc_link

  return (
    <div className={'monitor-page' + (panelOpen ? '' : ' panel-closed')}>
      <section className="summary">
        <div className={'verdict ' + verdict.cls}>
          <small>整机判定</small>
          <strong>{verdict.text}</strong>
          <span>{verdict.sub}</span>
        </div>
        <div className="tiles">
          <Tile label="运行状态" value={runtime ? RUNTIME_LABEL[runtime.state] : '—'}
            sub={runtime?.started_at && active ? `已运行 ${duration(now - runtime.started_at)}` : runtime?.message || ''} />
          {status?.plc ? (
            <Tile label="PLC 通讯" value={link?.online ? '在线' : '离线'} tone={link?.online ? 'ok' : 'ng'}
              sub={link?.online
                ? `许可 ${link.permit ? '1 允许' : '0 未允许'} · 心跳 ${link.heartbeat}${link.heartbeat_age != null ? `（${link.heartbeat_age}s 前）` : ''}`
                : link?.last_error || '正在重连…'} />
          ) : (
            <Tile label="PLC 通讯" value="本地模式" sub="结果不写入 PLC" />
          )}
          <Tile label="检测许可" value={status ? (status.permit ? '允许' : '暂停') : '—'} tone={status?.permit ? 'ok' : undefined}
            sub={status ? `检测轮次 ${status.generation}` : ''} />
          <Tile label="NG 锁存" value={status?.hold_ng ? '已锁存' : '无'} tone={status?.hold_ng ? 'ng' : undefined}
            sub={status?.hold_ng
              ? (status.plc ? '可手动复位，或由 PLC 许可位下降再上升复位' : '确认处理后可手动复位')
              : '出现 NG 后保持，直到复位'}>
            {status?.hold_ng && running && (
              <button type="button" className="btn small warn" onClick={() => call('/api/runtime/reset-ng')}>复位 NG</button>
            )}
          </Tile>
        </div>
        <div className="summary-actions">
          {active ? (
            <button type="button" className="btn danger large" disabled={runtime?.state === 'stopping'} onClick={() => setConfirmStop(true)}>
              {runtime?.state === 'stopping' ? '停止中…' : '■ 停止检测'}
            </button>
          ) : (
            <button type="button" className="btn primary large" onClick={onGoConfig}>返回配置 / 重新启动</button>
          )}
          {error && <span className="msg error">{error}</span>}
        </div>
      </section>

      {runtime?.state === 'failed' && <div className="banner error">{runtime.message}　请查看下方「运行日志」定位原因，修正后返回配置页重新启动。</div>}

      <section className={'cameras n' + Math.min(lineIds.length, 4)}>
        {lineIds.map((id) => (
          <CameraPanel key={id} id={id} name={lineName(settings.lines, id)}
            statusLine={status?.lines.find((l) => l.id === id) ?? null}
            statusTime={status?.time ?? 0}
            resultMeta={live?.frames[id]?.result ?? null}
            liveMeta={live?.frames[id]?.live ?? null}
            stats={live?.stats[id]}
            fresh={!!live?.status_fresh && running}
            now={now} />
        ))}
      </section>

      <BottomPanel open={panelOpen} onToggle={() => setPanelOpen(!panelOpen)} live={live} logs={logs} settings={settings} />

      {confirmStop && (
        <Confirm title="停止检测" danger confirmText="停止"
          message={status?.plc ? '停止后将向 PLC 写入安全结果（空闲或 NG），产线将不再收到合格信号。确定停止？' : '确定停止检测？'}
          onConfirm={() => { setConfirmStop(false); call('/api/runtime/stop') }}
          onCancel={() => setConfirmStop(false)} />
      )}
    </div>
  )
}

function overallVerdict(live: LivePayload | null, connected: boolean) {
  if (!connected || !live) return { cls: 'offline', text: '未连接', sub: '与操作台服务的连接中断，正在重连…' }
  const { runtime, status } = live
  switch (runtime.state) {
    case 'starting': return { cls: 'idle', text: '启动中', sub: runtime.message }
    case 'stopping': return { cls: 'idle', text: '停止中', sub: runtime.message }
    case 'stopped': return { cls: 'idle', text: '已停止', sub: '检测未运行' }
    case 'failed': return { cls: 'ng', text: '异常', sub: '检测进程意外退出' }
  }
  if (!live.status_fresh || !status) return { cls: 'ng', text: '无响应', sub: '检测核心超过 5 秒未更新状态' }
  if (status.result === 'OK') return { cls: 'ok', text: '合格', sub: '全部工位合格' }
  if (status.result === 'NG') return { cls: 'ng', text: 'NG', sub: status.hold_ng ? 'NG 已锁存' : '存在不合格工位' }
  return { cls: 'idle', text: '待检测', sub: status.permit ? '等待本轮检测结果' : '无检测许可' }
}

function Tile({ label, value, sub, tone, children }: { label: string; value: string; sub?: string; tone?: 'ok' | 'ng'; children?: ReactNode }) {
  return (
    <div className="tile">
      <small>{label}</small>
      <strong className={tone}>{value}</strong>
      <span title={sub}>{sub}</span>
      {children}
    </div>
  )
}

function useLoadedFrame(meta: FrameMeta | null, url: string | null) {
  const [shown, setShown] = useState<{ src: string; meta: FrameMeta } | null>(null)
  useEffect(() => {
    if (!meta || !url) {
      setShown(null)
      return
    }
    let cancelled = false
    const image = new Image()
    image.onload = () => !cancelled && setShown({ src: url, meta })
    image.src = url
    return () => { cancelled = true }
  }, [url])
  return shown
}

function CameraPanel({ id, name, statusLine, statusTime, resultMeta, liveMeta, stats, fresh, now }: {
  id: string
  name: string
  statusLine: StatusLine | null
  statusTime: number
  resultMeta: FrameMeta | null
  liveMeta: FrameMeta | null
  stats?: LineStats
  fresh: boolean
  now: number
}) {
  const [view, setView] = useState<'result' | 'live'>('result')
  const [overlay, setOverlay] = useState(true)
  const [zoom, setZoom] = useState(false)
  const state = fresh ? statusLine?.state : undefined
  const recovering = statusLine?.state === 'recovering'
  const unavailable = state === 'fault' || state === 'timeout'
  const meta = unavailable ? null : view === 'result' ? resultMeta : liveMeta
  const url = meta ? `/api/frames/${encodeURIComponent(id)}/${view}?stamp=${meta.stamp}` : null
  const loaded = useLoadedFrame(meta, url)
  const shown = unavailable ? null : loaded
  // 状态和图片异步到达。恢复期间保留底图，直到新画面加载完成才重新显示判定和标注。
  const [lastRecoveryTime, setLastRecoveryTime] = useState(0)
  useEffect(() => {
    if (recovering) setLastRecoveryTime(statusTime)
  }, [recovering, statusTime])
  const previousFrame = recovering || (!!shown && shown.meta.stamp <= lastRecoveryTime)
  const currentFrame = previousFrame ? null : shown?.meta
  const result = view === 'result' ? currentFrame : null
  const placeholder = unavailable ? '当前没有有效画面'
    : view === 'result' ? '等待检测结果…' : '等待相机画面…'
  const reasons = statusLine && !recovering && state !== 'ok' ? splitReasons(statusLine.reason) : []
  const rate = stats && stats.total ? ((stats.ng / stats.total) * 100).toFixed(1) : '0.0'
  const frameReasons = result?.reasons ?? []
  const frameLabel = previousFrame ? '上一帧' : view === 'result' ? `帧 #${shown?.meta.frame}` : '实时画面'

  return (
    <article className={'camera ' + (state ?? 'unknown')}>
      <header>
        <div>
          <strong>{name}</strong>
          <small>{id} · 目标 {statusLine?.label ?? resultMeta?.expected ?? '—'}</small>
        </div>
        <span className={'state-badge ' + (state ?? 'unknown')}>{state ? LINE_STATE_LABEL[state] : '—'}</span>
      </header>
      <div className="camera-tools">
        <span className="segmented small">
          <button type="button" className={view === 'result' ? 'active' : ''} onClick={() => setView('result')}>检测结果</button>
          <button type="button" className={view === 'live' ? 'active' : ''} onClick={() => setView('live')}>实时画面</button>
        </span>
        {view === 'result' && (
          <label className="check"><input type="checkbox" checked={overlay} onChange={(e) => setOverlay(e.target.checked)} />标注</label>
        )}
        <span className="spacer" />
        {shown && <small className="muted">{view === 'live' && !previousFrame ? (shown.meta.permit ? '许可中' : '无许可') : frameLabel} · {ago(shown.meta.stamp, now)}</small>}
        <button type="button" className="icon-btn" title="放大" disabled={!shown} onClick={() => setZoom(true)}>⤢</button>
      </div>
      <div className="camera-view">
        <FrameView src={shown?.src ?? null} meta={shown?.meta ?? null} overlay={overlay && !!result} onClick={() => shown && setZoom(true)}
          placeholder={placeholder} />
        {result?.verdict && (
          <span className={'frame-verdict ' + result.verdict}>{result.verdict === 'ok' ? 'OK' : result.verdict === 'ng' ? 'NG' : '等待'}</span>
        )}
      </div>
      <footer>
        <div className="reasons">
          {reasons.length ? reasons.map((r, i) => <span key={i}>{r}</span>) : state === 'ok' ? <span className="ok-text">合格</span> : <span className="muted">—</span>}
        </div>
        <div className="numbers">
          <span>推理 <b>{statusLine?.ms ?? currentFrame?.inference_ms ?? '—'}</b> ms</span>
          <span>目标 <b>{statusLine?.detections ?? currentFrame?.boxes?.length ?? '—'}</b></span>
          <span>总数 <b>{stats?.total ?? 0}</b></span>
          <span className="ok-text">OK <b>{stats?.ok ?? 0}</b></span>
          <span className="ng-text">NG <b>{stats?.ng ?? 0}</b></span>
          <span>NG 率 <b>{rate}%</b></span>
        </div>
      </footer>
      {zoom && shown && (
        <Modal title={`${name}（${id}）· ${frameLabel} · ${clock(shown.meta.stamp)}`} onClose={() => setZoom(false)} wide>
          <div className="zoom-view">
            <FrameView src={shown.src} meta={shown.meta} overlay={overlay && !!result} />
          </div>
          {frameReasons.length > 0 && <div className="zoom-reasons">{frameReasons.map((r, i) => <span key={i}>{translateReason(r)}</span>)}</div>}
        </Modal>
      )}
    </article>
  )
}

function BottomPanel({ open, onToggle, live, logs, settings }: {
  open: boolean
  onToggle: () => void
  live: LivePayload | null
  logs: LogLine[]
  settings: Settings
}) {
  const [tab, setTab] = useState<'ng' | 'events' | 'logs'>('ng')
  const [image, setImage] = useState<ResultRecord | null>(null)
  const records = live?.ng_records ?? []
  const events = live?.events ?? []

  return (
    <section className={'bottom-panel' + (open ? '' : ' closed')}>
      <div className="tabs">
        <button type="button" className={tab === 'ng' ? 'active' : ''} onClick={() => setTab('ng')}>NG 记录 <em>{records.length}</em></button>
        <button type="button" className={tab === 'events' ? 'active' : ''} onClick={() => setTab('events')}>状态变化</button>
        <button type="button" className={tab === 'logs' ? 'active' : ''} onClick={() => setTab('logs')}>运行日志</button>
        <span className="spacer" />
        <button type="button" className="icon-btn" title={open ? '收起' : '展开'} onClick={onToggle}>{open ? '▾' : '▴'}</button>
      </div>
      {open && (
        <div className="tab-body">
          {tab === 'ng' && (
            records.length ? (
              <table className="records">
                <thead><tr><th>时间</th><th>工位</th><th>帧</th><th>原因</th><th /></tr></thead>
                <tbody>
                  {[...records].reverse().map((r) => (
                    <tr key={r.line + r.frame + r.time}>
                      <td>{clock(r.time)}</td>
                      <td>{lineName(settings.lines, r.line)}</td>
                      <td>#{r.frame}</td>
                      <td className="ng-text">{r.reasons.map(translateReason).join('；') || '—'}</td>
                      <td>{r.image && <button type="button" className="btn small" onClick={() => setImage(r)}>查看图片</button>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : <div className="empty-note">本次运行暂无 NG</div>
          )}
          {tab === 'events' && (
            events.length ? (
              <div className="events">
                {[...events].reverse().map((e, i) => (
                  <div key={i}>
                    <time>{clock(e.time)}</time>
                    <b className={'kind ' + e.kind}>{e.kind === 'system' ? '系统' : e.kind === 'OK' ? '合格' : e.kind === 'NG' ? 'NG' : '待检测'}</b>
                    <span>{e.detail.split(' / ').map((part) => part.replace(/: (.*)$/, (_, r) => ': ' + splitReasons(r).join('；'))).join('  /  ')}</span>
                  </div>
                ))}
              </div>
            ) : <div className="empty-note">暂无记录</div>
          )}
          {tab === 'logs' && <LogView logs={logs} />}
        </div>
      )}
      {image && image.image && (
        <Modal title={`NG 图片 · ${lineName(settings.lines, image.line)} · 帧 #${image.frame} · ${clock(image.time, true)}`} onClose={() => setImage(null)} wide>
          <div className="zoom-view"><img src={`/api/records/image?path=${encodeURIComponent(image.image)}`} alt="NG 图片" /></div>
          <div className="zoom-reasons">{image.reasons.map((r, i) => <span key={i}>{translateReason(r)}</span>)}</div>
        </Modal>
      )}
    </section>
  )
}

const LOG_ALERT_I = /error|failed|traceback|exception|exited|stalled|warning/i
const LOG_ALERT = { test: (text: string) => LOG_ALERT_I.test(text) || /\bNG\b|异常|失败|错误|超时/.test(text) }

function LogView({ logs }: { logs: LogLine[] }) {
  const [source, setSource] = useState('all')
  const [query, setQuery] = useState('')
  const [follow, setFollow] = useState(true)
  const box = useRef<HTMLDivElement>(null)
  const sources = useMemo(() => Array.from(new Set(logs.map((l) => l.source))).sort(), [logs])
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase()
    return logs.flatMap((line) => {
      if (source !== 'all' && line.source !== source) return []
      const text = monitorLogText(line.text)
      if (!text || (q && !text.toLowerCase().includes(q))) return []
      return [text === line.text ? line : { ...line, text }]
    }).slice(-800)
  }, [logs, source, query])

  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight
  }, [shown, follow])

  return (
    <div className="log-view">
      <div className="log-tools">
        <select value={source} onChange={(e) => setSource(e.target.value)}>
          <option value="all">全部来源</option>
          {sources.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <input type="text" placeholder="筛选关键字" value={query} onChange={(e) => setQuery(e.target.value)} />
        <label className="check"><input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} />自动滚动</label>
        <span className="spacer" />
        <button type="button" className="btn small" onClick={() => api('POST', '/api/tools/open-folder', { which: 'session' }).catch(() => undefined)}>打开本次日志目录</button>
        <button type="button" className="btn small" onClick={() => api('POST', '/api/tools/open-folder', { which: 'ng' }).catch(() => undefined)}>打开 NG 图片目录</button>
      </div>
      <div className="log-lines" ref={box}>
        {shown.map((l) => (
          <div key={l.seq} className={LOG_ALERT.test(l.text) ? 'alert' : ''}>
            <time>{clock(l.time)}</time><b>{l.source}</b><span>{l.text}</span>
          </div>
        ))}
        {!shown.length && <div className="empty-note">暂无日志</div>}
      </div>
    </div>
  )
}
