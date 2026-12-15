import type { DiscussPoint, PeriodMetrics, Platform, PlatformData, Snapshot, TopicRow } from '@/types'
import { deriveRows, mergeSnapshots, stripRetrySamples } from './timeseries'
import type { DiscussSeriesInput } from './timeseries'

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function numberOrNull(value: unknown): number | null {
  if (typeof value !== 'number' && typeof value !== 'string') return null
  if (typeof value === 'string' && !value.trim()) return null
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

function text(value: unknown): string {
  return typeof value === 'string' || typeof value === 'number' ? String(value).trim() : ''
}

function firstNumber(row: Record<string, unknown>, ...keys: string[]): number | null {
  for (const key of keys) {
    const value = numberOrNull(row[key])
    if (value != null) return value
  }
  return null
}

function toPeriodMetrics(value: unknown): PeriodMetrics | null {
  if (!isRecord(value)) return null
  return {
    h1: firstNumber(value, 'h1'),
    h1qoq: firstNumber(value, 'h1qoq', 'h1_qoq'),
    d1: firstNumber(value, 'd1'),
    qoq: firstNumber(value, 'qoq'),
    d7: firstNumber(value, 'd7'),
    d7qoq: firstNumber(value, 'd7qoq', 'd7_qoq'),
  }
}

function records(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value) ? value.filter(isRecord) : []
}

function toSnapshot(raw: unknown, platform: Platform): Snapshot | null {
  if (Array.isArray(raw)) {
    const ts = numberOrNull(raw[0])
    const value = numberOrNull(raw[1])
    if (ts == null || value == null) return null
    const snapshot: Snapshot = { ts, value }
    if (raw.length > 2) snapshot.secondary = numberOrNull(raw[2])
    const source = numberOrNull(raw[3])
    if (source != null) snapshot.source = source
    return snapshot
  }
  if (!isRecord(raw)) return null
  const ts = firstNumber(raw, 'ts', 'time', 'at')
  const value = firstNumber(raw, 'value', 'views')
  if (ts == null || value == null) return null
  const snapshot: Snapshot = { ts, value }
  const secondary = Object.prototype.hasOwnProperty.call(raw, 'secondary')
    ? raw.secondary
    : platform === 'dy' ? raw.users : (raw.discusses ?? raw.web_discusses)
  if (secondary !== undefined) snapshot.secondary = numberOrNull(secondary)
  const source = numberOrNull(raw.source)
  if (source != null) snapshot.source = source
  return snapshot
}

function toSnapshots(raw: unknown, platform: Platform): Snapshot[] {
  if (!Array.isArray(raw)) return []
  return raw
    .map(item => toSnapshot(item, platform))
    .filter((item): item is Snapshot => item !== null)
    .sort((a, b) => a.ts - b.ts)
}

function entryId(entry: Record<string, unknown>, platform: Platform): string {
  return platform === 'dy'
    ? text(entry.ch_id) || text(entry.id) || text(entry.page_id)
    : text(entry.page_id) || text(entry.id) || text(entry.ch_id)
}

function entrySnapshots(entry: unknown, platform: Platform): unknown {
  if (Array.isArray(entry)) return entry
  if (!isRecord(entry)) return null
  if (platform === 'dy') return entry.points ?? entry.snaps ?? entry.history ?? null
  return entry.snaps ?? entry.points ?? entry.history ?? null
}

function normalizeHistory(raw: unknown, platform: Platform): Record<string, Snapshot[]> {
  const body = isRecord(raw) && Object.prototype.hasOwnProperty.call(raw, 'series') ? raw.series : raw
  const output: Record<string, Snapshot[]> = {}
  if (Array.isArray(body)) {
    for (const item of body) {
      if (!isRecord(item)) continue
      const id = entryId(item, platform)
      if (!id) continue
      output[id] = toSnapshots(entrySnapshots(item, platform), platform)
    }
    return output
  }
  if (!isRecord(body)) return output
  for (const [key, item] of Object.entries(body)) {
    const id = isRecord(item) ? entryId(item, platform) || key : key
    if (!id) continue
    output[id] = toSnapshots(entrySnapshots(item, platform), platform)
  }
  return output
}

export function normalizeDyHistory(raw: unknown): Record<string, Snapshot[]> {
  return normalizeHistory(raw, 'dy')
}

export function normalizeXhsHistory(raw: unknown): Record<string, Snapshot[]> {
  return normalizeHistory(raw, 'xhs')
}

export interface NormalizedXhsSeries {
  history: Record<string, Snapshot[]>
  discuss: Record<string, DiscussPoint[]>
}

function toDiscussPoint(raw: unknown): DiscussPoint | null {
  if (Array.isArray(raw)) {
    const ts = numberOrNull(raw[0])
    const value = numberOrNull(raw[1])
    return ts == null || value == null ? null : { ts, value }
  }
  if (!isRecord(raw)) return null
  const ts = firstNumber(raw, 'ts', 'time', 'at')
  const value = firstNumber(raw, 'value', 'discuss')
  if (ts == null || value == null) return null
  const point: DiscussPoint = { ts, value }
  const displayText = text(raw.displayText ?? raw.discuss_text)
  if (displayText) point.displayText = displayText
  const origin = text(raw.origin)
  if (origin) point.origin = origin
  const precision = firstNumber(raw, 'precision')
  if (precision != null) point.precision = precision
  if (typeof raw.capped === 'boolean') point.capped = raw.capped
  return point
}

function toDiscussPoints(raw: unknown): DiscussPoint[] {
  if (!Array.isArray(raw)) return []
  return raw.map(toDiscussPoint)
    .filter((point): point is DiscussPoint => point !== null)
    .sort((a, b) => a.ts - b.ts)
}

/** XHS series carries web-note snaps and App-discussion rounds in separate fields. */
export function normalizeXhsSeries(raw: unknown): NormalizedXhsSeries {
  const history = normalizeXhsHistory(raw)
  const body = isRecord(raw) && Object.prototype.hasOwnProperty.call(raw, 'series') ? raw.series : raw
  const discuss: Record<string, DiscussPoint[]> = {}
  const add = (key: string, entry: Record<string, unknown>) => {
    const id = entryId(entry, 'xhs') || key
    if (id) discuss[id] = toDiscussPoints(entry.discuss_points)
  }
  if (Array.isArray(body)) {
    for (const entry of body) if (isRecord(entry)) add('', entry)
  } else if (isRecord(body)) {
    for (const [key, entry] of Object.entries(body)) if (isRecord(entry)) add(key, entry)
  }
  return { history, discuss }
}

function normalizeDiscuss(discuss: DiscussSeriesInput | undefined): Record<string, DiscussPoint[]> | undefined {
  if (!discuss) return undefined
  const output: Record<string, DiscussPoint[]> = {}
  for (const [id, points] of Object.entries(discuss)) output[id] = toDiscussPoints(points)
  return output
}

function categoriesOf(topic: Record<string, unknown>, category: string): string[] {
  const raw = Array.isArray(topic.categories) ? topic.categories : topic.cats
  const categories = Array.isArray(raw) ? raw.map(text).filter(Boolean) : []
  return categories.length ? categories : [category]
}

function localRow(topic: Record<string, unknown>, platform: Platform): TopicRow {
  const id = text(topic.ch_id) || text(topic.page_id) || text(topic.id)
  const category = text(topic.category) || text(topic.cat) || '未分类'
  const row: TopicRow = {
    platform,
    id,
    name: text(topic.name) || id,
    category,
    categories: categoriesOf(topic, category),
    value: firstNumber(topic, 'value', 'views'),
    // 第二列：抖音是参与人数；小红书是笔记数（官方字段 discuss_num，接口里历史键名 discusses）
    secondary: firstNumber(
      topic,
      platform === 'dy' ? 'users' : 'discusses',
      'secondary',
      ...(platform === 'xhs' ? ['web_discusses'] : []),
    ),
    ts: firstNumber(topic, 'ts', 'time', 'at'),
    count: firstNumber(topic, 'count', 'n') ?? 0,
    d1: firstNumber(topic, 'd1'),
    d12: firstNumber(topic, 'd12'),
    d7: firstNumber(topic, 'd7'),
    h1: firstNumber(topic, 'h1'),
    du1: firstNumber(topic, 'du1'),
    span1: firstNumber(topic, 'span1'),
    span12: firstNumber(topic, 'span12'),
    span7: firstNumber(topic, 'span7'),
    d1Prev: firstNumber(topic, 'd1Prev', 'd1_prev'),
    spanPrev: firstNumber(topic, 'spanPrev', 'span_prev'),
    qoq: firstNumber(topic, 'qoq'),
    qoqDelta: firstNumber(topic, 'qoqDelta', 'qoq_delta'),
    usersMetrics: toPeriodMetrics(topic.usersMetrics ?? topic.users_metrics ?? topic.discussesMetrics ?? topic.discusses_metrics),
    discussAppMetrics: toPeriodMetrics(topic.discussAppMetrics ?? topic.discuss_app_metrics),
    d12qoq: firstNumber(topic, 'd12qoq'),
    d12qoqDelta: firstNumber(topic, 'd12qoqDelta', 'd12qoq_delta'),
    d7qoq: firstNumber(topic, 'd7qoq', 'd7_qoq'),
    d7qoqDelta: firstNumber(topic, 'd7qoqDelta', 'd7qoq_delta'),
    h1qoq: firstNumber(topic, 'h1qoq'),
    h1qoqDelta: firstNumber(topic, 'h1qoqDelta', 'h1qoq_delta'),
  }
  if (platform === 'xhs') {
    // 笔记数没有独立快照序列时，退回后端给的 du1（24 小时笔记数增量），至少能按 24h 排
    if (!row.usersMetrics && row.du1 != null) {
      row.usersMetrics = { h1: null, h1qoq: null, d1: row.du1, qoq: null, d7: null, d7qoq: null }
    }
    row.discussApp = firstNumber(topic, 'discussApp', 'discuss_app')
    row.discussAppAt = firstNumber(topic, 'discussAppAt', 'discuss_app_at')
    const displayText = text(topic.discussAppText ?? topic.discuss_app_text)
    if (displayText) row.discussAppText = displayText
    const capped = topic.discussAppCapped ?? topic.discuss_app_capped
    if (typeof capped === 'boolean') row.discussAppCapped = capped
    const precision = firstNumber(topic, 'discussAppPrecision', 'discuss_app_precision')
    if (precision != null) row.discussAppPrecision = precision
  }
  return row
}

export function normalizeLocalState(raw: unknown, platform: Platform): PlatformData {
  const body = isRecord(raw) ? raw : {}
  const source = Array.isArray(body.topics) ? body : isRecord(body.data) ? body.data : body
  const rawTopics = Array.isArray(source.topics) ? source.topics : []
  const topics = rawTopics.every(isRecord) ? rawTopics as Record<string, unknown>[] : records(rawTopics)
  const meta = isRecord(source.meta) ? source.meta : {}
  const history = source.history == null ? {} : normalizeHistory(source.history, platform)
  const discuss = source.discuss == null
    ? undefined
    : normalizeDiscuss(source.discuss as DiscussSeriesInput)
  return {
    platform,
    topics,
    rows: topics.map(topic => localRow(topic, platform)),
    history,
    ...(discuss ? { discuss } : {}),
    meta,
    loadedAt: firstNumber(source, 'loadedAt') ?? firstNumber(meta, 'loadedAt') ?? Date.now() / 1000,
    cached: source.cached === true || meta.cached === true,
  }
}

/**
 * Strip same-hour cloud retries from an already normalized dataset. Offline
 * caches written before the collector dropped retries keep the mixed history,
 * so the display path cleans them instead of showing 16:35 next to 16:01.
 */
export function stripRetryHistory(data: PlatformData): PlatformData {
  const history: Record<string, Snapshot[]> = {}
  for (const [id, points] of Object.entries(data.history ?? {})) {
    history[id] = stripRetrySamples(points)
  }
  const discuss: Record<string, DiscussPoint[]> = {}
  for (const [id, points] of Object.entries(data.discuss ?? {})) {
    discuss[id] = stripRetrySamples(points)
  }
  return {
    ...data,
    history,
    ...(data.discuss ? { discuss } : {}),
  }
}

export function normalizeMirrorDataset(
  topics: Record<string, unknown>[],
  history: Record<string, unknown>,
  platform: Platform,
  discuss?: DiscussSeriesInput,
  meta: Record<string, unknown> = {},
): PlatformData {
  const normalizedHistory = normalizeHistory(history, platform)
  for (const id of Object.keys(normalizedHistory)) {
    normalizedHistory[id] = stripRetrySamples(normalizedHistory[id])
  }
  const normalizedDiscuss = normalizeDiscuss(discuss)
  if (normalizedDiscuss) {
    for (const id of Object.keys(normalizedDiscuss)) {
      normalizedDiscuss[id] = stripRetrySamples(normalizedDiscuss[id])
    }
  }
  return {
    platform,
    topics,
    rows: deriveRows(topics, normalizedHistory, platform, discuss),
    history: normalizedHistory,
    ...(normalizedDiscuss ? { discuss: normalizedDiscuss } : {}),
    meta,
    loadedAt: firstNumber(meta, 'loadedAt') ?? Date.now() / 1000,
    cached: meta.cached === true,
  }
}

/** Merge a state/bulk response with detail histories instead of replacing them. */
export function mergePlatformData(
  current: PlatformData | null | undefined,
  incoming: PlatformData,
): PlatformData {
  if (!current) return incoming
  const history: Record<string, Snapshot[]> = { ...current.history }
  for (const [id, points] of Object.entries(incoming.history ?? {})) {
    history[id] = mergeSnapshots(history[id], points)
  }
  const hasDiscuss = current.discuss !== undefined || incoming.discuss !== undefined
  const discuss: Record<string, DiscussPoint[]> = { ...(current.discuss ?? {}) }
  for (const [id, points] of Object.entries(incoming.discuss ?? {})) {
    discuss[id] = mergeSnapshots(discuss[id], points)
  }
  return {
    ...incoming,
    topics: incoming.topics ?? current.topics,
    rows: incoming.rows ?? current.rows,
    history,
    ...(hasDiscuss ? { discuss } : {}),
    meta: { ...(current.meta ?? {}), ...(incoming.meta ?? {}) },
  }
}
