export type Backend = 'mvs' | 'opencv' | 'images'
export type EmptyPolicy = 'ok' | 'idle' | 'ng'

export interface CameraCfg {
  backend: Backend
  ip?: string
  user_set?: string | null
  sdk_python_path?: string | null
  grab_timeout_ms?: number
  reconnect_seconds?: number
  grab_api?: string
  source?: string | number
  fps?: number
  api?: string
  [key: string]: unknown
}

export interface LineCfg {
  line_id: string
  display_name?: string
  enabled: boolean
  camera: CameraCfg
  model: { path: string; imgsz: number; confidence: number; device: string | number }
  inspection: {
    expected_label: string
    minimum_overlap_px: number
    maximum_overlap_px: number | null
    overlap_axis: 'x'
  }
  runtime: {
    max_inference_fps: number
    show_window: boolean
    save_ng_images: boolean
    ng_output_dir: string
    empty_frame_policy: EmptyPolicy
  }
}

export interface PlcCfg {
  ip: string
  rack: number
  slot: number
  connection_type: number
  db_number: number
  result_byte_offset: number
  heartbeat_byte_offset: number
  permit_byte_offset: number
  poll_seconds: number
  permit_poll_seconds: number
  heartbeat_interval_seconds: number
}

export interface Settings {
  station?: { name?: string }
  supervisor: {
    enable_plc: boolean
    state_timeout_seconds: number
    first_result_timeout_seconds: number
    worker_restart_max: number
    worker_recovery_seconds?: number
    [key: string]: unknown
  }
  plc: PlcCfg
  lines: LineCfg[]
}

export interface SettingsMeta {
  models: string[]
  classes: Record<string, string[] | null>
}

export interface ValidationResult {
  ok: boolean
  errors: string[]
  warnings: string[]
  meta?: SettingsMeta
}

export interface OverlayBox {
  points: [number, number][]
  label: string
  conf: number
  unexpected: boolean
  flagged: boolean
}

export interface OverlayPair {
  a: [number, number]
  b: [number, number]
  px: number
  bad: boolean
}

export interface FrameMeta {
  stamp: number
  width: number
  height: number
  frame?: number
  generation?: number
  verdict?: 'ok' | 'ng' | 'idle'
  reasons?: string[]
  inference_ms?: number
  grab_ms?: number
  expected?: string
  boxes?: OverlayBox[]
  pairs?: OverlayPair[]
  permit?: boolean
  detected?: boolean
  source_width?: number
  source_height?: number
  elapsed_ms?: number
  saved_raw?: string
  saved_result?: string
}

export type LineState = 'ok' | 'ng' | 'waiting' | 'recovering' | 'paused' | 'fault' | 'timeout'

export interface StatusLine {
  id: string
  label: string
  reason: string
  state?: LineState
  frame: number | null
  stamp: number | null
  ms: number | null
  detections?: number | null
}

export interface Status {
  time: number
  generation: number
  result: 'IDLE' | 'OK' | 'NG'
  lines: StatusLine[]
  plc: boolean
  permit: boolean
  hold_ng?: boolean
  link_ok?: boolean
  plc_link?: {
    online: boolean
    permit: boolean
    heartbeat: number
    heartbeat_age: number | null
    last_result: number | null
    last_error: string
    reconnects: number
  }
}

export type RuntimeState = 'stopped' | 'starting' | 'running' | 'stopping' | 'failed'

export interface LineStats {
  total: number
  ok: number
  ng: number
  idle: number
  last_ng: number | null
  inference_ms: number | null
}

export interface ResultRecord {
  time: number
  line: string
  frame: number
  generation: number
  verdict: 'ok' | 'ng' | 'idle'
  detections: number
  inference_ms: number
  reasons: string[]
  image: string | null
}

export interface EventItem {
  time: number
  kind: string
  detail: string
}

export interface LogLine {
  seq: number
  time: number
  source: string
  text: string
}

export interface LivePayload {
  server_time: number
  runtime: {
    state: RuntimeState
    message: string
    pid: number | null
    started_at: number | null
    stopped_at: number | null
    exit_code: number | null
    session: string | null
    lines: string[]
    plc_enabled: boolean
  }
  status: Status | null
  status_fresh: boolean
  frames: Record<string, { result: FrameMeta | null; live: FrameMeta | null }>
  stats: Record<string, LineStats>
  ng_records: ResultRecord[]
  events: EventItem[]
  log_seq: number
  logs: LogLine[]
}
