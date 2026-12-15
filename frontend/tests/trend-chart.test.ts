import { afterEach, describe, expect, it } from 'vitest'
import { createApp, defineComponent, h, nextTick, type App } from 'vue'
import TrendChart from '@/components/TrendChart.vue'
import type { ChartSeries } from '@/types'

let mounted: App | null = null

afterEach(() => {
  mounted?.unmount()
  mounted = null
  document.body.innerHTML = ''
})

function mountChart(series: ChartSeries[], mode: 'line' | 'bar' = 'bar', extra: Record<string, unknown> = {}) {
  const host = document.createElement('div')
  document.body.append(host)
  mounted = createApp(defineComponent({
    setup: () => () => h(TrendChart, { series, mode, height: 280, showLegend: true, ...extra }),
  }))
  mounted.mount(host)
  return host
}

const signedSeries: ChartSeries[] = [{
  id: 'main', name: '小时增量', platform: 'dy', color: '#2563eb',
  points: [
    { ts: 0, value: 100 },
    { ts: 1000, value: -50 },
    { ts: 2000, value: 20 },
  ],
}]

describe('TrendChart 柱状渲染', () => {
  it('按时间分桶绘制，并从零基线支持正负增量', async () => {
    const host = mountChart(signedSeries)
    await nextTick()
    const bars = [...host.querySelectorAll<SVGRectElement>('.series-bar')]
    expect(bars).toHaveLength(3)
    expect(bars.every(bar => Number(bar.getAttribute('width')) > 0)).toBe(true)

    const positiveBottom = Number(bars[0].getAttribute('y')) + Number(bars[0].getAttribute('height'))
    const negativeTop = Number(bars[1].getAttribute('y'))
    expect(Math.abs(positiveBottom - negativeTop)).toBeLessThan(0.01)
    expect(Number(bars[1].getAttribute('height'))).toBeGreaterThan(0)
    expect(host.querySelector('.legend-sample.bar')).not.toBeNull()
  })

  it('显式横轴范围时固定渲染整段 24 小时刻度，只标整点小时', async () => {
    const dayStart = new Date(2026, 0, 3, 0, 0).getTime() / 1000
    const host = mountChart([{
      id: 'main', name: '今天', platform: 'dy', color: '#2563eb',
      points: [{ ts: dayStart + 3600, value: 1 }, { ts: dayStart + 3 * 3600, value: 2 }],
    }], 'line', { domainFrom: dayStart, domainTo: dayStart + 86400 })
    await nextTick()
    // 横轴刻度是同一行上的整点小时数（y 相同），和左侧数值轴区分开
    const textOf = (node: Element): string => node.childNodes[0]?.textContent?.trim() || ''
    const nodes = [...host.querySelectorAll('text')].filter(node => /^\d+$/.test(textOf(node)))
    const axisY = Math.max(...nodes.map(node => Number(node.getAttribute('y'))))
    const labels = nodes
      .filter(node => Number(node.getAttribute('y')) === axisY)
      .map(textOf)
    expect(labels).toEqual(['0', '3', '6', '9', '12', '15', '18', '21', '24'])
  })

  it('多日横轴刻度落在午夜并只显示日期，不暴露采样碎片时刻', async () => {
    const dayStart = new Date(2026, 0, 3, 0, 0).getTime() / 1000
    const host = mountChart([{
      id: 'main', name: '近 7 天', platform: 'dy', color: '#2563eb',
      points: [
        { ts: dayStart + 3660, value: 1 },
        { ts: dayStart + 3 * 86400 + 60, value: 2 },
        { ts: dayStart + 6 * 86400 + 5 * 3600 + 60, value: 3 },
      ],
    }], 'line', { domainFrom: dayStart, domainTo: dayStart + 7 * 86400 })
    await nextTick()
    const labels = [...host.querySelectorAll('.axis-labels text')]
      .map(node => node.childNodes[0]?.textContent?.trim() || '')
      .filter(text => /^\d{2}-\d{2}/.test(text))
    expect(labels.length).toBeGreaterThanOrEqual(3)
    expect(labels.every(text => /^\d{2}-\d{2}$/.test(text))).toBe(true)
  })

  it('双系列共享时间桶且保留各自柱宽', async () => {
    const host = mountChart([
      signedSeries[0],
      { ...signedSeries[0], id: 'compare', name: '对照', secondary: true, points: signedSeries[0].points.map(point => ({ ...point, value: point.value * 10 })) },
    ])
    await nextTick()
    const bars = [...host.querySelectorAll<SVGRectElement>('.series-bar')]
    expect(bars).toHaveLength(6)
    expect(bars[0].getAttribute('x')).not.toBe(bars[3].getAttribute('x'))
    expect(Math.abs(Number(bars[0].getAttribute('x')) - Number(bars[1].getAttribute('x')))).toBeGreaterThan(100)
    expect(host.querySelectorAll('.axis-name')).toHaveLength(2)
  })

  it('按每柱3小时合并时只绘制合并后的柱，并显示对应说明', async () => {
    const host = mountChart([{
      ...signedSeries[0],
      points: [1, 2, 3, 4, 5, 6].map((value, index) => ({ ts: index * 3600, value })),
    }], 'bar', { barStepHours: 3, barAggregate: 'sum' })
    await nextTick()
    const bars = [...host.querySelectorAll<SVGRectElement>('.series-bar')]
    expect(bars).toHaveLength(2)
    expect(host.querySelector('desc')?.textContent).toContain('每根柱 3 小时')
    expect(host.querySelector('desc')?.textContent).toContain('增量求和')
  })

  it('密集柱状数据自动分桶，避免绘制不可辨认的竖条', async () => {
    const host = mountChart([{
      ...signedSeries[0],
      points: Array.from({ length: 200 }, (_, index) => ({ ts: index * 1000, value: index + 1 })),
    }])
    await nextTick()
    const bars = [...host.querySelectorAll<SVGRectElement>('.series-bar')]
    expect(bars.length).toBeGreaterThan(1)
    expect(bars.length).toBeLessThanOrEqual(56)
    expect(bars.every(bar => Number(bar.getAttribute('width')) >= 0.75)).toBe(true)
    expect(host.querySelector('desc')?.textContent).toContain('最后一次采样')
  })

  it('空间足够时柱顶标注数值，密集柱状自动省略标注', async () => {
    const wide = mountChart([{
      ...signedSeries[0],
      points: [1, 2, 3, 4, 5, 6].map((value, index) => ({ ts: index * 3600, value })),
    }], 'bar', { barStepHours: 3, barAggregate: 'sum' })
    await nextTick()
    expect(wide.querySelectorAll('.series-bar')).toHaveLength(2)
    expect(wide.querySelectorAll('.bar-label').length).toBeGreaterThan(0)
    mounted?.unmount()
    document.body.innerHTML = ''

    const dense = mountChart([{
      ...signedSeries[0],
      points: Array.from({ length: 200 }, (_, index) => ({ ts: index * 1000, value: (index + 1) * 50 })),
    }])
    await nextTick()
    expect(dense.querySelectorAll('.series-bar').length).toBeGreaterThan(1)
    expect(dense.querySelectorAll('.bar-label')).toHaveLength(0)
  })

  it('固定横轴时柱体按「时段右端」对齐，24 点档落在最后一格内', async () => {
    const dayStart = new Date(2026, 0, 3, 0, 0).getTime() / 1000
    const host = mountChart([{
      id: 'main', name: '今天', platform: 'dy', color: '#2563eb',
      points: [
        { ts: dayStart + 3600, value: 1 },
        { ts: dayStart + 2 * 3600, value: 2 },
        { ts: dayStart + 3 * 3600, value: 3 },
        { ts: dayStart + 86400, value: 4 },
      ],
    }], 'bar', { domainFrom: dayStart, domainTo: dayStart + 86400 })
    await nextTick()
    const bars = [...host.querySelectorAll<SVGRectElement>('.series-bar')]
    expect(bars).toHaveLength(4)
    const left = 62
    const right = 800 - 24
    const band = (right - left) / 24
    bars.forEach(bar => {
      const x = Number(bar.getAttribute('x'))
      const width = Number(bar.getAttribute('width'))
      expect(x).toBeGreaterThanOrEqual(left - 0.01)
      expect(x + width).toBeLessThanOrEqual(right + 0.01)
    })
    // 1 点档（截至 1 点的增量）落在第 0 格「0–1 点」，不再右移一格
    expect(Number(bars[0].getAttribute('x')) + Number(bars[0].getAttribute('width')))
      .toBeLessThanOrEqual(left + band + 0.01)
    // 24 点档落在最后一格「23–24 点」，不再溢出轴外被裁掉
    expect(Number(bars[3].getAttribute('x'))).toBeGreaterThanOrEqual(right - band - 0.01)
  })

  it('保留折线模式和键盘数据点提示', async () => {
    const host = mountChart(signedSeries, 'line')
    await nextTick()
    expect(host.querySelector('.series-line')).not.toBeNull()
    expect(host.querySelectorAll('.series-bar')).toHaveLength(0)

    const svg = host.querySelector<SVGSVGElement>('.trend-svg')!
    svg.dispatchEvent(new FocusEvent('focus'))
    await nextTick()
    expect(host.querySelector('.chart-tooltip')?.textContent).toContain('20')
    svg.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true }))
    await nextTick()
    expect(host.querySelector('.chart-tooltip')?.textContent).toContain('100')
    svg.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    await nextTick()
    expect(host.querySelector('.chart-tooltip')?.textContent).toContain('-50')
    svg.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await nextTick()
    expect(host.querySelector('.chart-tooltip')).toBeNull()
  })
})

describe('TrendChart 折线标识', () => {
  it('多系列折线每条线带线尾名称标识，平时不画数据点', async () => {
    const host = mountChart([
      { id: 'a', name: '今天', platform: 'dy', color: '#2563eb', points: [{ ts: 0, value: 10 }, { ts: 3600, value: 20 }] },
      { id: 'b', name: '昨天', platform: 'dy', color: '#d92d20', dashed: true, points: [{ ts: 0, value: 5 }, { ts: 3600, value: 15 }] },
      { id: 'c', name: '对照', platform: 'xhs', color: '#7f56d9', points: [{ ts: 0, value: 8 }, { ts: 3600, value: 12 }] },
    ], 'line')
    await nextTick()
    const tags = [...host.querySelectorAll('.series-tag')].map(node => node.textContent)
    expect(tags).toContain('今天')
    expect(tags).toContain('昨天')
    expect(tags).toContain('对照')
    expect(tags).toHaveLength(3)

    const groups = [...host.querySelectorAll('g.series')]
    expect(groups).toHaveLength(3)
    // 2026-12-11 用户要求：线上的小数据点（白边圆点）全部去掉，只在悬停时画一个高亮点
    expect(host.querySelectorAll('.series-point')).toHaveLength(0)
  })

  it('单系列折线不加线尾标识', async () => {
    const host = mountChart(signedSeries, 'line')
    await nextTick()
    expect(host.querySelectorAll('.series-tag')).toHaveLength(0)
    expect(host.querySelector('.series-point')).toBeNull()
  })

  it('多条线终点几乎重合时，线尾标签纵向拉开不重叠', async () => {
    const host = mountChart([
      { id: 'a', name: '今天', platform: 'dy', color: '#d92d20', points: [{ ts: 0, value: 100 }, { ts: 3600, value: 100 }] },
      { id: 'b', name: '昨天', platform: 'dy', color: '#2563eb', points: [{ ts: 0, value: 100 }, { ts: 3600, value: 101 }] },
      { id: 'c', name: '对照', platform: 'xhs', color: '#7f56d9', points: [{ ts: 0, value: 100 }, { ts: 3600, value: 102 }] },
    ], 'line')
    await nextTick()
    const ys = [...host.querySelectorAll('.series-tag')]
      .map(node => Number(node.getAttribute('y')))
      .sort((a, b) => a - b)
    expect(ys).toHaveLength(3)
    // 三条线的终点值只差 2，原始 y 几乎同一点：排布后仍要保持至少一个字高的间距
    for (let index = 1; index < ys.length; index += 1) {
      expect(ys[index] - ys[index - 1]).toBeGreaterThanOrEqual(17)
    }
  })

  it('线尾标识与图例都用 tagLabel（主题名 · 日期）', async () => {
    const host = mountChart([
      { id: 'a', name: '今天', platform: 'dy', color: '#2563eb', tagLabel: '11-30', points: [{ ts: 0, value: 10 }, { ts: 3600, value: 20 }] },
      { id: 'b', name: '昨天', platform: 'dy', color: '#d92d20', tagLabel: '11-29', points: [{ ts: 0, value: 5 }, { ts: 3600, value: 15 }] },
    ], 'line')
    await nextTick()
    const tags = [...host.querySelectorAll('.series-tag')].map(node => node.textContent)
    expect(tags).toContain('11-30')
    expect(tags).toContain('11-29')
    const legend = host.querySelector('.trend-legend')?.textContent ?? ''
    expect(legend).toContain('11-30')
    expect(legend).toContain('11-29')
  })

  it('线尾标识不重叠：数值接近的系列标签上下错开', async () => {
    const host = mountChart([
      { id: 'a', name: '甲', platform: 'dy', color: '#2563eb', points: [{ ts: 0, value: 10 }, { ts: 3600, value: 10 }] },
      { id: 'b', name: '乙', platform: 'dy', color: '#d92d20', points: [{ ts: 0, value: 10 }, { ts: 3600, value: 10.2 }] },
    ], 'line')
    await nextTick()
    const tags = [...host.querySelectorAll<SVGTextElement>('.series-tag')]
    expect(tags).toHaveLength(2)
    const ys = tags.map(node => Number(node.getAttribute('y')))
    expect(Math.abs(ys[0] - ys[1])).toBeGreaterThanOrEqual(12)
  })

  it('只有一档数据（刚过 0 点还没采到第二个点）的系列不出线尾标签', async () => {
    const host = mountChart([
      { id: 'a', name: '今天', platform: 'dy', color: '#2563eb', tagLabel: '12-13', points: [{ ts: 0, value: 0 }] },
      { id: 'b', name: '昨天', platform: 'dy', color: '#d92d20', tagLabel: '12-12', points: [{ ts: 0, value: 5 }, { ts: 3600, value: 15 }] },
    ], 'line')
    await nextTick()
    const tags = [...host.querySelectorAll('.series-tag')].map(node => node.textContent)
    expect(tags).toEqual(['12-12'])
  })
})
