import type { CrossMetric, CrossRow, CrossSide, DataMetric, PlatformData, TopicRow } from '@/types'

export const CROSS_METRICS = {
  d1: { label: '24小时', short: '24h', deltaKey: 'd1', spanKey: 'span1' },
  d12: { label: '12小时', short: '12h', deltaKey: 'd12', spanKey: 'span12' },
  d7: { label: '7天', short: '7d', deltaKey: 'd7', spanKey: 'span7' },
} as const satisfies Record<CrossMetric, {
  label: string
  short: string
  deltaKey: 'd1' | 'd12' | 'd7'
  spanKey: 'span1' | 'span12' | 'span7'
}>

export type CrossSort = 'avg' | 'max' | 'dy' | 'xhs'

export interface CrossRankOptions {
  metric?: CrossMetric
  sort?: CrossSort
  bothOnly?: boolean
  q?: string
  cat?: string
}

export type TopicSort = 'name' | DataMetric | 'asc' | 'desc'

export interface TopicFilterOptions {
  q?: string
  cat?: string
  metric?: DataMetric | 'name'
  sort?: TopicSort
}

type RowsData = Pick<PlatformData, 'rows'> | null | undefined

function finite(value: unknown): number | null {
  if (typeof value !== 'number' && typeof value !== 'string') return null
  if (typeof value === 'string' && !value.trim()) return null
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

function categoriesOf(row: TopicRow): string[] {
  const raw = Array.isArray(row.categories) && row.categories.length ? row.categories : [row.category]
  return [...new Set(raw.map(value => String(value || '未分类').trim()).filter(Boolean))]
}

function bestByName(data: RowsData): Map<string, TopicRow> {
  const best = new Map<string, TopicRow>()
  for (const row of data?.rows ?? []) {
    const name = String(row.name || '').trim()
    if (!name) continue
    const old = best.get(name)
    const value = finite(row.value)
    const ts = finite(row.ts)
    if (!old) {
      best.set(name, row)
      continue
    }
    const oldValue = finite(old.value)
    const oldTs = finite(old.ts)
    // 重名不合计：先取总量最高，再取采样更新的一条。
    if (
      (value ?? -Infinity) > (oldValue ?? -Infinity) ||
      (value === oldValue && (ts ?? -Infinity) > (oldTs ?? -Infinity))
    ) best.set(name, row)
  }
  return best
}

function sideOf(row: TopicRow, metric: CrossMetric): CrossSide {
  const definition = CROSS_METRICS[metric]
  const value = finite(row.value)
  const delta = finite(row[definition.deltaKey])
  return {
    name: String(row.name || '').trim(),
    id: row.id,
    categories: categoriesOf(row),
    value,
    delta,
    rate: delta != null && value != null && value > 0 ? delta / value * 100 : null,
    span: finite(row[definition.spanKey]),
    ts: finite(row.ts),
  }
}

export function crossPlatformRankRows(
  dyData: RowsData,
  xhsData: RowsData,
  options: CrossRankOptions = {},
): CrossRow[] {
  const metric = CROSS_METRICS[options.metric ?? 'd1'] ? options.metric ?? 'd1' : 'd1'
  const sort: CrossSort = options.sort && ['avg', 'max', 'dy', 'xhs'].includes(options.sort)
    ? options.sort
    : 'avg'
  const bothOnly = options.bothOnly !== false
  const query = String(options.q ?? '').trim().toLowerCase()
  const category = String(options.cat ?? '').trim()
  const dy = bestByName(dyData)
  const xhs = bestByName(xhsData)
  const names = [...new Set([...dy.keys(), ...xhs.keys()])]
  const rows: CrossRow[] = []

  for (const name of names) {
    const dyRow = dy.get(name)
    const xhsRow = xhs.get(name)
    const both = dyRow !== undefined && xhsRow !== undefined
    if (bothOnly && !both) continue
    const d = dyRow ? sideOf(dyRow, metric) : null
    const x = xhsRow ? sideOf(xhsRow, metric) : null
    const categories = [...new Set([...(d?.categories ?? []), ...(x?.categories ?? [])])]
    if (category && !categories.includes(category)) continue
    if (query) {
      const haystack = [name, d?.id, x?.id, ...categories].filter(Boolean).join(' ').toLowerCase()
      if (!haystack.includes(query)) continue
    }
    const rates = [d?.rate, x?.rate].filter((rate): rate is number => rate != null)
    const bothRates = d?.rate != null && x?.rate != null
    const timestamps = [d?.ts, x?.ts].filter((ts): ts is number => ts != null)
    rows.push({
      name,
      categories,
      dy: d,
      xhs: x,
      both,
      score: rates.length ? rates.reduce((sum, rate) => sum + rate, 0) / rates.length : null,
      maxRate: rates.length ? Math.max(...rates) : null,
      leading: !bothRates ? '' : d?.rate === x?.rate ? '持平' : (d?.rate ?? 0) > (x?.rate ?? 0) ? '抖音' : '小红书',
      gap: bothRates ? Math.abs((d?.rate ?? 0) - (x?.rate ?? 0)) : null,
      latest: timestamps.length ? Math.max(...timestamps) : null,
      complete: rates.length === 2,
      metric,
      rank: 0,
    })
  }

  const sortValue = (row: CrossRow): number | null => {
    if (sort === 'avg') return row.score
    if (sort === 'max') return row.maxRate
    return row[sort]?.delta ?? null
  }
  rows.sort((a, b) => {
    const av = sortValue(a)
    const bv = sortValue(b)
    if (av == null && bv != null) return 1
    if (bv == null && av != null) return -1
    if (av != null && bv != null && av !== bv) return bv - av
    return a.name.localeCompare(b.name, 'zh-CN')
  })
  rows.forEach((row, index) => { row.rank = index + 1 })
  return rows
}

const TOPIC_SORT_KEYS: TopicSort[] = ['name', 'value', 'd1', 'd12', 'd7', 'd7qoq', 'h1', 'qoq', 'h1qoq', 'users', 'discussApp']

function isTopicSortKey(value: TopicSort): value is 'name' | DataMetric {
  return value !== 'asc' && value !== 'desc' && TOPIC_SORT_KEYS.includes(value)
}

function compareDescending(a: number | null, b: number | null): number {
  if (a == null && b == null) return 0
  if (a == null) return 1
  if (b == null) return -1
  return b - a
}

function compareAscending(a: number | null, b: number | null): number {
  if (a == null && b == null) return 0
  if (a == null) return 1
  if (b == null) return -1
  return a - b
}

function topicMetric(row: TopicRow, key: DataMetric): number | null {
  // 类型统一用 secondary；users 是抖音参与人数排序时的业务别名。
  if (key === 'users') return finite(row.secondary)
  if (key === 'discussApp') return finite(row.discussApp)
  return finite(row[key])
}

export function filterTopicRows(
  rows: readonly TopicRow[],
  options: TopicFilterOptions = {},
): TopicRow[] {
  const query = String(options.q ?? '').trim().toLowerCase()
  const category = String(options.cat ?? '').trim()
  const filtered = rows.filter(row => {
    if (category && !row.categories.includes(category)) return false
    if (query && !row.name.toLowerCase().includes(query) && !row.id.toLowerCase().includes(query)) return false
    return true
  })
  const requested = options.sort
  const candidate = requested === 'asc' || requested === 'desc'
    ? options.metric ?? 'd1'
    : requested ?? options.metric ?? 'd1'
  const key: 'name' | DataMetric = isTopicSortKey(candidate) ? candidate : 'd1'
  const direction = requested === 'asc'
    ? 'asc'
    : requested === 'desc'
      ? 'desc'
      : key === 'name' ? 'asc' : 'desc'

  filtered.sort((a, b) => {
    if (key === 'name') {
      const result = a.name.localeCompare(b.name, 'zh-CN')
      return direction === 'asc' ? result : -result
    }
    const primary = direction === 'asc'
      ? compareAscending(topicMetric(a, key), topicMetric(b, key))
      : compareDescending(topicMetric(a, key), topicMetric(b, key))
    if (primary !== 0) return primary
    if (direction === 'asc') return a.name.localeCompare(b.name, 'zh-CN')
    const ties: ('h1' | 'd1' | 'value')[] = ['h1', 'd1', 'value']
    for (const tie of ties) {
      if (tie === key) continue
      const compared = compareDescending(a[tie], b[tie])
      if (compared !== 0) return compared
    }
    return a.name.localeCompare(b.name, 'zh-CN')
  })
  return filtered
}
