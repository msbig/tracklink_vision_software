import type { LineState, RuntimeState } from './types'

export const RUNTIME_LABEL: Record<RuntimeState, string> = {
  stopped: '已停止',
  starting: '启动中',
  running: '检测中',
  stopping: '停止中',
  failed: '异常退出',
}

export const LINE_STATE_LABEL: Record<LineState, string> = {
  ok: '合格',
  ng: '不合格',
  waiting: '等待检测',
  recovering: '恢复中',
  paused: '暂停',
  fault: '故障',
  timeout: '超时',
}

export const VERDICT_LABEL: Record<string, string> = { ok: '合格', ng: 'NG', idle: '等待' }

const REASON_RULES: [RegExp, (...m: string[]) => string][] = [
  [/^Unexpected label: expected=(.+), detected=(.+)$/, (e, d) => `标签/方向不符：应为 ${e}，检测到 ${d}`],
  [/^Pair (\d+) ([XY]) separation too large: gap ([\d.]+) px(?: > ([\d.]+) px)?$/,
    (n, a, g, l) => `第 ${n} 对 ${a} 向间隙过大：${g} px${l ? `（允许 ≤ ${l} px）` : ''}`],
  [/^Pair (\d+) ([XY]) overlap too small: ([-\d.]+) px < ([-\d.]+) px$/,
    (n, a, v, l) => `第 ${n} 对 ${a} 向重叠不足：${v} px < ${l} px`],
  [/^Pair (\d+) ([XY]) overlap too large: ([-\d.]+) px > ([-\d.]+) px$/,
    (n, a, v, l) => `第 ${n} 对 ${a} 向重叠过大：${v} px > ${l} px`],
  [/^No target detected$/, () => '未检测到目标'],
  [/^worker exited(.*)$/, (rest) => `检测子进程退出${rest}`],
  [/^worker native call stalled \((\w+), ([\d.]+)s\)(.*)$/, (op, s, rest) => `相机 SDK 调用卡死（${op}，${s}s）${rest}`],
  [/^worker IPC closed(.*)$/, (rest) => `检测子进程通信中断${rest}`],
  [/^worker (?:start|restart) failed: (.*)$/, (e) => `检测子进程启动失败：${e}`],
  [/^inspection NG$/, () => '判定 NG'],
  [/^OK$/, () => '合格'],
]

export function translateReason(reason: string): string {
  for (const [pattern, build] of REASON_RULES) {
    const match = reason.match(pattern)
    if (match) return build(...match.slice(1))
  }
  return reason
}

export function splitReasons(reason: string): string[] {
  return reason ? reason.split('; ').map(translateReason) : []
}

export function clock(seconds: number | null | undefined, withDate = false): string {
  if (!seconds) return '—'
  const d = new Date(seconds * 1000)
  const time = d.toLocaleTimeString('zh-CN', { hour12: false })
  if (!withDate) return time
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${time}`
}

export function duration(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = s % 60
  return h ? `${h} 时 ${m} 分` : m ? `${m} 分 ${sec} 秒` : `${sec} 秒`
}

export function ago(seconds: number | null | undefined, now: number): string {
  if (!seconds) return '—'
  const diff = Math.max(0, now - seconds)
  if (diff < 1) return '刚刚'
  if (diff < 60) return `${diff.toFixed(0)} 秒前`
  return `${Math.floor(diff / 60)} 分钟前`
}

export function lineName(lines: { line_id: string; display_name?: string }[] | undefined, id: string): string {
  const line = lines?.find((item) => item.line_id === id)
  return line?.display_name || id
}
