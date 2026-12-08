import { useEffect, useState, type ReactNode } from 'react'

export function Field({ label, hint, children, wide }: { label: string; hint?: ReactNode; children: ReactNode; wide?: boolean }) {
  return (
    <div className={'field' + (wide ? ' wide' : '')}>
      <span className="field-label">{label}</span>
      {children}
      {hint && <small className="field-hint">{hint}</small>}
    </div>
  )
}

export function NumberInput({ value, onChange, step = 1, min, max, unit, integer, placeholder }: {
  value: number | null | undefined
  onChange: (value: number) => void
  step?: number
  min?: number
  max?: number
  unit?: string
  integer?: boolean
  placeholder?: string
}) {
  const [text, setText] = useState(value == null ? '' : String(value))
  useEffect(() => {
    if (value == null) setText('')
    else if (Number(text) !== value) setText(String(value))
  }, [value])
  const commit = (raw: string) => {
    setText(raw)
    if (raw.trim() === '' || raw === '-') return
    const parsed = integer ? parseInt(raw, 10) : parseFloat(raw)
    if (Number.isFinite(parsed)) onChange(parsed)
  }
  return (
    <span className="input-wrap">
      <input type="number" value={text} step={step} min={min} max={max} placeholder={placeholder}
        onChange={(e) => commit(e.target.value)} />
      {unit && <em>{unit}</em>}
    </span>
  )
}

export function TextInput({ value, onChange, placeholder }: {
  value: string | null | undefined
  onChange: (value: string) => void
  placeholder?: string
}) {
  return <input type="text" value={value ?? ''} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} />
}

export function Select<T extends string | number>({ value, options, onChange }: {
  value: T
  options: { value: T; label: string }[]
  onChange: (value: T) => void
}) {
  const index = options.findIndex((o) => o.value === value)
  return (
    <select value={index < 0 ? '' : String(index)} onChange={(e) => onChange(options[Number(e.target.value)].value)}>
      {index < 0 && <option value="">{String(value ?? '请选择')}</option>}
      {options.map((o, i) => <option key={String(o.value)} value={String(i)}>{o.label}</option>)}
    </select>
  )
}

export function Segmented<T extends string>({ value, options, onChange }: {
  value: T
  options: { value: T; label: string }[]
  onChange: (value: T) => void
}) {
  return (
    <span className="segmented">
      {options.map((o) => (
        <button type="button" key={o.value} className={o.value === value ? 'active' : ''} onClick={() => onChange(o.value)}>
          {o.label}
        </button>
      ))}
    </span>
  )
}

export function Switch({ checked, onChange, label }: { checked: boolean; onChange: (value: boolean) => void; label?: string }) {
  return (
    <span className="switch-row">
      <button type="button" role="switch" aria-checked={checked} className={'switch' + (checked ? ' on' : '')}
        onClick={() => onChange(!checked)}><i /></button>
      {label && <span>{label}</span>}
    </span>
  )
}

export function Slider({ value, onChange, min, max, step }: {
  value: number
  onChange: (value: number) => void
  min: number
  max: number
  step: number
}) {
  return (
    <span className="slider-row">
      <input type="range" value={value} min={min} max={max} step={step} onChange={(e) => onChange(Number(e.target.value))} />
      <NumberInput value={value} onChange={onChange} step={step} min={min} max={max} />
    </span>
  )
}

export function Collapse({ title, children, defaultOpen = false, note }: {
  title: string
  children: ReactNode
  defaultOpen?: boolean
  note?: string
}) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <div className={'collapse' + (open ? ' open' : '')}>
      <div role="button" tabIndex={0} className="collapse-head" onClick={() => setOpen(!open)}
        onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && setOpen(!open)}>
        <span className="chevron">{open ? '▾' : '▸'}</span>
        {title}
        {note && <small>{note}</small>}
      </div>
      {open && <div className="collapse-body">{children}</div>}
    </div>
  )
}
