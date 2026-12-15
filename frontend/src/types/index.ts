export type Platform = 'dy' | 'xhs'
export type ApiMode = 'auto' | 'local' | 'mirror' | 'github'
// 小红书 view=浏览量、secondary=笔记数、discussApp=讨论量；抖音 value=播放量、secondary=参与人数
export type DataMetric = 'd1' | 'd12' | 'd7' | 'd7qoq' | 'h1' | 'value' | 'users' | 'qoq' | 'h1qoq' | 'discussApp'
export type CrossMetric = 'd1' | 'd12' | 'd7'
export type ChartMode = 'compare' | 'timeline' | 'curve' | 'category'

export interface Snapshot {
  ts: number
  value: number
  secondary?: number | null
  source?: number
}

export interface DiscussPoint {
  ts: number
  value: number
  /** Raw mirror display metadata; optional so existing numeric consumers remain compatible. */
  displayText?: string
  origin?: string
  precision?: number
  capped?: boolean
}

export interface PeriodMetrics {
  h1: number | null
  h1qoq: number | null
  d1: number | null
  qoq: number | null
  d7: number | null
  d7qoq: number | null
}

export interface TopicRow {
  platform: Platform
  id: string
  name: string
  category: string
  categories: string[]
  value: number | null
  /** 抖音=参与人数；小红书=笔记数 */
  secondary: number | null
  /** 小红书=讨论量（App 讨论），独立于笔记数 */
  discussApp?: number | null
  discussAppAt?: number | null
  discussAppText?: string
  discussAppCapped?: boolean
  discussAppPrecision?: number
  usersMetrics?: PeriodMetrics | null
  discussAppMetrics?: PeriodMetrics | null
  ts: number | null
  count: number
  d1: number | null
  d12: number | null
  d7: number | null
  h1: number | null
  du1?: number | null
  span1?: number | null
  span12?: number | null
  span7?: number | null
  d1Prev?: number | null
  spanPrev?: number | null
  qoq: number | null
  qoqDelta?: number | null
  d12qoq?: number | null
  d12qoqDelta?: number | null
  d7qoq?: number | null
  d7qoqDelta?: number | null
  h1qoq?: number | null
  h1qoqDelta?: number | null
}

export interface PlatformData {
  platform: Platform
  topics: Record<string, unknown>[]
  rows: TopicRow[]
  history: Record<string, Snapshot[]>
  discuss?: Record<string, DiscussPoint[]>
  meta: Record<string, unknown>
  loadedAt: number
  cached?: boolean
}

export interface CrossSide {
  name: string
  id: string
  categories: string[]
  value: number | null
  delta: number | null
  rate: number | null
  span: number | null
  ts: number | null
}

export interface CrossRow {
  name: string
  categories: string[]
  dy: CrossSide | null
  xhs: CrossSide | null
  both: boolean
  score: number | null
  maxRate: number | null
  leading: string
  gap: number | null
  latest: number | null
  complete: boolean
  metric: CrossMetric
  rank: number
}

export interface ChartSeries {
  id: string
  name: string
  platform: Platform
  points: { ts: number; value: number }[]
  color?: string
  dashed?: boolean
  secondary?: boolean
  /** 线尾标识文案（如日期）；缺省用 name */
  tagLabel?: string
  /** 导出图图例文案（带周末标注）；缺省用 tagLabel || name */
  exportLabel?: string
}

// 分类图的时间范围（三选一，都不给 = 最新滚动 24 小时）
export interface CategoryWindow {
  date?: string
  hours?: number
  start?: string
  end?: string
}

export interface ChartOptions {
  modes: { id: ChartMode; label: string; desc?: string }[]
  metrics: { id: string; label: string; short?: string; kind?: string }[]
  steps: number[]
  formats: string[]
  colors: Record<Platform, string>
  labels: Record<Platform, string>
  defaults: Record<string, unknown>
  topics: unknown[]
  categories?: { name: string; count: number }[]
  category_dates?: string[]
  dates: string[]
  counts: Record<string, number>
}

export interface AnomalyReport {
  ok: boolean
  items: unknown[]
  shorts: unknown[]
  drops: unknown[]
  [key: string]: unknown
}

export interface SearchResult {
  platform: Platform
  id: string
  name: string
  category?: string
}

export interface AppSettings {
  mode: ApiMode
  token: string
  repo: string
  pwaDataBase: string
}

export interface AddTopicInput {
  name?: string
  dyName?: string
  xhsName?: string
  dy?: string
  xhs?: string
  category: string
  categories?: string[]
  force?: boolean
}

export interface RunStatus {
  ok?: boolean
  found?: boolean
  run_id?: string | number
  run_url?: string
  dispatched?: boolean
  status?: string
  conclusion?: string | null
  created_at?: string
  [key: string]: unknown
}
