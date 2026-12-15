import { describe, expect, it } from 'vitest'
import type { ChartSeries } from '@/types'
import { bucketBarSeries, buildDomains, estTextWidth, fitAxisMargin, nearestPoint, niceTicks, niceTimeTicks } from '@/components/TrendChart.vue'

function series(id: string, values: number[], secondary = false): ChartSeries {
  return {
    id,
    name: id,
    platform: 'dy',
    secondary,
    points: values.map((value, index) => ({ ts: index * 1000, value })),
  }
}
describe('niceTicks', () => {
  it('creates readable, ascending ticks that cover the input range', () => {
    const ticks = niceTicks(3, 97)
    expect(ticks.length).toBeGreaterThanOrEqual(4)
    expect(ticks.length).toBeLessThanOrEqual(7)
    expect(ticks[0]).toBeLessThanOrEqual(3)
    expect(ticks[ticks.length - 1]).toBeGreaterThanOrEqual(97)
    expect(ticks).toEqual([...ticks].sort((a, b) => a - b))
    const differences = ticks.slice(1).map((tick, index) => Number((tick - ticks[index]).toFixed(8)))
    expect(new Set(differences).size).toBe(1)
  })

  it('expands a flat series instead of dividing by zero', () => {
    const ticks = niceTicks(42, 42)
    expect(ticks[0]).toBeLessThan(42)
    expect(ticks[ticks.length - 1]).toBeGreaterThan(42)
    expect(ticks.every(Number.isFinite)).toBe(true)
  })

  it('handles zero, negative ranges, and invalid bounds safely', () => {
    expect(niceTicks(0, 0)).toContain(0)
    expect(niceTicks(-20, -2)[0]).toBeLessThanOrEqual(-20)
    expect(niceTicks(Number.NaN, 10)).toEqual([0, 1])
    expect(niceTicks(1, Number.POSITIVE_INFINITY)).toEqual([0, 1])
  })
})

describe('fitAxisMargin', () => {
  it('keeps the base margin when tick labels are short', () => {
    expect(fitAxisMargin(['0', '1,000 万'], 12, 78)).toBe(78)
    expect(fitAxisMargin([], 12, 62)).toBe(62)
  })

  it('grows the margin so a wide label never leaves the canvas', () => {
    // 20px 轴字号（≤520px 屏）下「1,000 万」比固定 62 的左边距宽，必须撑开
    const margin = fitAxisMargin(['1,000 万', '2,000 万'], 20, 62)
    expect(margin).toBeGreaterThan(62)
    expect(margin).toBeGreaterThanOrEqual(Math.ceil(estTextWidth('1,000 万', 20)) + 20)
  })

  it('estimates CJK characters wider than latin ones', () => {
    expect(estTextWidth('万', 10)).toBe(10)
    expect(estTextWidth('00', 10)).toBeCloseTo(12.4)
    expect(estTextWidth('', 10)).toBe(0)
  })
})

describe('buildDomains', () => {
  it('keeps primary and secondary value ranges independent', () => {
    const result = buildDomains([series('primary', [10, 20]), series('secondary', [1000, 2000], true)])
    expect(result.hasSecondary).toBe(true)
    expect(result.primary.max).toBeLessThan(100)
    expect(result.secondary.min).toBeGreaterThanOrEqual(1000)
    expect(result.secondary.max).toBeGreaterThanOrEqual(2000)
  })

  it('uses the left axis when every populated series is secondary', () => {
    const result = buildDomains([series('a', [100, 200], true), series('b', [300, 400], true)])
    expect(result.hasSecondary).toBe(false)
    expect(result.primary.max).toBeGreaterThanOrEqual(400)
    expect(result.secondary).toEqual({ min: 0, max: 1, ticks: [0, 1] })
  })

  it('includes zero on both sides for signed bar-series domains', () => {
    const positive = buildDomains([series('positive', [12, 30])], true).primary
    const negative = buildDomains([series('negative', [-30, -12])], true).primary
    const mixed = buildDomains([series('mixed', [-30, 12, 40])], true).primary
    expect(positive.min).toBe(0)
    expect(negative.max).toBe(0)
    expect(mixed.min).toBeLessThanOrEqual(-30)
    expect(mixed.max).toBeGreaterThanOrEqual(40)
  })

  it('includes zero on request and returns a usable empty domain', () => {
    expect(buildDomains([series('positive', [12, 30])], true).primary.min).toBe(0)
    expect(buildDomains([series('negative', [-30, -12])], true).primary.max).toBe(0)
    expect(buildDomains([], true).primary).toEqual({ min: 0, max: 1, ticks: [0, 1] })
  })
})

describe('bucketBarSeries', () => {
  it('groups every bar into an exact multi-hour window and aggregates the values', () => {
    const hourly: ChartSeries = {
      ...series('hourly', [1, 2, 3, 4, 5, 6]),
      points: [1, 2, 3, 4, 5, 6].map((value, index) => ({ ts: index * 3600, value })),
    }
    const summed = bucketBarSeries([hourly], 56, 3 * 3600, 'sum')[0]
    expect(summed.points.map(point => [point.ts, point.value])).toEqual([
      [2 * 3600, 6],
      [5 * 3600, 15],
    ])
    const latest = bucketBarSeries([hourly], 56, 3 * 3600, 'last')[0]
    expect(latest.points.map(point => [point.ts, point.value])).toEqual([
      [2 * 3600, 3],
      [5 * 3600, 6],
    ])
  })

  it('24 小时柱按自然日分桶，0 点样本归给前一天', () => {
    const dayStart = new Date(2026, 0, 3, 0, 0).getTime() / 1000
    const daily: ChartSeries = {
      ...series('daily', [1, 2, 3, 4]),
      points: [
        { ts: dayStart + 3600, value: 1 },
        { ts: dayStart + 23 * 3600, value: 2 },
        { ts: dayStart + 86400, value: 3 },
        { ts: dayStart + 86400 + 3600, value: 4 },
      ],
    }
    const summed = bucketBarSeries([daily], 56, 86400, 'sum')[0]
    expect(summed.points.map(point => [point.ts, point.value])).toEqual([
      [dayStart + 86400, 6],
      [dayStart + 2 * 86400, 4],
    ])
    const latest = bucketBarSeries([daily], 56, 86400, 'last')[0]
    // 1/3 的柱取当天最后读数：截至 1/4 0 点的收盘值 3
    expect(latest.points.map(point => [point.ts, point.value])).toEqual([
      [dayStart + 86400, 3],
      [dayStart + 2 * 86400, 4],
    ])
  })

  it('自然日分桶按归档钟点归属：:01 采集的 0 点档样本也算前一天', () => {
    const dayStart = new Date(2026, 0, 3, 0, 0).getTime() / 1000
    const sampled: ChartSeries = {
      ...series('sampled', [1, 2, 3]),
      points: [
        { ts: dayStart + 23 * 3600 + 60, value: 1 },    // 1/3 23:01
        { ts: dayStart + 86400 + 60, value: 2 },        // 1/4 00:01 = 1/3 的 24 点收盘
        { ts: dayStart + 86400 + 3600 + 60, value: 3 }, // 1/4 01:01
      ],
    }
    const summed = bucketBarSeries([sampled], 56, 86400, 'sum')[0]
    expect(summed.points.map(point => [point.ts, point.value])).toEqual([
      [dayStart + 86400, 3],
      [dayStart + 2 * 86400, 3],
    ])
    const latest = bucketBarSeries([sampled], 56, 86400, 'last')[0]
    expect(latest.points.map(point => [point.ts, point.value])).toEqual([
      [dayStart + 86400, 2],
      [dayStart + 2 * 86400, 3],
    ])
  })

  it('limits dense bars while preserving the last sample and its real timestamp', () => {
    const input = series('dense', Array.from({ length: 200 }, (_, index) => index + 1))
    const result = bucketBarSeries([input], 20)[0]
    expect(result.points.length).toBeLessThanOrEqual(20)
    expect(result.points.length).toBeGreaterThan(1)
    const last = result.points[result.points.length - 1]
    expect(last?.value).toBe(200)
    expect(last?.sourceTs).toBe(199000)
    expect(input.points).toHaveLength(200)
  })

  it('keeps sparse series unchanged and aligns dense series to shared buckets', () => {
    const sparse = series('sparse', [10, 20])
    expect(bucketBarSeries([sparse], 20)[0].points).toEqual(sparse.points)

    const dense = series('dense', Array.from({ length: 100 }, (_, index) => index + 1))
    const offset = { ...series('offset', Array.from({ length: 100 }, (_, index) => index + 2)), points: dense.points.map(point => ({ ...point, ts: point.ts + 500 })) }
    const result = bucketBarSeries([dense, offset], 20)
    expect(result[0].points.map(point => point.ts)).toEqual(result[1].points.map(point => point.ts))
  })
})

describe('niceTimeTicks', () => {
  it('刻度对齐整点/午夜，不落采样碎片时刻', () => {
    const dayStart = new Date(2026, 0, 3, 0, 0).getTime() / 1000
    expect(niceTimeTicks(dayStart, dayStart + 86400)).toEqual(
      [0, 6, 12, 18, 24].map(hours => dayStart + hours * 3600),
    )
    const week = niceTimeTicks(dayStart, dayStart + 7 * 86400)
    expect(week.length).toBeGreaterThanOrEqual(3)
    expect(week.every(ts => new Date(ts * 1000).getHours() === 0)).toBe(true)
  })

  it('非法区间返回空刻度', () => {
    expect(niceTimeTicks(100, 100)).toEqual([])
    expect(niceTimeTicks(Number.NaN, 200)).toEqual([])
  })
})

describe('nearestPoint', () => {
  it('finds the closest timestamp across all series', () => {
    const input: ChartSeries[] = [
      series('a', [10, 20]),
      { ...series('b', [30, 40], true), points: [{ ts: 1400, value: 30 }, { ts: 2600, value: 40 }] },
    ]
    expect(nearestPoint(input, 1450)).toEqual({ seriesId: 'b', ts: 1400, value: 30 })
    expect(nearestPoint(input, 2400)).toEqual({ seriesId: 'b', ts: 2600, value: 40 })
  })

  it('returns null for empty or invalid input', () => {
    expect(nearestPoint([], 0)).toBeNull()
    expect(nearestPoint([series('a', [1])], Number.NaN)).toBeNull()
  })
})
