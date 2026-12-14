import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { Collapse, Field, NumberInput, Segmented, Select, Slider, Switch, TextInput } from '../components/fields'
import { FrameView } from '../components/FrameView'
import { Confirm } from '../components/Modal'
import { translateReason, VERDICT_LABEL } from '../format'
import type { Backend, FrameMeta, LineCfg, Settings, SettingsMeta, ValidationResult } from '../types'

const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value))

type Props = {
  saved: Settings
  meta: SettingsMeta
  readonly: boolean
  onSaved: (settings: Settings) => void
  onStarted: () => void
}

export function ConfigPage({ saved, meta: initialMeta, readonly, onSaved, onStarted }: Props) {
  const [draft, setDraft] = useState<Settings>(() => clone(saved))
  const [meta, setMeta] = useState(initialMeta)
  const [selected, setSelected] = useState(0)
  const [check, setCheck] = useState<ValidationResult | null>(null)
  const [busy, setBusy] = useState<'save' | 'start' | null>(null)
  const [notice, setNotice] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)
  const [confirm, setConfirm] = useState<null | 'factory' | 'delete'>(null)
  const dirty = useMemo(() => JSON.stringify(draft) !== JSON.stringify(saved), [draft, saved])
  const index = Math.min(selected, draft.lines.length - 1)
  const line = draft.lines[index]

  useEffect(() => {
    if (readonly) setDraft(clone(saved))
  }, [readonly, saved])

  useEffect(() => {
    const timer = window.setTimeout(() => {
      api<ValidationResult>('POST', '/api/settings/validate', draft)
        .then((result) => {
          setCheck(result)
          if (result.meta) setMeta(result.meta)
        })
        .catch(() => undefined)
    }, 500)
    return () => window.clearTimeout(timer)
  }, [draft])

  useEffect(() => {
    if (!notice) return
    const timer = window.setTimeout(() => setNotice(null), 4000)
    return () => window.clearTimeout(timer)
  }, [notice])

  const update = (fn: (settings: Settings) => void) =>
    setDraft((old) => {
      const next = clone(old)
      fn(next)
      return next
    })
  const updateLine = (fn: (line: LineCfg) => void) => update((d) => fn(d.lines[index]))

  const addLine = () => {
    const ids = new Set(draft.lines.map((l) => l.line_id))
    let n = draft.lines.length + 1
    while (ids.has(`line${n}`)) n++
    update((d) => {
      const copy = clone(d.lines[index])
      copy.line_id = `line${n}`
      copy.display_name = `工位 ${n}`
      copy.camera.ip = ''
      copy.runtime.ng_output_dir = `data/ng/line${n}`
      d.lines.push(copy)
    })
    setSelected(draft.lines.length)
  }

  const applyToAll = () =>
    update((d) => {
      const src = d.lines[index]
      for (const other of d.lines) {
        if (other === src) continue
        other.model.confidence = src.model.confidence
        other.inspection.minimum_overlap_px = src.inspection.minimum_overlap_px
        other.inspection.maximum_overlap_px = src.inspection.maximum_overlap_px
        other.runtime.max_inference_fps = src.runtime.max_inference_fps
        other.runtime.empty_frame_policy = src.runtime.empty_frame_policy
        other.runtime.save_ng_images = src.runtime.save_ng_images
      }
    })

  const save = async () => {
    setBusy('save')
    try {
      const result = await api<ValidationResult>('PUT', '/api/settings', draft)
      setCheck(result)
      if (result.ok) {
        onSaved(clone(draft))
        setNotice({ kind: 'ok', text: '配置已保存' })
      } else setNotice({ kind: 'error', text: '配置有误，未保存' })
    } catch (e) {
      setNotice({ kind: 'error', text: (e as Error).message })
    } finally {
      setBusy(null)
    }
  }

  const start = async () => {
    setBusy('start')
    try {
      const result = await api<ValidationResult>('POST', '/api/runtime/start', draft)
      setCheck(result)
      if (result.ok) {
        onSaved(clone(draft))
        onStarted()
      } else setNotice({ kind: 'error', text: '配置有误，无法启动检测' })
    } catch (e) {
      setNotice({ kind: 'error', text: (e as Error).message })
    } finally {
      setBusy(null)
    }
  }

  const loadFactory = async () => {
    setConfirm(null)
    const { settings } = await api<{ settings: Settings }>('GET', '/api/settings/default')
    setDraft(settings)
    setSelected(0)
  }

  const classes = meta.classes[line.model.path] ?? null
  const errors = check?.errors ?? []
  const warnings = check?.warnings ?? []

  return (
    <div className="config-page">
      {readonly && <div className="banner">检测运行中，参数为只读。停止检测后才能修改配置或使用抓拍测试。</div>}

      <section className="card">
        <div className="card-head">
          <h2>工位与相机</h2>
          <span className="muted">每个工位对应一台相机和一条检测通道</span>
        </div>
        <div className="line-tabs">
          {draft.lines.map((item, i) => (
            <button type="button" key={item.line_id + i} className={'line-tab' + (i === index ? ' active' : '')} onClick={() => setSelected(i)}>
              <i className={'dot ' + (item.enabled ? 'on' : 'off')} />
              <span>{item.display_name || item.line_id}</span>
              <small>{item.line_id}</small>
            </button>
          ))}
          {!readonly && <button type="button" className="line-tab add" onClick={addLine}>＋ 添加工位</button>}
        </div>

        <div className="line-body">
          <fieldset disabled={readonly} className="line-form">
            <div className="group">
              <div className="group-head">
                <h3>基本与相机</h3>
                {draft.lines.length > 1 && (
                  <button type="button" className="btn small ghost danger-text" onClick={() => setConfirm('delete')}>删除此工位</button>
                )}
              </div>
              <div className="grid">
                <Field label="启用此工位">
                  <Switch checked={line.enabled} onChange={(v) => updateLine((l) => { l.enabled = v })} label={line.enabled ? '参与检测' : '不参与检测'} />
                </Field>
                <Field label="工位名称">
                  <TextInput value={line.display_name} onChange={(v) => updateLine((l) => { l.display_name = v })} placeholder={line.line_id} />
                </Field>
                {line.camera.backend === 'mvs' ? (
                  <Field label="相机 IP" hint="海康 GigE 相机的当前 IP，与 MVS 客户端中显示一致">
                    <TextInput value={line.camera.ip} onChange={(v) => updateLine((l) => { l.camera.ip = v.trim() })} placeholder="169.254.177.11" />
                  </Field>
                ) : (
                  <Field label={line.camera.backend === 'images' ? '回放图片文件夹' : 'OpenCV 相机源'} hint="调试用相机类型，可在高级参数中切换回海康 MVS">
                    <TextInput value={String(line.camera.source ?? '')} onChange={(v) => updateLine((l) => { l.camera.source = /^\d+$/.test(v) ? Number(v) : v })} />
                  </Field>
                )}
              </div>
            </div>

            <div className="group">
              <div className="group-head">
                <h3>检测参数</h3>
                {draft.lines.length > 1 && (
                  <button type="button" className="btn small ghost" onClick={applyToAll} title="置信度、重叠阈值、检测频率、无目标判定、NG 保存（不含目标标签）">
                    应用到全部工位
                  </button>
                )}
              </div>
              <div className="grid">
                <Field label="目标标签" hint="本工位应出现的链轨方向类别；出现其他类别直接判 NG">
                  {classes ? (
                    <Select value={line.inspection.expected_label} options={classes.map((c) => ({ value: c, label: c }))}
                      onChange={(v) => updateLine((l) => { l.inspection.expected_label = v })} />
                  ) : (
                    <TextInput value={line.inspection.expected_label} onChange={(v) => updateLine((l) => { l.inspection.expected_label = v })} />
                  )}
                </Field>
                <Field label="置信度阈值" hint="低于该置信度的目标会被忽略">
                  <Slider value={line.model.confidence} min={0.05} max={0.95} step={0.05}
                    onChange={(v) => updateLine((l) => { l.model.confidence = v })} />
                </Field>
                <Field label="最小重叠量" hint={<>相邻两节在水平方向上的最小重叠像素。<b>负值</b>表示允许的间隙，如 -2 表示间隙 ≤ 2 px 仍合格</>}>
                  <NumberInput value={line.inspection.minimum_overlap_px} step={0.5} unit="px"
                    onChange={(v) => updateLine((l) => { l.inspection.minimum_overlap_px = v })} />
                </Field>
                <Field label="最大重叠量" hint="压叠过多时判 NG；关闭则不限制">
                  <span className="inline">
                    <Switch checked={line.inspection.maximum_overlap_px !== null}
                      onChange={(v) => updateLine((l) => { l.inspection.maximum_overlap_px = v ? Math.max(10, l.inspection.minimum_overlap_px) : null })} />
                    {line.inspection.maximum_overlap_px !== null ? (
                      <NumberInput value={line.inspection.maximum_overlap_px} step={0.5} min={0} unit="px"
                        onChange={(v) => updateLine((l) => { l.inspection.maximum_overlap_px = v })} />
                    ) : <span className="muted">不限制</span>}
                  </span>
                </Field>
                <Field label="检测频率" hint={line.runtime.max_inference_fps > 0 ? `约每 ${(1 / line.runtime.max_inference_fps).toFixed(1)} 秒检测一帧；相机仍按自身帧率采集` : '0 = 不限速（CPU 占用高）'}>
                  <NumberInput value={line.runtime.max_inference_fps} step={0.1} min={0} unit="次/秒"
                    onChange={(v) => updateLine((l) => { l.runtime.max_inference_fps = v })} />
                </Field>
                <Field label="画面无目标时" hint="视野内一个链轨都没检测到时的判定">
                  <Segmented value={line.runtime.empty_frame_policy}
                    options={[{ value: 'ok', label: '判合格' }, { value: 'idle', label: '等待' }, { value: 'ng', label: '判 NG' }]}
                    onChange={(v) => updateLine((l) => { l.runtime.empty_frame_policy = v })} />
                </Field>
                <Field label="保存 NG 图片" hint="带标注的 NG 画面保存到磁盘，便于追溯">
                  <Switch checked={line.runtime.save_ng_images} onChange={(v) => updateLine((l) => { l.runtime.save_ng_images = v })} />
                </Field>
              </div>
            </div>

            <Collapse title="高级参数" note="一般无需修改">
              <div className="grid">
                <Field label="相机类型" hint="现场使用海康 MVS；OpenCV / 图片回放仅用于调试">
                  <Select<Backend> value={line.camera.backend}
                    options={[{ value: 'mvs', label: '海康 MVS (GigE)' }, { value: 'opencv', label: 'OpenCV / USB' }, { value: 'images', label: '图片文件夹回放' }]}
                    onChange={(v) => updateLine((l) => setBackend(l, v))} />
                </Field>
                {line.camera.backend === 'images' && (
                  <Field label="回放帧率">
                    <NumberInput value={line.camera.fps ?? 2} step={0.5} min={0.1} unit="帧/秒" onChange={(v) => updateLine((l) => { l.camera.fps = v })} />
                  </Field>
                )}
                {line.camera.backend === 'mvs' && (
                  <>
                    <Field label="相机用户集" hint="打开相机时加载的参数集（曝光、包长等）">
                      <TextInput value={line.camera.user_set ?? ''} placeholder="不加载"
                        onChange={(v) => updateLine((l) => { l.camera.user_set = v.trim() || null })} />
                    </Field>
                    <Field label="取图超时" hint="双相机同时采集时，等图时间不含排队。2 帧/秒的相机建议不少于 3000 ms">
                      <NumberInput value={line.camera.grab_timeout_ms ?? 3000} step={100} min={100} integer unit="ms"
                        onChange={(v) => updateLine((l) => { l.camera.grab_timeout_ms = v })} />
                    </Field>
                    <Field label="MVS SDK 路径" hint="留空自动查找；自定义安装时填含 MvCameraControl_class.py 的 MvImport 目录" wide>
                      <TextInput value={line.camera.sdk_python_path ?? ''} placeholder="自动查找"
                        onChange={(v) => updateLine((l) => { l.camera.sdk_python_path = v.trim() || null })} />
                    </Field>
                  </>
                )}
                <Field label="断线重连间隔">
                  <NumberInput value={line.camera.reconnect_seconds ?? 1} step={0.5} min={0.1} unit="秒"
                    onChange={(v) => updateLine((l) => { l.camera.reconnect_seconds = v })} />
                </Field>
                <Field label="模型文件">
                  <Select value={line.model.path} options={meta.models.map((m) => ({ value: m, label: m }))}
                    onChange={(v) => updateLine((l) => { l.model.path = v })} />
                </Field>
                <Field label="推理尺寸" hint="需与模型导出尺寸一致">
                  <NumberInput value={line.model.imgsz} step={32} min={32} integer unit="px" onChange={(v) => updateLine((l) => { l.model.imgsz = v })} />
                </Field>
                <Field label="推理设备">
                  <Select<string | number> value={line.model.device}
                    options={[{ value: 'cpu', label: 'CPU' }, { value: 0, label: 'GPU 0 (CUDA)' }]}
                    onChange={(v) => updateLine((l) => { l.model.device = v })} />
                </Field>
                <Field label="工位编号" hint="日志与文件名中使用，需唯一">
                  <TextInput value={line.line_id} onChange={(v) => updateLine((l) => { l.line_id = v.trim() })} />
                </Field>
                <Field label="NG 图片目录" hint="相对路径以软件根目录为基准" wide>
                  <TextInput value={line.runtime.ng_output_dir} onChange={(v) => updateLine((l) => { l.runtime.ng_output_dir = v })} />
                </Field>
              </div>
            </Collapse>
          </fieldset>

          <SnapshotPanel draft={draft} line={line} disabled={readonly} />
        </div>
      </section>

      <div className="card-row">
        <PlcCard draft={draft} update={update} readonly={readonly} />

        <section className="card">
          <div className="card-head"><h2>站点与容错</h2></div>
          <fieldset disabled={readonly}>
            <div className="grid">
              <Field label="站点名称" hint="显示在标题栏">
                <TextInput value={draft.station?.name} onChange={(v) => update((d) => { d.station = { ...d.station, name: v } })} />
              </Field>
            </div>
            <Collapse title="判定时限与自动恢复" note="影响安全判定，修改前请确认">
              <div className="grid">
                <Field label="画面有效期" hint="已有结果超过该时间未更新即判 NG">
                  <NumberInput value={draft.supervisor.state_timeout_seconds} step={1} min={1} unit="秒"
                    onChange={(v) => update((d) => { d.supervisor.state_timeout_seconds = v })} />
                </Field>
                <Field label="首次结果时限" hint="允许检测后该时间内仍无结果即判 NG">
                  <NumberInput value={draft.supervisor.first_result_timeout_seconds} step={1} min={1} unit="秒"
                    onChange={(v) => update((d) => { d.supervisor.first_result_timeout_seconds = v })} />
                </Field>
                <Field label="子进程自动重启上限" hint="每 5 分钟内单路最多自动重启次数，超过需人工处理">
                  <NumberInput value={draft.supervisor.worker_restart_max} step={1} min={0} integer unit="次"
                    onChange={(v) => update((d) => { d.supervisor.worker_restart_max = v })} />
                </Field>
                <Field label="子进程恢复时限" hint="从断管或原生崩溃起计，期间输出等待（0）。超时锁存 NG，设为 0 则立即锁存">
                  <NumberInput value={draft.supervisor.worker_recovery_seconds ?? 12} step={1} min={0} unit="秒"
                    onChange={(v) => update((d) => { d.supervisor.worker_recovery_seconds = v })} />
                </Field>
              </div>
            </Collapse>
          </fieldset>
        </section>
      </div>

      <div className="action-bar">
        <div className="messages">
          {notice && <span className={'notice ' + notice.kind}>{notice.text}</span>}
          {errors.map((e, i) => <span key={'e' + i} className="msg error">✖ {e}</span>)}
          {!errors.length && warnings.map((w, i) => <span key={'w' + i} className="msg warn">⚠ {w}</span>)}
          {!errors.length && !warnings.length && check && <span className="msg ok">✔ 配置校验通过</span>}
        </div>
        {!readonly && (
          <div className="actions">
            <button type="button" className="btn ghost" onClick={() => setConfirm('factory')}>恢复默认</button>
            <button type="button" className="btn" disabled={!dirty} onClick={() => setDraft(clone(saved))}>撤销修改</button>
            <button type="button" className="btn" disabled={!dirty || busy !== null || errors.length > 0} onClick={save}>
              {busy === 'save' ? '保存中…' : dirty ? '保存配置' : '已保存'}
            </button>
            <button type="button" className="btn primary large" disabled={busy !== null || errors.length > 0} onClick={start}>
              {busy === 'start' ? '启动中…' : '▶ 保存并启动检测'}
            </button>
          </div>
        )}
      </div>

      {confirm === 'factory' && (
        <Confirm title="恢复默认配置" message="表单将恢复为出厂默认参数（尚未保存，可撤销）。" onConfirm={loadFactory} onCancel={() => setConfirm(null)} />
      )}
      {confirm === 'delete' && (
        <Confirm title="删除工位" danger confirmText="删除"
          message={`确定删除「${line.display_name || line.line_id}」？保存后生效。`}
          onConfirm={() => {
            update((d) => { d.lines.splice(index, 1) })
            setSelected(Math.max(0, index - 1))
            setConfirm(null)
          }}
          onCancel={() => setConfirm(null)} />
      )}
    </div>
  )
}

function setBackend(line: LineCfg, backend: Backend) {
  line.camera.backend = backend
  if (backend === 'images' && typeof line.camera.source !== 'string') line.camera.source = 'data/replay/' + line.line_id
  if (backend === 'opencv' && line.camera.source === undefined) line.camera.source = 0
}

type Shot = { meta: FrameMeta; image: string }

function SnapshotPanel({ draft, line, disabled }: { draft: Settings; line: LineCfg; disabled: boolean }) {
  const [shots, setShots] = useState<Record<string, Shot>>({})
  const [busy, setBusy] = useState<'grab' | 'detect' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [overlay, setOverlay] = useState(true)
  const shot = shots[line.line_id]

  useEffect(() => setError(null), [line.line_id])

  const run = async (detect: boolean) => {
    setBusy(detect ? 'detect' : 'grab')
    setError(null)
    try {
      const result = await api<Shot>('POST', '/api/tools/snapshot', { settings: draft, line_id: line.line_id, detect })
      setShots((old) => ({ ...old, [line.line_id]: result }))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const m = shot?.meta
  return (
    <div className="snapshot">
      <div className="group-head">
        <h3>画面预览 / 试检测</h3>
        <label className="check"><input type="checkbox" checked={overlay} onChange={(e) => setOverlay(e.target.checked)} />显示标注</label>
      </div>
      <FrameView src={shot?.image ?? null} meta={m ?? null} overlay={overlay}
        placeholder={busy ? (busy === 'detect' ? '正在取图并推理（首次加载模型约需数秒）…' : '正在连接相机取图…') : '点击下方按钮，用当前表单参数抓拍一帧'} />
      {m && (
        <div className="shot-info">
          {m.detected && m.verdict && <span className={'verdict-chip ' + m.verdict}>{VERDICT_LABEL[m.verdict]}</span>}
          <span>原图 {m.source_width}×{m.source_height}</span>
          <span>取图 {m.grab_ms} ms</span>
          {m.detected && <span>推理 {m.inference_ms} ms · 目标 {m.boxes?.length ?? 0} 个</span>}
          {m.reasons?.map((r, i) => <span key={i} className="reason">{translateReason(r)}</span>)}
          {m.saved_raw && <span className="saved">原图已保存 {m.saved_raw}</span>}
          {m.saved_result && <span className="saved">结果图已保存 {m.saved_result}</span>}
        </div>
      )}
      {error && <div className="msg error block">✖ {error}</div>}
      <div className="snapshot-actions">
        <button type="button" className="btn" disabled={disabled || busy !== null} onClick={() => run(false)}>
          {busy === 'grab' ? '抓拍中…' : '📷 抓拍画面'}
        </button>
        <button type="button" className="btn primary" disabled={disabled || busy !== null} onClick={() => run(true)}>
          {busy === 'detect' ? '检测中…' : '🔍 抓拍并试检测'}
        </button>
      </div>
      <small className="muted">
        使用表单中尚未保存的参数；相机为独占访问，请先关闭 MVS 客户端。
        原图保存在 data/snapshots/{line.line_id}/，试检测另存一张带框结果图。
        <button type="button" className="linkish" onClick={() => api('POST', '/api/tools/open-folder', { which: 'snapshots' }).catch(() => undefined)}>打开目录</button>
      </small>
    </div>
  )
}

function PlcCard({ draft, update, readonly }: { draft: Settings; update: (fn: (s: Settings) => void) => void; readonly: boolean }) {
  const plc = draft.plc
  const enabled = draft.supervisor.enable_plc
  const [testing, setTesting] = useState(false)
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null)

  const test = async () => {
    setTesting(true)
    setResult(null)
    try {
      const r = await api<{ connect_ms: number; values: Record<string, number> }>('POST', '/api/tools/plc-test', plc)
      setResult({
        ok: true,
        text: `连接成功（${r.connect_ms} ms）· 许可 DBB${plc.permit_byte_offset}=${r.values.permit}` +
          `${r.values.permit === 1 ? '（允许检测）' : '（未允许）'} · 结果 DBB${plc.result_byte_offset}=${r.values.result}` +
          ` · 心跳 DBB${plc.heartbeat_byte_offset}=${r.values.heartbeat}`,
      })
    } catch (e) {
      setResult({ ok: false, text: (e as Error).message })
    } finally {
      setTesting(false)
    }
  }

  return (
    <section className="card">
      <div className="card-head">
        <h2>PLC 通讯</h2>
        <span className="muted">西门子 S7（Snap7）</span>
      </div>
      <fieldset disabled={readonly}>
        <div className="grid">
          <Field label="PLC 联动" wide hint={enabled
            ? `读取 DB${plc.db_number}.DBB${plc.permit_byte_offset} 许可位（=1 才检测），写入 DBB${plc.result_byte_offset} 结果（0 空闲/1 合格/2 NG）与 DBB${plc.heartbeat_byte_offset} 心跳`
            : '关闭时程序本地给出检测许可，结果只在本软件显示，不写入 PLC'}>
            <Switch checked={enabled} onChange={(v) => update((d) => { d.supervisor.enable_plc = v })} label={enabled ? '已启用' : '已关闭（本地模式）'} />
          </Field>
          <Field label="PLC IP">
            <TextInput value={plc.ip} onChange={(v) => update((d) => { d.plc.ip = v.trim() })} />
          </Field>
          <Field label="DB 块号" hint="需为非优化访问">
            <NumberInput value={plc.db_number} integer min={1} onChange={(v) => update((d) => { d.plc.db_number = v })} />
          </Field>
          <Field label="机架 Rack">
            <NumberInput value={plc.rack} integer min={0} onChange={(v) => update((d) => { d.plc.rack = v })} />
          </Field>
          <Field label="槽位 Slot" hint="S7-1200/1500 通常为 1">
            <NumberInput value={plc.slot} integer min={0} onChange={(v) => update((d) => { d.plc.slot = v })} />
          </Field>
        </div>
        <Collapse title="地址与通讯周期" note="需与 PLC 程序一致">
          <div className="grid">
            <Field label="结果字节偏移"><NumberInput value={plc.result_byte_offset} integer min={1} unit="DBB" onChange={(v) => update((d) => { d.plc.result_byte_offset = v })} /></Field>
            <Field label="心跳字节偏移"><NumberInput value={plc.heartbeat_byte_offset} integer min={1} unit="DBB" onChange={(v) => update((d) => { d.plc.heartbeat_byte_offset = v })} /></Field>
            <Field label="许可字节偏移"><NumberInput value={plc.permit_byte_offset} integer min={0} unit="DBB" onChange={(v) => update((d) => { d.plc.permit_byte_offset = v })} /></Field>
            <Field label="许可读取周期"><NumberInput value={plc.permit_poll_seconds} step={0.1} min={0.1} unit="秒" onChange={(v) => update((d) => { d.plc.permit_poll_seconds = v })} /></Field>
            <Field label="心跳周期"><NumberInput value={plc.heartbeat_interval_seconds} step={0.5} min={0.1} unit="秒" onChange={(v) => update((d) => { d.plc.heartbeat_interval_seconds = v })} /></Field>
          </div>
        </Collapse>
      </fieldset>
      <div className="plc-test">
        <button type="button" className="btn" disabled={testing} onClick={test}>{testing ? '连接中…' : '🔌 测试连接（只读）'}</button>
        {result && <span className={'msg ' + (result.ok ? 'ok' : 'error')}>{result.text}</span>}
      </div>
    </section>
  )
}
