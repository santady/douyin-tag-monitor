import type { DiscussPoint, PeriodMetrics, Platform, Snapshot, TopicRow } from '@/types'

export type SnapshotTuple = readonly [ts: number, value: number, secondary?: number | null, source?: number]
export type SnapshotLike = Snapshot | SnapshotTuple
export type DiscussSeriesInput = Record<string, readonly SnapshotLike[]>
export type DeltaResult = readonly [number | null, number | null]

export interface QoqResult {
  d1: number | null
  span1: number | null
  d1Prev: number | null
  spanPrev: number | null
  qoq: number | null
  qoqDelta: number | null
}

export interface H1QoqResult {
  h1: number | null
  hspan: number | null
  h1Prev: number | null
  hspanPrev: number | null
  h1qoq: number | null
  h1qoqDelta: number | null
}

export interface DerivedTopicRow extends TopicRow {
  hspan: number | null
  hspanPrev: number | null
  h1Prev: number | null
  uspan1: number | null
  d12Prev: number | null
  span12Prev: number | null
}

const HOUR = 3600
const DAY = 86400

/**
 * 采样时刻归档到所属整点档：采集器 HH:01 采样即 HH 点档读数。
 * 档位、自然日、日界判断统一用归档时刻；坐标和提示仍用真实采样时刻。
 */
export function hourSlotTs(ts: number): number {
  const date = new Date(ts * 1000)
  date.setMinutes(0, 0, 0)
  return date.getTime() / 1000
}
// 参与人数/App 讨论量的绝对增量远小于播放量，不能沿用播放量的 1 万/1000 门槛。
const SECONDARY_QOQ_MIN_PREV = 1

function isTuple(snapshot: SnapshotLike): snapshot is SnapshotTuple {
  return Array.isArray(snapshot)
}

function snapshotTs(snapshot: SnapshotLike): number {
  return isTuple(snapshot) ? snapshot[0] : snapshot.ts
}

function snapshotValue(snapshot: SnapshotLike): number {
  return isTuple(snapshot) ? snapshot[1] : snapshot.value
}

function snapshotSecondary(snapshot: SnapshotLike): number | null {
  const value = isTuple(snapshot) ? snapshot[2] : snapshot.secondary
  return value ?? null
}

export interface TimestampedValue {
  ts: number
  value: number
}

export function mergeSnapshots<T extends TimestampedValue>(
  current: readonly T[] | null | undefined,
  incoming: readonly T[] | null | undefined,
): T[] {
  const merged = new Map<number, T>()
  for (const point of current ?? []) merged.set(point.ts, { ...point })
  for (const point of incoming ?? []) {
    const previous = merged.get(point.ts)
    // Keep optional metadata (secondary/source/discussion display fields) when a later
    // bulk response only contains the two required numeric columns.
    merged.set(point.ts, previous ? { ...previous, ...point } : { ...point })
  }
  return [...merged.values()].sort((a, b) => a.ts - b.ts)
}

/** Align independent App-discussion rounds to trend timestamps without mixing metrics. */
export function alignPointsToTimestamps<T extends TimestampedValue>(
  timestamps: readonly SnapshotLike[],
  points: readonly T[] | null | undefined,
  maxDistance = 1800,
): T[] {
  if (!timestamps.length || !points?.length) return []
  const sorted = [...points].sort((a, b) => a.ts - b.ts)
  const output: T[] = []
  for (const target of timestamps) {
    const targetTs = snapshotTs(target)
    let low = 0
    let high = sorted.length - 1
    while (low <= high) {
      const middle = Math.floor((low + high) / 2)
      if (sorted[middle].ts < targetTs) low = middle + 1
      else high = middle - 1
    }
    const candidates = [sorted[low], sorted[low - 1]].filter((point): point is T => !!point)
    let nearest: T | null = null
    let distance = Infinity
    for (const candidate of candidates) {
      const nextDistance = Math.abs(candidate.ts - targetTs)
      if (nextDistance < distance) {
        nearest = candidate
        distance = nextDistance
      }
    }
    if (nearest && distance <= maxDistance) output.push({ ...nearest, ts: targetTs })
  }
  return output
}

function ordered<T extends SnapshotLike>(snapshots: readonly T[]): T[] {
  return [...snapshots].sort((a, b) => snapshotTs(a) - snapshotTs(b))
}

function nearestBefore(
  snapshots: readonly SnapshotLike[],
  endIndex: number,
  seconds: number,
  needSecondary = false,
): SnapshotLike | null {
  const endTs = snapshotTs(snapshots[endIndex])
  const target = endTs - seconds
  let best: SnapshotLike | null = null
  let bestDistance = Infinity
  for (let i = 0; i < endIndex; i += 1) {
    const candidate = snapshots[i]
    if (needSecondary && snapshotSecondary(candidate) == null) continue
    const distance = Math.abs(snapshotTs(candidate) - target)
    // 同样距基准时保留较早的一条，与旧实现一致。
    if (distance < bestDistance) {
      best = candidate
      bestDistance = distance
    }
  }
  return best
}

function nearestBeforeTimestamp(
  snapshots: readonly SnapshotLike[],
  endTs: number,
  seconds: number,
): SnapshotLike | null {
  const target = endTs - seconds
  let best: SnapshotLike | null = null
  let bestDistance = Infinity
  for (const candidate of snapshots) {
    if (snapshotTs(candidate) >= endTs) continue
    const distance = Math.abs(snapshotTs(candidate) - target)
    if (distance < bestDistance) {
      best = candidate
      bestDistance = distance
    }
  }
  return best
}

export function deltaBefore(
  snapshots: readonly SnapshotLike[] | null | undefined,
  seconds: number,
): DeltaResult {
  if (!snapshots || snapshots.length < 2 || !Number.isFinite(seconds) || seconds <= 0) {
    return [null, null]
  }
  const sorted = ordered(snapshots)
  const endIndex = sorted.length - 1
  const latest = sorted[endIndex]
  const base = nearestBefore(sorted, endIndex, seconds)
  if (!base) return [null, null]
  return [
    snapshotValue(latest) - snapshotValue(base),
    (snapshotTs(latest) - snapshotTs(base)) / HOUR,
  ]
}

function emptyQoq(): QoqResult {
  return { d1: null, span1: null, d1Prev: null, spanPrev: null, qoq: null, qoqDelta: null }
}

function qoqWindow(
  snapshots: readonly SnapshotLike[] | null | undefined,
  seconds: number,
  spanLo: number,
  spanHi: number,
  minPrev: number,
): QoqResult {
  if (!snapshots || snapshots.length < 3) return emptyQoq()
  const sorted = ordered(snapshots)
  const latest = sorted[sorted.length - 1]
  const base = nearestBefore(sorted, sorted.length - 1, seconds)
  if (!base) return emptyQoq()
  const prevBase = nearestBeforeTimestamp(sorted, snapshotTs(base), seconds)
  if (!prevBase) return emptyQoq()

  const d1 = snapshotValue(latest) - snapshotValue(base)
  const span1 = (snapshotTs(latest) - snapshotTs(base)) / HOUR
  const d1Prev = snapshotValue(base) - snapshotValue(prevBase)
  const spanPrev = (snapshotTs(base) - snapshotTs(prevBase)) / HOUR
  const result: QoqResult = { d1, span1, d1Prev, spanPrev, qoq: null, qoqDelta: null }
  if (span1 < spanLo || span1 > spanHi || spanPrev < spanLo || spanPrev > spanHi) return result
  if (Math.abs(d1Prev) < minPrev) return result
  result.qoqDelta = d1 - d1Prev
  result.qoq = result.qoqDelta / Math.abs(d1Prev) * 100
  return result
}

export function qoqOf(snapshots: readonly SnapshotLike[] | null | undefined): QoqResult {
  return qoqWindow(snapshots, DAY, 18, 30, 10000)
}

export function h1QoqOf(
  chain: readonly SnapshotLike[] | null | undefined,
  minPrev = 1000,
): H1QoqResult {
  const empty: H1QoqResult = {
    h1: null,
    hspan: null,
    h1Prev: null,
    hspanPrev: null,
    h1qoq: null,
    h1qoqDelta: null,
  }
  if (!chain || chain.length < 2) return empty
  const sorted = ordered(chain)
  const last = sorted[sorted.length - 1]
  const prev = sorted[sorted.length - 2]
  const h1 = snapshotValue(last) - snapshotValue(prev)
  const hspan = (snapshotTs(last) - snapshotTs(prev)) / HOUR
  const result: H1QoqResult = {
    ...empty,
    h1,
    hspan,
  }
  if (sorted.length < 3) return result
  const prevBase = sorted[sorted.length - 3]
  const h1Prev = snapshotValue(prev) - snapshotValue(prevBase)
  const hspanPrev = (snapshotTs(prev) - snapshotTs(prevBase)) / HOUR
  result.h1Prev = h1Prev
  result.hspanPrev = hspanPrev
  if (
    hspan < 0.75 || hspan > 1.5 ||
    hspanPrev < 0.75 || hspanPrev > 1.5 ||
    Math.abs(h1Prev) < minPrev
  ) return result
  result.h1qoqDelta = h1 - h1Prev
  result.h1qoq = result.h1qoqDelta / Math.abs(h1Prev) * 100
  return result
}

function localHourKey(ts: number): string {
  const date = new Date(ts * 1000)
  return [date.getFullYear(), date.getMonth(), date.getDate(), date.getHours()].join('-')
}

export function hourlyChain<T extends SnapshotLike>(
  snapshots: readonly T[] | null | undefined,
): T[] {
  if (!snapshots?.length) return []
  const picks = new Map<string, { snapshot: T; canonical: boolean }>()
  for (const snapshot of ordered(snapshots)) {
    const ts = snapshotTs(snapshot)
    const date = new Date(ts * 1000)
    const key = localHourKey(ts)
    const minute = date.getMinutes()
    const canonical = minute >= 1 && minute <= 8
    const current = picks.get(key)
    // 同一本地小时优先 :01–:08 的准点轮次，同类再取最早；手动补采不能顶掉整点档。
    if (
      !current || (canonical && !current.canonical) ||
      (canonical === current.canonical && ts < snapshotTs(current.snapshot))
    ) picks.set(key, { snapshot, canonical })
  }
  return [...picks.values()].map(pick => pick.snapshot).sort((a, b) => snapshotTs(a) - snapshotTs(b))
}

/** Cloud retry rounds are debounced within 45 minutes of the same source. */
const RETRY_MIN_GAP = 45 * 60

function sampleSource(point: TimestampedValue): number | undefined {
  const value = (point as { source?: number | null }).source
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined
}

function isPunctual(ts: number): boolean {
  const minute = new Date(ts * 1000).getMinutes()
  return minute >= 1 && minute <= 8
}

/**
 * Drop cloud retry rounds that land in the same hour as the punctual sample.
 *
 * The collector runs at :01 every hour, but a manual `workflow_dispatch` retry
 * (:35, :45 …) used to overwrite that hour's punctual point. The cloud side now
 * discards same-hour retries, and mirrored/offline datasets may still carry the
 * older mixed history, so the same rule is applied again when displaying:
 * when a punctual sample exists in an hour, only it is shown; manual samples are
 * always kept because they are explicit user actions.
 */
export function stripRetrySamples<T extends TimestampedValue>(
  points: readonly T[] | null | undefined,
  minGap = RETRY_MIN_GAP,
): T[] {
  if (!points?.length) return []
  const groups = new Map<string, T[]>()
  for (const point of [...points].sort((a, b) => a.ts - b.ts)) {
    const key = localHourKey(point.ts)
    const group = groups.get(key)
    if (group) group.push(point)
    else groups.set(key, [point])
  }
  const output: T[] = []
  for (const group of groups.values()) {
    const punctual = group.find(point => isPunctual(point.ts)) ?? null
    let lastKept: T | null = null
    for (const point of group) {
      const manual = sampleSource(point) === 0
      if (!manual && punctual && point.ts !== punctual.ts) continue
      if (
        !manual && !punctual && lastKept &&
        sampleSource(lastKept) === sampleSource(point) &&
        point.ts - lastKept.ts < minGap
      ) continue
      output.push(point)
      lastKept = point
    }
  }
  return output.sort((a, b) => a.ts - b.ts)
}

export function filterSnapshots<T extends SnapshotLike>(
  snapshots: readonly T[] | null | undefined,
  days?: number,
  from?: number,
  to?: number,
): T[] {
  if (!snapshots?.length) return []
  const sorted = ordered(snapshots)
  const latestTs = snapshotTs(sorted[sorted.length - 1])
  const explicitFrom = Number.isFinite(from) ? from as number : undefined
  const dayFrom = Number.isFinite(days) && (days as number) >= 0
    ? latestTs - (days as number) * DAY - ((days as number) > 0 ? HOUR : 0)
    : undefined
  const start = explicitFrom ?? dayFrom
  const end = Number.isFinite(to) ? to as number : latestTs
  if (start != null && start > end) return []
  return sorted.filter(snapshot => {
    const ts = snapshotTs(snapshot)
    return (start == null || ts >= start) && ts <= end
  })
}

export function hourlyBuckets<T extends SnapshotLike>(
  snapshots: readonly T[] | null | undefined,
  hours = 1,
): T[] {
  if (!snapshots?.length) return []
  const size = Number.isFinite(hours) && hours > 0 ? hours : 1
  if (size === 1) return hourlyChain(snapshots)
  const picks = new Map<number, T>()
  for (const snapshot of ordered(snapshots)) {
    const ts = snapshotTs(snapshot)
    const date = new Date(ts * 1000)
    const dayStart = new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime() / 1000
    const bucket = dayStart + Math.floor((ts - dayStart) / (size * HOUR)) * size * HOUR
    // 桶同样取最早样本，避免一次手动补采改变整个时段的曲线。
    if (!picks.has(bucket)) picks.set(bucket, snapshot)
  }
  return [...picks.values()].sort((a, b) => snapshotTs(a) - snapshotTs(b))
}

export function snapshotDeltas(
  snapshots: readonly SnapshotLike[] | null | undefined,
): TimestampedValue[] {
  if (!snapshots || snapshots.length < 2) return []
  const sorted = ordered(snapshots)
  return sorted.slice(1).flatMap((point, index) => {
    const value = snapshotValue(point) - snapshotValue(sorted[index])
    return Number.isFinite(value) ? [{ ts: snapshotTs(point), value }] : []
  })
}

export function latestPoint<T extends SnapshotLike>(
  snapshots: readonly T[] | null | undefined,
): T | null {
  if (!snapshots?.length) return null
  return ordered(snapshots)[snapshots.length - 1] ?? null
}

function secondaryDeltaBefore(snaps: readonly SnapshotLike[]): DeltaResult {
  if (snaps.length < 2 || snapshotSecondary(snaps[snaps.length - 1]) == null) return [null, null]
  const base = nearestBefore(snaps, snaps.length - 1, DAY, true)
  if (!base) return [null, null]
  return [
    (snapshotSecondary(snaps[snaps.length - 1]) as number) - (snapshotSecondary(base) as number),
    (snapshotTs(snaps[snaps.length - 1]) - snapshotTs(base)) / HOUR,
  ]
}

function metricSnapshots(snaps: readonly SnapshotLike[]): SnapshotTuple[] {
  const latest = snaps[snaps.length - 1]
  if (!latest || snapshotSecondary(latest) == null) return []
  return snaps.flatMap(snapshot => {
    const value = snapshotSecondary(snapshot)
    return value == null ? [] : [[snapshotTs(snapshot), value]]
  })
}

function periodMetrics(snaps: readonly SnapshotLike[]): PeriodMetrics | null {
  if (!snaps.length) return null
  const [d1, span1] = deltaBefore(snaps, DAY)
  const [d7, span7] = deltaBefore(snaps, 7 * DAY)
  const qoq = qoqWindow(snaps, DAY, 18, 30, SECONDARY_QOQ_MIN_PREV)
  const qoq7 = qoqWindow(snaps, 7 * DAY, 144, 216, SECONDARY_QOQ_MIN_PREV)
  const h1 = h1QoqOf(hourlyChain(snaps), SECONDARY_QOQ_MIN_PREV)
  return {
    h1: h1.h1,
    h1qoq: h1.h1qoq,
    d1: inWindow(span1, 18, 30) ? d1 : null,
    qoq: qoq.qoq,
    d7: inWindow(span7, 144, 216) ? d7 : null,
    d7qoq: qoq7.qoq,
  }
}

function text(value: unknown): string {
  return typeof value === 'string' || typeof value === 'number' ? String(value).trim() : ''
}

function topicId(topic: Record<string, unknown>): string {
  return text(topic.ch_id) || text(topic.page_id) || text(topic.id)
}

function categoriesOf(topic: Record<string, unknown>, category: string): string[] {
  if (Array.isArray(topic.categories) && topic.categories.length) {
    return topic.categories.map(text).filter(Boolean)
  }
  if (Array.isArray(topic.cats) && topic.cats.length) return topic.cats.map(text).filter(Boolean)
  return [category]
}

function inWindow(span: number | null, lo: number, hi: number): boolean {
  return span != null && span >= lo && span <= hi
}

export function deriveRows(
  topics: readonly Record<string, unknown>[],
  history: Record<string, readonly SnapshotLike[]>,
  platform: Platform,
  discuss?: DiscussSeriesInput,
): DerivedTopicRow[] {
  return topics.map(topic => {
    const id = topicId(topic)
    const snaps = ordered(history[id] ?? [])
    const last = latestPoint(snaps)
    const [d1, span1] = deltaBefore(snaps, DAY)
    const [d12, span12] = deltaBefore(snaps, 12 * HOUR)
    const [d7, span7] = deltaBefore(snaps, 7 * DAY)
    const [du1, uspan1] = secondaryDeltaBefore(snaps)
    const qoq = qoqOf(snaps)
    const qoq12 = qoqWindow(snaps, 12 * HOUR, 9, 15, 10000)
    const qoq7 = qoqWindow(snaps, 7 * DAY, 144, 216, 10000)
    const h1 = h1QoqOf(hourlyChain(snaps))
    const category = text(topic.category) || text(topic.cat) || '未分类'
    const appSeries = platform === 'xhs' ? ordered(discuss?.[id] ?? []) : []
    const appPoints = platform === 'xhs' ? latestPoint(appSeries) : null
    const userSnaps = metricSnapshots(snaps)
    const usersMetrics = periodMetrics(userSnaps)
    const appCapped = appPoints != null && !Array.isArray(appPoints)
      ? Boolean((appPoints as DiscussPoint).capped)
      : false
    const discussAppMetrics = appPoints && !appCapped ? periodMetrics(appSeries) : null
    const row: DerivedTopicRow = {
      platform,
      id,
      name: text(topic.name) || id,
      category,
      categories: categoriesOf(topic, category),
      value: last ? snapshotValue(last) : null,
      secondary: last ? snapshotSecondary(last) : null,
      ts: last ? snapshotTs(last) : null,
      count: snaps.length,
      d1: inWindow(span1, 18, 30) ? d1 : null,
      d12: inWindow(span12, 9, 15) ? d12 : null,
      d7: inWindow(span7, 144, 216) ? d7 : null,
      h1: h1.h1,
      du1,
      span1,
      span12,
      span7,
      d1Prev: qoq.d1Prev,
      spanPrev: qoq.spanPrev,
      qoq: qoq.qoq,
      qoqDelta: qoq.qoqDelta,
      d12qoq: qoq12.qoq,
      d12qoqDelta: qoq12.qoqDelta,
      d7qoq: qoq7.qoq,
      d7qoqDelta: qoq7.qoqDelta,
      h1qoq: h1.h1qoq,
      h1qoqDelta: h1.h1qoqDelta,
      hspan: h1.hspan,
      hspanPrev: h1.hspanPrev,
      h1Prev: h1.h1Prev,
      uspan1,
      d12Prev: qoq12.d1Prev,
      span12Prev: qoq12.spanPrev,
      usersMetrics,
    }
    if (platform === 'xhs') {
      row.discussApp = appPoints ? snapshotValue(appPoints) : null
      row.discussAppAt = appPoints ? snapshotTs(appPoints) : null
      row.discussAppMetrics = discussAppMetrics
      if (appPoints && !Array.isArray(appPoints)) {
        const point = appPoints as DiscussPoint
        if (point.displayText) row.discussAppText = point.displayText
        if (point.precision != null) row.discussAppPrecision = point.precision
        if (typeof point.capped === 'boolean') row.discussAppCapped = point.capped
      }
    }
    return row
  })
}
