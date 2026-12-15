import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { DiscussPoint, PlatformData, TopicRow } from '@/types'
import { useAppStore } from '@/stores/app'
import {
  alignPointsToTimestamps,
  CROSS_METRICS,
  compactNumber,
  crossPlatformRankRows,
  csvCell,
  deltaBefore,
  deriveRows,
  downloadText,
  filterSnapshots,
  filterTopicRows,
  formatClock,
  formatDateTime,
  formatDuration,
  formatNumber,
  formatPercent,
  h1QoqOf,
  hourlyBuckets,
  hourlyChain,
  latestPoint,
  mergePlatformData,
  normalizeDyHistory,
  normalizeLocalState,
  normalizeMirrorDataset,
  normalizeXhsHistory,
  normalizeXhsSeries,
  qoqOf,
  snapshotDeltas,
  stripRetryHistory,
  stripRetrySamples,
} from '@/domain'
import type { SnapshotTuple } from '@/domain'

const storeApi = vi.hoisted(() => ({
  client: {
    loadPlatformData: vi.fn(),
    loadHistorySeries: vi.fn(),
  },
  createApiClient: vi.fn(),
}))

vi.mock('@/api', () => ({ createApiClient: storeApi.createApiClient }))

const HOUR = 3600
const DAY = 86400
const at = (day: number, hour: number, minute = 0): number =>
  new Date(2026, 10, day, hour, minute).getTime() / 1000

function snap(
  ts: number,
  value: number,
  secondary?: number | null,
  source?: number,
): SnapshotTuple {
  return [ts, value, secondary, source]
}

function topic(overrides: Partial<TopicRow> & { users?: number | null } = {}): TopicRow {
  const { users, ...rowOverrides } = overrides
  return {
    platform: 'dy',
    id: 'id',
    name: '主题',
    category: '未分类',
    categories: ['未分类'],
    value: 100,
    secondary: null,
    ts: at(20, 12),
    count: 2,
    d1: 10,
    d12: 20,
    d7: 30,
    h1: 40,
    qoq: 50,
    ...rowOverrides,
    ...(users !== undefined ? { secondary: users } : {}),
  }
}

function data(rows: TopicRow[], platform: 'dy' | 'xhs' = 'dy'): PlatformData {
  return { platform, topics: [], rows, history: {}, meta: {}, loadedAt: at(20, 12) }
}

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('时间序列增量', () => {
  it('基准取距目标最近的一条，同样近时取较早一条', () => {
    const end = at(20, 12)
    const snaps = [snap(end - 25 * HOUR, 100), snap(end - 23 * HOUR, 120), snap(end, 200)]
    expect(deltaBefore(snaps, DAY)).toEqual([100, 25])
    expect(deltaBefore([], DAY)).toEqual([null, null])
    expect(deltaBefore([snap(end, 1)], DAY)).toEqual([null, null])
  })

  it.each([
    { key: 'd1' as const, lo: 18, hi: 30 },
    { key: 'd12' as const, lo: 9, hi: 15 },
    { key: 'd7' as const, lo: 144, hi: 216 },
  ])('$key 只在 $lo–$hi 小时闭区间内给增量', ({ key, lo, hi }) => {
    const end = at(20, 12)
    for (const span of [lo - 0.001, lo, hi, hi + 0.001]) {
      const history = { a: [snap(end - span * HOUR, 100), snap(end, 175)] }
      const row = deriveRows([{ ch_id: 'a', name: 'A' }], history, 'dy')[0]
      expect(row[key]).toBe(span >= lo && span <= hi ? 75 : null)
    }
  })

  it('24h 环比要求两窗均为 18–30 小时', () => {
    const end = at(20, 12)
    const make = (span1: number, spanPrev: number) => {
      const base = end - span1 * HOUR
      return [snap(base - spanPrev * HOUR, 0), snap(base, 10000), snap(end, 30000)]
    }
    expect(qoqOf(make(18, 18))).toMatchObject({ qoq: 100, qoqDelta: 10000, span1: 18, spanPrev: 18 })
    expect(qoqOf(make(30, 30)).qoq).toBe(100)
    expect(qoqOf(make(17.999, 24)).qoq).toBeNull()
    expect(qoqOf(make(24, 30.001)).qoq).toBeNull()
    expect(qoqOf(make(24, 24)).qoq).toBe(100)
  })

  it('24h 环比昨日增量必须达到 1 万，负分母取绝对值', () => {
    const end = at(20, 12)
    const make = (previous: number) => [
      snap(end - 48 * HOUR, 0),
      snap(end - 24 * HOUR, previous),
      snap(end, previous + 30000),
    ]
    expect(qoqOf(make(9999)).qoq).toBeNull()
    expect(qoqOf(make(10000)).qoq).toBe(200)
    expect(qoqOf(make(-10000))).toMatchObject({ qoq: 400, qoqDelta: 40000 })
    expect(qoqOf(make(10000).slice(1))).toMatchObject({ d1: null, qoq: null })
  })

  it('1h 环比要求两段 0.75–1.5 小时且上一段绝对值至少 1000', () => {
    const end = at(20, 12)
    const make = (span: number, spanPrev: number, previous = 1000) => [
      snap(end - spanPrev * HOUR - span * HOUR, 0),
      snap(end - span * HOUR, previous),
      snap(end, previous + 3000),
    ]
    expect(h1QoqOf(make(0.75, 0.75))).toMatchObject({ h1: 3000, h1Prev: 1000, h1qoq: 200 })
    expect(h1QoqOf(make(1.5, 1.5)).h1qoq).toBe(200)
    expect(h1QoqOf(make(0.749, 1)).h1qoq).toBeNull()
    expect(h1QoqOf(make(1, 1.501)).h1qoq).toBeNull()
    expect(h1QoqOf(make(1, 1, 999))).toMatchObject({ h1qoq: null })
    expect(h1QoqOf(make(1, 1, 999), 1).h1qoq).toBeCloseTo(200.3, 1)
    expect(h1QoqOf(make(1, 1, -1000)).h1qoq).toBe(400)
    expect(h1QoqOf(make(2, 1))).toMatchObject({ h1: 3000, hspan: 2, h1qoq: null })
    expect(h1QoqOf(make(1, 1).slice(1))).toMatchObject({ h1: 3000, h1qoq: null })
  })

  it('同一本地小时优先最早准点档，保留完整快照且不修改输入', () => {
    const first = snap(at(20, 10, 1), 100, 20, 1)
    const manual = snap(at(20, 10, 0), 90, 19, 0)
    const later = snap(at(20, 10, 59), 999, 99, 1)
    const next = snap(at(20, 11, 1), 110, 21, 1)
    const input = [later, next, first, manual]
    expect(hourlyChain(input)).toEqual([first, next])
    expect(input).toEqual([later, next, first, manual])
    expect(hourlyChain([snap(at(20, 10, 45), 1), snap(at(20, 10, 15), 2)])).toEqual([
      snap(at(20, 10, 15), 2),
    ])
  })

  it('小时增量使用并档后的最早整点档，不使用同小时末条', () => {
    const history = {
      a: [snap(at(20, 10, 0), 100), snap(at(20, 10, 30), 999), snap(at(20, 11, 0), 160)],
    }
    expect(deriveRows([{ ch_id: 'a' }], history, 'dy')[0].h1).toBe(60)
  })

  it('小时桶按本地零点对齐，桶内仍取最早样本', () => {
    const snaps = [
      snap(at(20, 2, 1), 30),
      snap(at(20, 1, 1), 20),
      snap(at(20, 0, 59), 10),
    ]
    expect(hourlyBuckets(snaps, 2)).toEqual([snaps[2], snaps[0]])
    expect(hourlyBuckets(snaps)).toEqual(hourlyChain(snaps))
  })

  it('默认小时桶优先准点云端档，手动补采不能替换整点样本', () => {
    const canonical = snap(at(20, 10, 2), 100, 20, 1)
    const manual = snap(at(20, 10, 0), 90, 19, 0)
    const later = snap(at(20, 10, 59), 999, 99, 1)
    expect(hourlyBuckets([later, manual, canonical])).toEqual([canonical])
  })

  it('小时增量只包含相邻样本差值，不把首个总量当作增量', () => {
    const snaps = [snap(at(20, 10, 1), 100), snap(at(20, 11, 1), 160), snap(at(20, 12, 1), 190)]
    expect(snapshotDeltas(snaps)).toEqual([
      { ts: at(20, 11, 1), value: 60 },
      { ts: at(20, 12, 1), value: 30 },
    ])
    expect(snapshotDeltas(snaps.slice(0, 1))).toEqual([])
    expect(snapshotDeltas([])).toEqual([])
  })

  it('App 讨论按最近时间对齐到主趋势，超距点不强行匹配', () => {
    const discuss: DiscussPoint[] = [
      { ts: at(20, 9, 55), value: 10 },
      { ts: at(20, 10, 2), value: 20, displayText: '20', capped: false },
      { ts: at(20, 14), value: 99 },
    ]
    expect(alignPointsToTimestamps([{ ts: at(20, 10), value: 0 }, { ts: at(20, 11), value: 0 }], discuss)).toEqual([
      { ts: at(20, 10), value: 20, displayText: '20', capped: false },
    ])
  })
})

describe('时间序列裁剪与派生行', () => {
  it('days 以最新点回推，from/to 为闭区间且显式 from 优先', () => {
    const end = at(20, 12)
    const snaps = [snap(end - 3 * DAY, 1), snap(end - DAY, 2), snap(end, 3)]
    expect(filterSnapshots(snaps, 2)).toEqual([snaps[1], snaps[2]])
    expect(filterSnapshots(snaps, 1, end - 3 * DAY, end - DAY)).toEqual([snaps[0], snaps[1]])
    expect(filterSnapshots([snap(end - 25 * HOUR, 0), snap(end, 3)], 1)).toEqual([snap(end - 25 * HOUR, 0), snap(end, 3)])
    expect(filterSnapshots(snaps, undefined, end, end - 1)).toEqual([])
    expect(filterSnapshots(snaps)).toEqual(snaps)
  })

  it('24 小时窗口保留边界小时，柱状增量可形成 24 个区间', () => {
    const end = at(25, 21, 2)
    const snaps = Array.from({ length: 25 }, (_, index) => snap(end - (24 - index) * HOUR, 1000 + index))
    expect(filterSnapshots(snaps, 1)).toHaveLength(25)
    expect(snapshotDeltas(hourlyBuckets(filterSnapshots(snaps, 1)))).toHaveLength(24)
  })

  it('latestPoint 返回按时间排序后的最新点', () => {
    const older = snap(at(20, 10), 1)
    const newer = snap(at(20, 11), 2)
    expect(latestPoint([newer, older])).toBe(newer)
    expect(latestPoint([])).toBeNull()
  })

  it('派生行保留主指标、次指标、来源与缺值语义', () => {
    const end = at(20, 12)
    const history = {
      a: [snap(end - DAY, 100, 10, 1), snap(end, 175, null, 0)],
      empty: [],
    }
    const [row, empty] = deriveRows([
      { ch_id: 'a', name: 'A', category: '游戏', categories: ['游戏', '电竞'] },
      { ch_id: 'empty' },
    ], history, 'dy')
    expect(row).toMatchObject({
      platform: 'dy', id: 'a', name: 'A', category: '游戏', categories: ['游戏', '电竞'],
      value: 175, secondary: null, ts: end, count: 2, d1: 75, du1: null,
    })
    expect(empty).toMatchObject({ value: null, secondary: null, ts: null, count: 0, d1: null, h1: null })
  })

  it('7d 环比按当前 7 天窗口对比上一段 7 天窗口', () => {
    const end = at(20, 12)
    const history = {
      a: [
        snap(end - 14 * DAY, 0),
        snap(end - 7 * DAY, 2_000_000),
        snap(end, 3_000_000),
      ],
    }
    const row = deriveRows([{ ch_id: 'a' }], history, 'dy')[0]
    expect(row.d7).toBe(1_000_000)
    expect(row.d7qoq).toBe(-50)
    expect(row.d7qoqDelta).toBe(-1_000_000)
  })

  it('参与人数和 App 讨论量也会派生完整的 1h/24h/7d 环比', () => {
    const end = at(20, 12)
    const secondary = [
      snap(end - 14 * DAY, 1, 0),
      snap(end - 7 * DAY, 1, 2_000_000),
      snap(end, 1, 3_000_000),
    ]
    const discuss = [
      snap(end - 14 * DAY, 0),
      snap(end - 7 * DAY, 2_000_000),
      snap(end, 3_000_000),
    ]
    const userRow = deriveRows([{ ch_id: 'a' }], { a: secondary }, 'xhs')[0]
    const appRow = deriveRows([{ page_id: 'b' }], { b: [] }, 'xhs', { b: discuss })[0]
    expect(userRow.usersMetrics?.d7).toBe(1_000_000)
    expect(userRow.usersMetrics?.d7qoq).toBe(-50)
    expect(appRow.discussAppMetrics?.d7).toBe(1_000_000)
    expect(appRow.discussAppMetrics?.d7qoq).toBe(-50)
  })

  it('参与人数环比不套用播放量的 1 万门槛', () => {
    const end = at(20, 12)
    const history = {
      a: [
        snap(end - 48 * HOUR, 0, 0),
        snap(end - 24 * HOUR, 0, 6501),
        snap(end, 0, 11973),
      ],
    }
    const row = deriveRows([{ ch_id: 'a' }], history, 'dy')[0]
    expect(row.usersMetrics?.qoq).toBeCloseTo(-15.8, 1)
  })

  it('参与人数增量要求基准和末点都有第三列', () => {
    const end = at(20, 12)
    const history = {
      a: [snap(end - DAY, 100, 10), snap(end, 175, 25)],
      b: [snap(end - DAY, 100, null), snap(end, 175, 25)],
    }
    const rows = deriveRows([{ ch_id: 'a' }, { ch_id: 'b' }], history, 'dy')
    expect(rows[0].du1).toBe(15)
    expect(rows[1].du1).toBeNull()
  })
})

describe('数据归一化', () => {
  it('抖音 history 接受 series 数组并排序、保留 secondary/source', () => {
    const t1 = at(20, 10)
    const t2 = at(20, 11)
    const result = normalizeDyHistory({
      ok: true,
      series: [
        { ch_id: 'a', points: [[t2, 200, 20, 0], [t1, 100, 10, 1]] },
        { ch_id: 'b', points: [[t1, 50]] },
      ],
    })
    expect(result.a).toEqual([
      { ts: t1, value: 100, secondary: 10, source: 1 },
      { ts: t2, value: 200, secondary: 20, source: 0 },
    ])
    expect(result.b).toEqual([{ ts: t1, value: 50 }])
  })

  it('抖音 history 同时接受 series 对象、points 对象和直接映射', () => {
    const t = at(20, 10)
    const expected = { a: [{ ts: t, value: 10 }] }
    expect(normalizeDyHistory({ series: { a: { points: [{ ts: t, value: 10 }] } } })).toEqual(expected)
    expect(normalizeDyHistory({ a: [[t, 10]] })).toEqual(expected)
  })

  it('小红书 history 优先 snaps，不把 discuss_points 混进主历史', () => {
    const t = at(20, 10)
    const result = normalizeXhsHistory({
      series: [{
        page_id: 'p',
        snaps: [[t, 900, 90, 1]],
        points: [[t, 999, 999, 1]],
        discuss_points: [[t, 5000]],
      }],
    })
    expect(result.p).toEqual([{ ts: t, value: 900, secondary: 90, source: 1 }])
  })

  it('小红书 series 将 discuss_points 归一化为独立 App 讨论历史', () => {
    const result = normalizeXhsSeries({ series: [{
      page_id: 'p',
      snaps: [[at(20, 11), 900, 90, 1], [at(20, 10), 800, 80, 1]],
      discuss_points: [[at(20, 11, 2), 1500], [at(20, 10, 2), 1000]],
    }] })
    expect(result.history.p).toEqual([
      { ts: at(20, 10), value: 800, secondary: 80, source: 1 },
      { ts: at(20, 11), value: 900, secondary: 90, source: 1 },
    ])
    expect(result.discuss.p).toEqual([
      { ts: at(20, 10, 2), value: 1000 },
      { ts: at(20, 11, 2), value: 1500 },
    ])
  })

  it('讨论归一化保留封顶展示元数据，派生行也不会静默丢弃', () => {
    const discuss = { p: [{
      ts: at(20, 11), value: 9990000, displayText: '999万+', capped: true, precision: 1, origin: 'App 网关',
    }] }
    const result = normalizeMirrorDataset([{ page_id: 'p' }], { p: [[at(20, 11), 900, 90]] }, 'xhs', discuss)
    expect(result.discuss?.p).toEqual(discuss.p)
    expect(result.rows[0]).toMatchObject({
      discussApp: 9990000,
      discussAppText: '999万+',
      discussAppCapped: true,
      discussAppPrecision: 1,
    })
  })

  it('合并状态与明细历史时保留另一来源的整段历史及可选列', () => {
    const current = data([topic({ id: 'p', platform: 'xhs' })], 'xhs')
    current.history = {
      bulk: [{ ts: 100, value: 10 }],
      p: [{ ts: 100, value: 100, secondary: 20, source: 1 }],
    }
    current.discuss = { p: [{ ts: 100, value: 1000, displayText: '1000', capped: false }] }
    const incoming: PlatformData = {
      ...current,
      history: { p: [{ ts: 200, value: 200 }] },
      discuss: { p: [{ ts: 200, value: 2000 }] },
      meta: { fresh: true },
    }
    const merged = mergePlatformData(current, incoming)
    expect(merged.history.bulk).toEqual([{ ts: 100, value: 10 }])
    expect(merged.history.p).toEqual([
      { ts: 100, value: 100, secondary: 20, source: 1 },
      { ts: 200, value: 200 },
    ])
    expect(merged.discuss?.p).toEqual([
      { ts: 100, value: 1000, displayText: '1000', capped: false },
      { ts: 200, value: 2000 },
    ])
    expect(merged.meta.fresh).toBe(true)
  })

  it('镜像数据保留 topics/history/discuss，并分离浏览量、网页讨论与 App 讨论', () => {
    const t1 = at(20, 10)
    const t2 = at(20, 11)
    const topics = [{ page_id: 'p', name: '同名', category: '生活' }]
    const history = { p: [snap(t2, 900, 90), snap(t1, 100, 10)] }
    const discuss = { p: [{ ts: t1, value: 1000 }, { ts: t2, value: 1500 }] }
    const meta = { loadedAt: t2, cached: true }
    const result = normalizeMirrorDataset(topics, history, 'xhs', discuss, meta)
    expect(result.topics).toBe(topics)
    expect(result.meta).toBe(meta)
    expect(result.history.p).toEqual([
      { ts: t1, value: 100, secondary: 10 },
      { ts: t2, value: 900, secondary: 90 },
    ])
    expect(result.discuss).toEqual(discuss)
    expect(result.rows[0]).toMatchObject({
      value: 900,
      secondary: 90,
      discussApp: 1500,
      discussAppAt: t2,
    })
    expect(result.loadedAt).toBe(t2)
    expect(result.cached).toBe(true)
  })

  it('本地状态将服务端 snake_case 字段映射到领域类型', () => {
    const ts = at(20, 12)
    const raw = {
      topics: [{
        page_id: 'p', name: '本地', category: '生活', views: 123, discusses: 45,
        discuss_app: 678, discuss_app_at: ts - 60, discuss_app_text: '678', discuss_app_capped: false, discuss_app_precision: 1, ts, n: 8,
        d1: 12, d1_prev: 6, span_prev: 24, qoq: 100, qoq_delta: 6,
        h1qoq: 200, h1qoq_delta: 20,
      }],
      meta: { loadedAt: ts },
    }
    const result = normalizeLocalState(raw, 'xhs')
    expect(result.rows[0]).toMatchObject({
      platform: 'xhs', id: 'p', value: 123, secondary: 45,
      discussApp: 678, discussAppAt: ts - 60, discussAppText: '678', discussAppCapped: false, discussAppPrecision: 1, count: 8,
      d1Prev: 6, spanPrev: 24, qoqDelta: 6, h1qoqDelta: 20,
    })
    expect(result.topics).toBe(raw.topics)
    expect(result.loadedAt).toBe(ts)
  })

  it('抖音本地状态的 users 不会被当成讨论字段', () => {
    const result = normalizeLocalState({
      topics: [{ ch_id: 'a', value: 100, users: 20, discuss_app: 999 }],
    }, 'dy')
    expect(result.rows[0].secondary).toBe(20)
    expect(result.rows[0].discussApp).toBeUndefined()
  })
})

describe('同小时重试点', () => {
  const at = (hour: number, minute: number) => new Date(2026, 10, 29, hour, minute).getTime() / 1000
  const cloud = (hour: number, minute: number, value = 100) =>
    ({ ts: at(hour, minute), value, source: 1 })

  it('有正点就只显示正点，重试的 :35 / :45 被丢弃', () => {
    const points = stripRetrySamples([
      cloud(16, 35, 120), cloud(16, 1, 100), cloud(17, 45, 140), cloud(17, 1, 130),
    ])
    expect(points.map(point => [new Date(point.ts * 1000).getHours(), new Date(point.ts * 1000).getMinutes()]))
      .toEqual([[16, 1], [17, 1]])
    expect(points.map(point => point.value)).toEqual([100, 130])
  })

  it('没有正点的小时保留最早一条，45 分钟内的后续重试丢弃', () => {
    const points = stripRetrySamples([cloud(16, 35, 120), cloud(16, 50, 130)])
    expect(points).toHaveLength(1)
    expect(points[0].value).toBe(120)
  })

  it('每个整点各留一条，跨整点不合并', () => {
    const points = stripRetrySamples([
      cloud(15, 1, 10), cloud(16, 1, 20), cloud(17, 1, 30), cloud(18, 1, 40),
    ])
    expect(points.map(point => point.value)).toEqual([10, 20, 30, 40])
  })

  it('手动补采不算重试，整天点旁边仍然保留', () => {
    const points = stripRetrySamples([cloud(16, 1, 100), { ts: at(16, 20), value: 105, source: 0 }])
    expect(points.map(point => point.value)).toEqual([100, 105])
  })

  it('镜像数据归一化时就剔除重试点，派生行的数据截至跟着回到正点', () => {
    const data = normalizeMirrorDataset(
      [{ ch_id: 'a', name: '主题', category: '测试' }],
      { a: [[at(16, 1), 100, 10, 1], [at(16, 35), 120, 12, 1], [at(17, 1), 130, 13, 1]] },
      'dy',
    )
    expect(data.history.a.map(point => [new Date(point.ts * 1000).getMinutes(), point.value]))
      .toEqual([[1, 100], [1, 130]])
    expect(new Date(data.rows[0].ts! * 1000).getMinutes()).toBe(1)
  })

  it('已归一化的离线快照也能再清一次重试点', () => {
    const data = stripRetryHistory({
      platform: 'dy',
      topics: [],
      rows: [],
      history: { a: [{ ts: at(16, 35), value: 120, source: 1 }, { ts: at(16, 1), value: 100, source: 1 }] },
      meta: {},
      loadedAt: 1,
    })
    expect(data.history.a).toEqual([{ ts: at(16, 1), value: 100, source: 1 }])
  })
})

describe('工作台历史请求', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    storeApi.client.loadPlatformData.mockReset()
    storeApi.client.loadHistorySeries.mockReset()
    storeApi.createApiClient.mockReset().mockReturnValue(storeApi.client)
  })

  it('合并明细历史而不删除批量历史，并忽略旧范围响应', async () => {
    const store = useAppStore()
    store.data.xhs = {
      platform: 'xhs',
      topics: [{ page_id: 'p', name: '主题' }],
      rows: [topic({ id: 'p', platform: 'xhs' })],
      history: { bulk: [{ ts: 50, value: 5 }] },
      meta: {},
      loadedAt: 50,
    }
    let resolveOld!: (value: { history: Record<string, { ts: number; value: number }[]> }) => void
    let resolveNew!: (value: { history: Record<string, { ts: number; value: number }[]> }) => void
    const oldRequest = new Promise<{ history: Record<string, { ts: number; value: number }[]> }>(resolve => { resolveOld = resolve })
    const newRequest = new Promise<{ history: Record<string, { ts: number; value: number }[]> }>(resolve => { resolveNew = resolve })
    storeApi.client.loadHistorySeries.mockImplementation((_side: string, _id: string, opts: { days: number }) =>
      opts.days === 1 ? oldRequest : newRequest)

    store.rangeDays = 1
    const oldLoad = store.ensureHistory('xhs', 'p', { days: 1 })
    const duplicate = store.ensureHistory('xhs', 'p', { days: 1 })
    expect(storeApi.client.loadHistorySeries).toHaveBeenCalledOnce()
    expect(store.historyLoading).toBe(true)

    const newLoad = store.ensureHistory('xhs', 'p', { days: 7 })
    resolveNew({ history: { p: [{ ts: 200, value: 20 }] } })
    await newLoad
    resolveOld({ history: { p: [{ ts: 200, value: 999 }] } })
    await Promise.all([oldLoad, duplicate])

    expect(store.data.xhs?.history.bulk).toEqual([{ ts: 50, value: 5 }])
    expect(store.data.xhs?.history.p).toEqual([{ ts: 200, value: 20 }])
    expect(store.historyLoading).toBe(false)
    expect(store.historyError).toBe('')
  })

  it('暴露历史请求错误并允许后续重试', async () => {
    const store = useAppStore()
    storeApi.client.loadHistorySeries.mockRejectedValueOnce(new Error('服务不可用'))
    await store.ensureHistory('dy', 'a')
    expect(store.historyError).toBe('服务不可用')
    expect(store.historyLoading).toBe(false)

    storeApi.client.loadHistorySeries.mockResolvedValueOnce({ history: { a: [{ ts: 100, value: 10 }] } })
    await store.ensureHistory('dy', 'a', { force: true })
    expect(store.historyError).toBe('')
  })
})

describe('跨平台增长榜', () => {
  it('导出 d1/d12/d7 三档口径', () => {
    expect(Object.keys(CROSS_METRICS)).toEqual(['d1', 'd12', 'd7'])
    expect(CROSS_METRICS.d7).toMatchObject({ deltaKey: 'd7', spanKey: 'span7' })
  })

  it('只做忽略首尾空格的精确同名匹配，不模糊匹配', () => {
    const rows = crossPlatformRankRows(
      data([topic({ id: 'dy1', name: ' 同名 ' }), topic({ id: 'dy2', name: '同名扩展' })]),
      data([topic({ id: 'x1', name: '同名', platform: 'xhs' }), topic({ id: 'x2', name: 'Name', platform: 'xhs' })], 'xhs'),
      { bothOnly: false },
    )
    expect(rows.map(row => row.name).sort()).toEqual(['Name', '同名', '同名扩展'].sort())
    expect(rows.find(row => row.name === '同名')).toMatchObject({ both: true, complete: true })
    expect(rows.find(row => row.name === 'Name')).toMatchObject({ both: false, complete: false, leading: '', gap: null })
  })

  it('重名先保留总量最高，再保留时间更新的一条', () => {
    const rows = crossPlatformRankRows(
      data([
        topic({ id: 'high', name: 'A', value: 300, ts: 1, d1: 1 }),
        topic({ id: 'low-new', name: 'A', value: 200, ts: 999, d1: 999 }),
        topic({ id: 'tie-old', name: 'A', value: 300, ts: 2, d1: 2 }),
        topic({ id: 'tie-new', name: 'A', value: 300, ts: 3, d1: 3 }),
      ]),
      data([topic({ id: 'x', name: 'A', platform: 'xhs' })], 'xhs'),
    )
    expect(rows).toHaveLength(1)
    expect(rows[0].dy).toMatchObject({ id: 'tie-new', value: 300, ts: 3, delta: 3 })
  })

  it('avg/max/dy/xhs 均降序且空值沉底', () => {
    const dy = data([
      topic({ id: 'a', name: 'A', value: 1000, d1: 100 }),
      topic({ id: 'b', name: 'B', value: 1000, d1: 250 }),
      topic({ id: 'c', name: 'C', value: 1000, d1: null }),
      topic({ id: 'd', name: 'D', value: 1000, d1: null }),
    ])
    const xhs = data([
      topic({ id: 'a', name: 'A', platform: 'xhs', value: 1000, d1: 300 }),
      topic({ id: 'b', name: 'B', platform: 'xhs', value: 1000, d1: 100 }),
      topic({ id: 'c', name: 'C', platform: 'xhs', value: 1000, d1: 150 }),
      topic({ id: 'd', name: 'D', platform: 'xhs', value: 1000, d1: null }),
    ], 'xhs')
    expect(crossPlatformRankRows(dy, xhs, { sort: 'avg' }).map(row => row.name)).toEqual(['A', 'B', 'C', 'D'])
    expect(crossPlatformRankRows(dy, xhs, { sort: 'max' }).map(row => row.name)).toEqual(['A', 'B', 'C', 'D'])
    expect(crossPlatformRankRows(dy, xhs, { sort: 'dy' }).map(row => row.name)).toEqual(['B', 'A', 'C', 'D'])
    expect(crossPlatformRankRows(dy, xhs, { sort: 'xhs' }).map(row => row.name)).toEqual(['A', 'C', 'B', 'D'])
  })

  it('增长率分别除以本平台总量再平均，绝不把原始增量相加', () => {
    const rows = crossPlatformRankRows(
      data([topic({ id: 'd', name: 'A', value: 1000, d1: 100 })]),
      data([topic({ id: 'x', name: 'A', platform: 'xhs', value: 4000, d1: 800 })], 'xhs'),
    )
    expect(rows[0].dy?.rate).toBe(10)
    expect(rows[0].xhs?.rate).toBe(20)
    expect(rows[0].score).toBe(15)
    expect(rows[0].maxRate).toBe(20)
    expect(rows[0].leading).toBe('小红书')
    expect(rows[0].gap).toBe(10)
  })

  it('总量为零或负时增长率为空，单侧有数仍可计算均值', () => {
    const rows = crossPlatformRankRows(
      data([topic({ id: 'd', name: 'A', value: 0, d1: 100 })]),
      data([topic({ id: 'x', name: 'A', platform: 'xhs', value: 1000, d1: 50 })], 'xhs'),
    )
    expect(rows[0].dy?.rate).toBeNull()
    expect(rows[0].score).toBe(5)
    expect(rows[0].complete).toBe(false)
  })

  it('支持分类、关键词、单侧显示与 d12/d7 指标', () => {
    const dy = data([topic({ id: 'dy-id', name: 'Alpha', category: '游戏', categories: ['游戏'], d12: 12, d7: 70 })])
    const xhs = data([topic({ id: 'xhs-id', name: 'Alpha', platform: 'xhs', category: '游戏', categories: ['游戏'], d12: 24, d7: 140 })], 'xhs')
    expect(crossPlatformRankRows(dy, xhs, { q: 'DY-ID', cat: '游戏', metric: 'd12' })[0]).toMatchObject({
      metric: 'd12', dy: { delta: 12, span: null }, xhs: { delta: 24 },
    })
    expect(crossPlatformRankRows(dy, xhs, { cat: '生活' })).toEqual([])
    expect(crossPlatformRankRows(dy, null, { bothOnly: false, metric: 'd7' })[0].dy?.delta).toBe(70)
    expect(crossPlatformRankRows(dy, xhs)).toHaveLength(1)
  })
})

describe('单平台筛选、排序与汇总', () => {
  it('筛选名称/ID/分类且不修改原数组', () => {
    const rows = [topic({ id: 'a1', name: 'Alpha', category: '游戏', categories: ['游戏'] }), topic({ id: 'b2', name: 'Beta' })]
    expect(filterTopicRows(rows, { q: 'ALPHA' }).map(row => row.id)).toEqual(['a1'])
    expect(filterTopicRows(rows, { q: 'B2' }).map(row => row.id)).toEqual(['b2'])
    expect(filterTopicRows(rows, { cat: '游戏' }).map(row => row.id)).toEqual(['a1'])
    expect(rows.map(row => row.id)).toEqual(['a1', 'b2'])
  })

  it('支持 name/value/d1/d12/d7/h1/qoq/users/discussApp 排序', () => {
    const keys = ['value', 'd1', 'd12', 'd7', 'h1', 'qoq', 'users'] as const
    for (const key of keys) {
      const low = topic({ id: 'low', name: 'Alpha', [key]: -5 })
      const high = topic({ id: 'high', name: 'Beta', [key]: 10 })
      expect(filterTopicRows([low, high], { sort: key }).map(row => row.id)).toEqual(['high', 'low'])
    }
    expect(filterTopicRows([
      topic({ id: 'low-app', name: 'Alpha', discussApp: -5 }),
      topic({ id: 'high-app', name: 'Beta', discussApp: 10 }),
    ], { metric: 'discussApp' }).map(row => row.id)).toEqual(['high-app', 'low-app'])
    expect(filterTopicRows([
      topic({ id: 'b', name: 'Beta' }), topic({ id: 'a', name: 'Alpha' }),
    ], { sort: 'name' }).map(row => row.id)).toEqual(['a', 'b'])
  })

  it('metric 选择排序档位，空值始终排最后', () => {
    const rows = [
      topic({ id: 'none', name: 'None', d1: null, h1: null }),
      topic({ id: 'negative', name: 'Negative', d1: -10, h1: -20 }),
      topic({ id: 'positive', name: 'Positive', d1: 10, h1: 20 }),
    ]
    expect(filterTopicRows(rows, { metric: 'h1' }).map(row => row.id)).toEqual(['positive', 'negative', 'none'])
    expect(filterTopicRows(rows, { metric: 'd1', sort: 'asc' }).map(row => row.id)).toEqual(['negative', 'positive', 'none'])
  })
})

describe('格式化与 CSV', () => {
  it('紧凑数字按万/亿/万亿缩放并限制小数位', () => {
    expect(compactNumber(null)).toBe('—')
    expect(compactNumber(Number.NaN)).toBe('—')
    expect(compactNumber(9999)).toBe('9,999')
    expect(compactNumber(10000)).toBe('1 万')
    expect(compactNumber(12345)).toBe('1.2 万')
    expect(compactNumber(123456789, 2)).toBe('1.23 亿')
    expect(compactNumber(1234567890123)).toBe('1.2 万亿')
    expect(compactNumber(-123456789)).toBe('-1.2 亿')
  })

  it('普通数字支持千分位与可选小数位', () => {
    expect(formatNumber(undefined)).toBe('—')
    expect(formatNumber(1234.56)).toBe('1,235')
    expect(formatNumber(1234.56, 2)).toBe('1,234.56')
    expect(formatNumber(10000)).toBe('1 万')
    expect(formatNumber(12345)).toBe('1.2 万')
    expect(formatNumber(123456, 2)).toBe('12.35 万')
    expect(formatNumber(-123456789)).toBe('-1.2 亿')
  })

  it('强制按万显示时，小于一万仍显示实际值', () => {
    expect(compactNumber(123456789, 1, 'wan')).toBe('12,345.7 万')
    expect(compactNumber(0, 1, 'wan')).toBe('0')
    expect(compactNumber(9999, 1, 'wan')).toBe('9,999')
    expect(compactNumber(2122, 1, 'wan')).toBe('2,122')
    expect(compactNumber(10000, 1, 'wan')).toBe('1 万')
    expect(formatNumber(472782000, 1, 'wan')).toBe('47,278.2 万')
    expect(formatNumber(1234567890123, 0, 'wan')).toBe('123,456,789 万')
    expect(formatNumber(100, 0, 'wan')).toBe('100')
  })

  it('百分比使用 Unicode 减号，正号可关闭', () => {
    expect(formatPercent(null)).toBe('—')
    expect(formatPercent(12.34)).toBe('+12.3%')
    expect(formatPercent(-12.34)).toBe('−12.3%')
    expect(formatPercent(12.34, false)).toBe('12.3%')
    expect(formatPercent(0)).toBe('0.0%')
  })

  it('日期、时钟与跨度使用本地时间', () => {
    const ts = at(11, 9, 5)
    const pad = (value: number) => String(value).padStart(2, '0')
    const date = new Date(ts * 1000)
    expect(formatDateTime(ts)).toBe(
      `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`,
    )
    expect(formatClock(ts)).toBe(`${pad(date.getHours())}:${pad(date.getMinutes())}`)
    expect(formatClock(null)).toBe('—')
    expect(formatDuration(0.4)).toBe('24 分钟')
    expect(formatDuration(4.25)).toBe('4.3 小时')
    expect(formatDuration(null)).toBe('—')
  })

  it('CSV 单元转义逗号、双引号、换行和回车', () => {
    expect(csvCell(null)).toBe('')
    expect(csvCell('plain')).toBe('plain')
    expect(csvCell('a,b')).toBe('"a,b"')
    expect(csvCell('say "hi"')).toBe('"say ""hi"""')
    expect(csvCell('a\nb')).toBe('"a\nb"')
    expect(csvCell('a\rb')).toBe('"a\rb"')
  })

  it('downloadText 创建带 MIME 的 Blob、点击下载并延迟释放 URL', () => {
    vi.useFakeTimers()
    const createObjectURL = vi.fn((_blob: Blob) => 'blob:test')
    const revokeObjectURL = vi.fn()
    vi.stubGlobal('URL', { createObjectURL, revokeObjectURL })
    const createElement = vi.spyOn(document, 'createElement')
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined)
    expect(downloadText('a.csv', '内容', 'text/csv;charset=utf-8')).toBe(true)
    const blob = createObjectURL.mock.calls[0][0]
    expect(blob.type).toBe('text/csv;charset=utf-8')
    expect(blob.size).toBeGreaterThan(0)
    const anchor = createElement.mock.results[0].value as HTMLAnchorElement
    expect(anchor.download).toBe('a.csv')
    expect(anchor.href).toBe('blob:test')
    expect(click).toHaveBeenCalledOnce()
    expect(revokeObjectURL).not.toHaveBeenCalled()
    vi.runAllTimers()
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:test')
  })
})
