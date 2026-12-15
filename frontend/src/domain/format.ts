const DASH = '—'

export type NumberUnit = 'auto' | 'wan'

function finite(value: number | null | undefined): number | null {
  return value != null && Number.isFinite(value) ? value : null
}

function grouped(value: number, digits: number): string {
  return value.toLocaleString('en-US', { maximumFractionDigits: digits })
}

function scaledNumber(value: number, places: number, unit: NumberUnit): string {
  if (unit === 'wan') {
    if (value === 0) return '0'
    if (Math.abs(value) < 1e4) return grouped(value, places)
    const wanPlaces = Math.max(1, places)
    return grouped(value / 1e4, wanPlaces) + ' 万'
  }
  const absolute = Math.abs(value)
  if (absolute >= 1e12) return grouped(value / 1e12, Math.max(1, places)) + ' 万亿'
  if (absolute >= 1e8) return grouped(value / 1e8, Math.max(1, places)) + ' 亿'
  if (absolute >= 1e4) return grouped(value / 1e4, Math.max(1, places)) + ' 万'
  return grouped(value, places)
}

export function compactNumber(
  value: number | null | undefined,
  digits = 1,
  unit: NumberUnit = 'auto',
): string {
  const number = finite(value)
  if (number == null) return DASH
  const places = Number.isFinite(digits) ? Math.max(0, Math.min(20, Math.floor(digits))) : 1
  return scaledNumber(number, places, unit)
}

export function formatNumber(
  value: number | null | undefined,
  digits = 0,
  unit: NumberUnit = 'auto',
): string {
  const number = finite(value)
  if (number == null) return DASH
  const places = Number.isFinite(digits) ? Math.max(0, Math.min(20, Math.floor(digits))) : 0
  return scaledNumber(number, places, unit)
}

export function formatPercent(
  value: number | null | undefined,
  signed = true,
): string {
  const number = finite(value)
  if (number == null) return DASH
  const sign = number < 0 ? '−' : signed && number > 0 ? '+' : ''
  return sign + Math.abs(number).toFixed(1) + '%'
}

function localDate(ts: number | null | undefined): Date | null {
  const value = finite(ts)
  if (value == null) return null
  const date = new Date(value * 1000)
  return Number.isFinite(date.getTime()) ? date : null
}

function pad(value: number): string {
  return String(value).padStart(2, '0')
}

export function formatDateTime(ts: number | null | undefined): string {
  const date = localDate(ts)
  if (!date) return DASH
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export function formatClock(ts: number | null | undefined): string {
  const date = localDate(ts)
  return date ? `${pad(date.getHours())}:${pad(date.getMinutes())}` : DASH
}

export function formatDuration(hours: number | null | undefined): string {
  const value = finite(hours)
  if (value == null) return DASH
  const absolute = Math.abs(value)
  if (absolute < 1) return `${Math.round(absolute * 60)} 分钟`
  return `${value.toFixed(1)} 小时`
}

export function csvCell(value: unknown): string {
  if (value == null) return ''
  const text = String(value)
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text
}

export function downloadText(
  filename: string,
  text: string,
  mime = 'text/plain;charset=utf-8',
): boolean {
  if (
    typeof document === 'undefined' || typeof Blob === 'undefined' ||
    typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function'
  ) return false
  try {
    const blob = new Blob([text], { type: mime })
    const href = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = href
    anchor.download = filename
    anchor.style.display = 'none'
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    setTimeout(() => URL.revokeObjectURL(href), 1000)
    return true
  } catch {
    return false
  }
}
