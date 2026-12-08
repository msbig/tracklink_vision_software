import type { FrameMeta } from '../types'

export function FrameView({ src, meta, overlay = true, placeholder, onClick }: {
  src: string | null
  meta: FrameMeta | null
  overlay?: boolean
  placeholder?: string
  onClick?: () => void
}) {
  if (!src || !meta) {
    return <div className="frame-view empty"><span>{placeholder ?? '暂无画面'}</span></div>
  }
  const { width, height } = meta
  const font = Math.max(12, Math.round(Math.max(width, height) / 55))
  return (
    <div className={'frame-view' + (onClick ? ' clickable' : '')} onClick={onClick}>
      <img src={src} alt="检测画面" draggable={false} />
      {overlay && (meta.boxes?.length || meta.pairs?.length) ? (
        <svg viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="xMidYMid meet">
          {meta.boxes?.map((box, i) => {
            const bad = box.unexpected || box.flagged
            const top = box.points.reduce((a, b) => (b[1] < a[1] ? b : a))
            return (
              <g key={i} className={bad ? 'bad' : 'good'}>
                <polygon points={box.points.map((p) => p.join(',')).join(' ')} />
                <text x={top[0]} y={top[1] - font * 0.4} fontSize={font}>
                  {box.label} {(box.conf * 100).toFixed(0)}%
                </text>
              </g>
            )
          })}
          {meta.pairs?.map((pair, i) => {
            const mx = (pair.a[0] + pair.b[0]) / 2
            const my = (pair.a[1] + pair.b[1]) / 2
            return (
              <g key={'p' + i} className={'pair ' + (pair.bad ? 'bad' : 'good')}>
                <line x1={pair.a[0]} y1={pair.a[1]} x2={pair.b[0]} y2={pair.b[1]} />
                <circle cx={pair.a[0]} cy={pair.a[1]} r={font * 0.3} />
                <circle cx={pair.b[0]} cy={pair.b[1]} r={font * 0.3} />
                <text x={mx + font * 0.6} y={my} fontSize={font * 1.05}>
                  {pair.px < 0 ? `间隙 ${(-pair.px).toFixed(1)}px` : `重叠 ${pair.px.toFixed(1)}px`}
                </text>
              </g>
            )
          })}
        </svg>
      ) : null}
    </div>
  )
}
