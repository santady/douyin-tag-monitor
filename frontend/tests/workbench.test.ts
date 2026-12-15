import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, type App } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createPinia, setActivePinia } from 'pinia'
import type { ApiClient } from '@/api'
import { createApiClient } from '@/api'
import type { PlatformData, TopicRow } from '@/types'
import { useAppStore } from '@/stores/app'
import WorkbenchPage from '@/pages/WorkbenchPage.vue'

vi.mock('@/api', () => ({ createApiClient: vi.fn() }))
vi.mock('@/components/TrendChart.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      props: {
        series: { type: Array, required: true },
        mode: { type: String, default: 'line' },
        barStepHours: { type: Number, default: 0 },
        barAggregate: { type: String, default: 'last' },
        domainFrom: { type: Number, default: null },
        domainTo: { type: Number, default: null },
      },
      setup(props) {
        return () => h('pre', {
          class: 'chart-probe',
          'data-mode': props.mode,
          'data-bar-step-hours': props.barStepHours,
          'data-bar-aggregate': props.barAggregate,
          'data-domain-from': props.domainFrom,
          'data-domain-to': props.domainTo,
        }, JSON.stringify(props.series))
      },
    }),
  }
})

function row(platform: 'dy' | 'xhs', id: string, name: string): TopicRow {
  return {
    platform, id, name, category: '测试', categories: ['测试'], value: 20, secondary: 5,
    ts: 200, count: 2, d1: 10, d12: 5, d7: 15, h1: 1, du1: 1, span1: 24,
    span12: 12, span7: 168, d1Prev: 8, spanPrev: 24, qoq: 25,
  }
}

function platformData(platform: 'dy' | 'xhs', topic: TopicRow): PlatformData {
  return {
    platform,
    topics: [],
    rows: [topic],
    history: { [topic.id]: [{ ts: 100, value: 10, secondary: 4, source: 1 }, { ts: 200, value: 20, secondary: 5, source: 1 }] },
    meta: {},
    loadedAt: 200,
  }
}

let mounted: App<Element> | null = null

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
})

afterEach(() => {
  mounted?.unmount()
  mounted = null
  document.body.innerHTML = ''
})

describe('数据工作台历史状态', () => {
  it('趋势对照把昨日同期对齐当前时间轴，并支持小红书同名曲线', async () => {
    const latest = new Date(2026, 0, 2, 12, 1).getTime() / 1000
    const day = 86400
    const current = { ...row('dy', 'dy-id', '同名对照'), ts: latest, value: 145 }
    const cross = { ...row('xhs', 'xhs-id', '同名对照'), ts: latest, value: 110 }
    const currentHistory = [
      { ts: latest - day - 2 * 3600, value: 80, secondary: 1, source: 1 },
      { ts: latest - day, value: 90, secondary: 1, source: 1 },
      { ts: latest - day + 10 * 3600, value: 100, secondary: 1, source: 1 },
      { ts: latest - 2 * 3600, value: 130, secondary: 1, source: 1 },
      { ts: latest, value: 145, secondary: 1, source: 1 },
    ]
    const crossHistory = [
      { ts: latest - day - 2 * 3600, value: 70, secondary: 1, source: 1 },
      { ts: latest - day, value: 80, secondary: 1, source: 1 },
      { ts: latest - day + 10 * 3600, value: 95, secondary: 1, source: 1 },
      { ts: latest - 2 * 3600, value: 110, secondary: 1, source: 1 },
      { ts: latest, value: 120, secondary: 1, source: 1 },
    ]
    vi.mocked(createApiClient).mockReturnValue({
      loadHistorySeries: vi.fn(async (side: 'dy' | 'xhs', id: string) => ({
        history: { [id]: side === 'dy' ? currentHistory : crossHistory },
      })),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = { ...platformData('dy', current), history: { [current.id]: currentHistory } }
    store.data.xhs = { ...platformData('xhs', cross), history: { [cross.id]: crossHistory } }
    store.platform = 'dy'
    store.selectedId = current.id
    store.trendMode = 'total'
    store.rangeDays = 1

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/topic/:platform/:id', component: WorkbenchPage }],
    })
    await router.push('/topic/dy/dy-id')
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp({ render: () => h(WorkbenchPage) })
      .use(pinia)
      .use(router)
      .component('AppIcon', defineComponent({ render: () => h('i') }))
      .component('MetricDelta', defineComponent({ render: () => h('span') }))
      .component('EmptyState', defineComponent({ render: () => h('div') }))
    mounted.mount(host)
    await nextTick()
    await nextTick()
    await nextTick()

    const series = () => JSON.parse(host.querySelector('.chart-probe')?.textContent || '[]') as Array<{
      id: string
      secondary?: boolean
      points: Array<{ ts: number; value: number }>
    }>
    const yesterdayButton = [...host.querySelectorAll<HTMLButtonElement>('.compare-controls button')]
      .find(button => button.textContent?.trim() === '对比昨天')
    expect(yesterdayButton).toBeTruthy()
    expect([...host.querySelectorAll<HTMLButtonElement>('.compare-controls button')].map(button => button.textContent?.trim()))
      .toEqual(['对比昨天', '小红书曲线'])
    expect(series().find(item => item.id === 'cross:xhs')).toBeFalsy()

    const crossButton = [...host.querySelectorAll<HTMLButtonElement>('.compare-controls button')]
      .find(button => button.textContent?.trim() === '小红书曲线')
    crossButton!.click()
    await nextTick()
    await nextTick()
    await nextTick()
    expect(series().find(item => item.id === 'cross:xhs')).toBeTruthy()

    yesterdayButton!.click()
    await nextTick()
    await nextTick()
    await nextTick()
    const withYesterday = series()
    expect(withYesterday.find(item => item.id === 'cross:xhs')?.secondary).toBe(true)
    // 昨日曲线画满昨天整天（0 点→24 点），今天只到最新采样
    expect(withYesterday.find(item => item.id === 'day:1')?.points).toEqual([
      { ts: latest - 2 * 3600, value: 80 },
      { ts: latest, value: 90 },
      { ts: latest + 10 * 3600, value: 100 },
    ])

    const deltaButton = [...host.querySelectorAll<HTMLButtonElement>('button')]
      .find(button => button.textContent?.trim() === '小时增量')
    deltaButton!.click()
    await nextTick()
    await nextTick()
    await nextTick()
    expect(series().some(item => item.id === 'cross:xhs')).toBe(true)
    expect(series().some(item => item.id === 'day:1')).toBe(true)
  })
  it('对比昨天时横轴统一从今天 0 点起，并回取昨日 0 点前的数据', async () => {
    const day = 86400
    const latest = new Date(2026, 0, 3, 3, 0).getTime() / 1000
    const todayStart = new Date(2026, 0, 3, 0, 0).getTime() / 1000
    const current = { ...row('dy', 'dy-id', '零点对齐'), ts: latest, value: 42 }
    const history = [
      { ts: latest - 26 * 3600, value: 10, secondary: 1, source: 1 },
      { ts: latest - day, value: 20, secondary: 1, source: 1 },
      { ts: latest - 20 * 3600, value: 15, secondary: 1, source: 1 },
      { ts: latest - 3 * 3600, value: 30, secondary: 1, source: 1 },
      { ts: latest, value: 42, secondary: 1, source: 1 },
    ]
    const loadHistorySeries = vi.fn(async (
      _side: 'dy' | 'xhs',
      id: string,
      _options?: { from?: number; to?: number; days?: number },
    ) => ({
      history: { [id]: history },
    }))
    vi.mocked(createApiClient).mockReturnValue({ loadHistorySeries } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = { ...platformData('dy', current), history: { [current.id]: history } }
    store.platform = 'dy'
    store.selectedId = current.id
    store.trendMode = 'total'
    store.rangeDays = 1

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/topic/:platform/:id', component: WorkbenchPage }],
    })
    await router.push('/topic/dy/dy-id')
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp({ render: () => h(WorkbenchPage) })
      .use(pinia)
      .use(router)
      .component('AppIcon', defineComponent({ render: () => h('i') }))
      .component('MetricDelta', defineComponent({ render: () => h('span') }))
      .component('EmptyState', defineComponent({ render: () => h('div') }))
    mounted.mount(host)
    await nextTick()
    await nextTick()
    await nextTick()

    const series = () => JSON.parse(host.querySelector('.chart-probe')?.textContent || '[]') as Array<{
      id: string
      points: Array<{ ts: number; value: number }>
    }>
    // 未开对比时仍是 24 小时滚动窗口，会带上跨零点的旧点
    expect(series().find(item => item.id === 'main')?.points[0].ts).toBe(latest - day)

    const yesterdayButton = [...host.querySelectorAll<HTMLButtonElement>('.compare-controls button')]
      .find(button => button.textContent?.trim() === '对比昨天')
    yesterdayButton!.click()
    await nextTick()
    await nextTick()
    await nextTick()
    await nextTick()

    const withYesterday = series()
    const main = withYesterday.find(item => item.id === 'main')?.points ?? []
    const prior = withYesterday.find(item => item.id === 'day:1')?.points ?? []
    expect(main.map(point => point.ts)).toEqual([todayStart, latest])
    // 昨日曲线回填昨天整天：落在今天同钟点上，包括今天还没走到的时段；
    // 终点用「今天 0 点」读数补到 24 点（= 第二天 0 点），不停在 23 点档
    expect(prior).toEqual([
      { ts: todayStart + 3600, value: 10 },
      { ts: todayStart + 3 * 3600, value: 20 },
      { ts: todayStart + 7 * 3600, value: 15 },
      { ts: todayStart + day, value: 30 },
    ])
    expect(prior.some(point => point.ts > latest)).toBe(true)
    // 横轴固定 0 点→24 点，不随最新采样时刻收缩
    const probe = host.querySelector('.chart-probe')
    expect(probe?.getAttribute('data-domain-from')).toBe(String(todayStart))
    expect(probe?.getAttribute('data-domain-to')).toBe(String(todayStart + day))
    expect(host.querySelector('.range-summary')?.textContent).toContain('横轴 0–24 点')
    const timeSelect = [...host.querySelectorAll('label.compact-select')]
      .find(label => label.textContent?.trim().startsWith('时间'))
      ?.querySelector('select')
    expect(timeSelect?.disabled).toBe(true)
  })
  it('刚过 0 点当天只有一档数据时，当天这条线整条不出（图例、线尾都不显示当天）', async () => {
    const day = 86400
    const latest = new Date(2026, 0, 3, 0, 1).getTime() / 1000
    const todayStart = new Date(2026, 0, 3, 0, 0).getTime() / 1000
    const current = { ...row('dy', 'dy-id', '零点无数据'), ts: latest, value: 42 }
    const history = [
      { ts: todayStart - day + 3600, value: 10, secondary: 1, source: 1 },
      { ts: todayStart - day + 3 * 3600, value: 20, secondary: 1, source: 1 },
      { ts: todayStart - day + 23 * 3600, value: 30, secondary: 1, source: 1 },
      { ts: latest, value: 42, secondary: 1, source: 1 },
    ]
    vi.mocked(createApiClient).mockReturnValue({
      loadHistorySeries: vi.fn(async (_side: 'dy' | 'xhs', id: string) => ({ history: { [id]: history } })),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = { ...platformData('dy', current), history: { [current.id]: history } }
    store.platform = 'dy'
    store.selectedId = current.id
    store.trendMode = 'total'
    store.rangeDays = 1

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/topic/:platform/:id', component: WorkbenchPage }],
    })
    await router.push('/topic/dy/dy-id')
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp({ render: () => h(WorkbenchPage) })
      .use(pinia)
      .use(router)
      .component('AppIcon', defineComponent({ render: () => h('i') }))
      .component('MetricDelta', defineComponent({ render: () => h('span') }))
      .component('EmptyState', defineComponent({ render: () => h('div') }))
    mounted.mount(host)
    await nextTick()
    await nextTick()
    await nextTick()

    const yesterdayButton = [...host.querySelectorAll<HTMLButtonElement>('.compare-controls button')]
      .find(button => button.textContent?.trim() === '对比昨天')
    yesterdayButton!.click()
    await nextTick()
    await nextTick()
    await nextTick()
    await nextTick()

    const series = JSON.parse(host.querySelector('.chart-probe')?.textContent || '[]') as Array<{ id: string }>
    expect(series.some(item => item.id === 'main')).toBe(false)
    expect(series.some(item => item.id === 'day:1')).toBe(true)
  })

  it('采集落在 :01 时昨日曲线也画到 24 点，0 点档样本归昨天', async () => {
    const day = 86400
    const latest = new Date(2026, 0, 3, 3, 1).getTime() / 1000
    const todayStart = new Date(2026, 0, 3, 0, 0).getTime() / 1000
    const current = { ...row('dy', 'dy-id', '零点对齐'), ts: latest, value: 42 }
    const history = [
      { ts: latest - 26 * 3600, value: 10, secondary: 1, source: 1 },  // 1/2 01:01
      { ts: latest - 11 * 3600, value: 15, secondary: 1, source: 1 },  // 1/2 16:01
      { ts: todayStart + 60, value: 30, secondary: 1, source: 1 },     // 1/3 00:01 = 昨天 24 点收盘
      { ts: latest, value: 42, secondary: 1, source: 1 },
    ]
    vi.mocked(createApiClient).mockReturnValue({
      loadHistorySeries: vi.fn(async () => ({ history: { [current.id]: history } })),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = { ...platformData('dy', current), history: { [current.id]: history } }
    store.platform = 'dy'
    store.selectedId = current.id
    store.trendMode = 'total'
    store.rangeDays = 1

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/topic/:platform/:id', component: WorkbenchPage }],
    })
    await router.push('/topic/dy/dy-id')
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp({ render: () => h(WorkbenchPage) })
      .use(pinia)
      .use(router)
      .component('AppIcon', defineComponent({ render: () => h('i') }))
      .component('MetricDelta', defineComponent({ render: () => h('span') }))
      .component('EmptyState', defineComponent({ render: () => h('div') }))
    mounted.mount(host)
    await nextTick()
    await nextTick()
    await nextTick()

    const series = () => JSON.parse(host.querySelector('.chart-probe')?.textContent || '[]') as Array<{
      id: string
      points: Array<{ ts: number; value: number }>
    }>
    const yesterdayButton = [...host.querySelectorAll<HTMLButtonElement>('.compare-controls button')]
      .find(button => button.textContent?.trim() === '对比昨天')
    yesterdayButton!.click()
    await nextTick()
    await nextTick()
    await nextTick()
    await nextTick()

    const prior = series().find(item => item.id === 'day:1')?.points ?? []
    expect(prior).toEqual([
      { ts: todayStart + 3600 + 60, value: 10 },
      { ts: todayStart + 16 * 3600 + 60, value: 15 },
      // 00:01 采样是昨天的 24 点收盘：归昨天并顶到 24:00
      { ts: todayStart + day, value: 30 },
    ])
    expect(prior[prior.length - 1].ts).toBe(todayStart + day)
  })
  it('抖音趋势指标可切换为参与人数', async () => {
    const base = new Date(2026, 0, 1, 10, 0).getTime() / 1000
    const current = { ...row('dy', 'dy-id', '抖音测试'), ts: base + 7200, value: 190 }
    const history = [
      { ts: base, value: 100, secondary: 10, source: 1 },
      { ts: base + 3600, value: 160, secondary: 12, source: 1 },
      { ts: base + 7200, value: 190, secondary: 15, source: 1 },
    ]
    vi.mocked(createApiClient).mockReturnValue({
      loadHistorySeries: vi.fn(async () => ({ history: { [current.id]: history } })),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = { ...platformData('dy', current), history: { [current.id]: history } }
    store.data.xhs = platformData('xhs', row('xhs', 'xhs-other', '其他主题'))
    store.platform = 'dy'
    store.selectedId = current.id
    store.trendMode = 'total'

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/topic/:platform/:id', component: WorkbenchPage }],
    })
    await router.push('/topic/dy/dy-id')
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp({ render: () => h(WorkbenchPage) })
      .use(pinia)
      .use(router)
      .component('AppIcon', defineComponent({ render: () => h('i') }))
      .component('MetricDelta', defineComponent({ render: () => h('span') }))
      .component('EmptyState', defineComponent({ render: () => h('div') }))
    mounted.mount(host)
    await nextTick()
    await nextTick()
    await nextTick()

    const select = host.querySelector<HTMLSelectElement>('select[aria-label="趋势指标"]')
    expect(select).toBeTruthy()
    expect([...select!.options].map(option => option.textContent?.trim())).toEqual(['播放量', '参与人数', '人均播放', '日增衰减率'])
    select!.value = 'users'
    select!.dispatchEvent(new Event('change'))
    await nextTick()
    const series = JSON.parse(host.querySelector('.chart-probe')?.textContent || '[]') as Array<{
      id: string; name: string; points: Array<{ ts: number; value: number }>
    }>
    expect(series.find(item => item.id === 'main')?.name).toBe('参与人数')
    expect(series.find(item => item.id === 'main')?.points).toEqual([
      { ts: base, value: 10 },
      { ts: base + 3600, value: 12 },
      { ts: base + 7200, value: 15 },
    ])
    expect([...host.querySelectorAll('.samples-card thead th')].map(cell => cell.textContent?.trim())).toEqual(['采样时间', '播放量', '播放量较前次', '参与人数', '参与人数较前次', '来源'])
    expect(host.querySelector('.samples-card tbody tr td:nth-child(2)')?.textContent?.trim()).toBe('190')
    expect(host.querySelector('.samples-card tbody tr td:nth-child(4)')?.textContent?.trim()).toBe('15')
    expect(host.querySelectorAll('.other-metric-card')).toHaveLength(0)
    store.trendMode = 'delta'
    await nextTick()
    const deltaSeries = JSON.parse(host.querySelector('.chart-probe')?.textContent || '[]') as Array<{
      id: string; name: string; points: Array<{ ts: number; value: number }>
    }>
    expect(deltaSeries.find(item => item.id === 'main')?.points).toEqual([
      { ts: base + 3600, value: 2 },
      { ts: base + 7200, value: 3 },
    ])
  })
  it('小红书趋势指标可切换 笔记数和讨论量', async () => {
    const base = new Date(2026, 0, 1, 10, 0).getTime() / 1000
    const current = { ...row('xhs', 'xhs-id', '小红书测试'), ts: base + 7200, value: 190 }
    const history = [
      { ts: base, value: 100, secondary: 10, source: 1 },
      { ts: base + 3600, value: 160, secondary: 12, source: 1 },
      { ts: base + 7200, value: 190, secondary: 15, source: 1 },
    ]
    const discuss = [
      { ts: base, value: 1000 },
      { ts: base + 3600, value: 1100 },
      { ts: base + 7200, value: 1500 },
    ]
    vi.mocked(createApiClient).mockReturnValue({
      loadHistorySeries: vi.fn(async () => ({ history: { [current.id]: history } })),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = platformData('dy', row('dy', 'dy-other', '其他主题'))
    store.data.xhs = { ...platformData('xhs', current), history: { [current.id]: history }, discuss: { [current.id]: discuss } }
    store.platform = 'xhs'
    store.selectedId = current.id
    store.trendMode = 'total'

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/topic/:platform/:id', component: WorkbenchPage }],
    })
    await router.push('/topic/xhs/xhs-id')
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp({ render: () => h(WorkbenchPage) })
      .use(pinia)
      .use(router)
      .component('AppIcon', defineComponent({ render: () => h('i') }))
      .component('MetricDelta', defineComponent({ render: () => h('span') }))
      .component('EmptyState', defineComponent({ render: () => h('div') }))
    mounted.mount(host)
    await nextTick()
    await nextTick()
    await nextTick()

    const select = host.querySelector<HTMLSelectElement>('select[aria-label="趋势指标"]')
    expect(select).toBeTruthy()
    expect([...select!.options].map(option => option.textContent?.trim())).toEqual(['浏览量', '笔记数', '讨论量', '内容密度', '互动强度', '日增衰减率'])
    const seriesFor = () => JSON.parse(host.querySelector('.chart-probe')?.textContent || '[]') as Array<{
      id: string; name: string; points: Array<{ ts: number; value: number }>
    }>
    select!.value = 'posts'
    select!.dispatchEvent(new Event('change'))
    await nextTick()
    expect(seriesFor().find(item => item.id === 'main')?.points).toEqual([
      { ts: base, value: 10 },
      { ts: base + 3600, value: 12 },
      { ts: base + 7200, value: 15 },
    ])
    expect([...host.querySelectorAll('.samples-card thead th')].map(cell => cell.textContent?.trim())).toEqual(['采样时间', '浏览量', '浏览量较前次', '笔记数', '笔记数较前次', '讨论量', '讨论较前次', '来源'])
    select!.value = 'discuss'
    select!.dispatchEvent(new Event('change'))
    await nextTick()
    expect(seriesFor().find(item => item.id === 'main')?.points).toEqual([
      { ts: base, value: 1000 },
      { ts: base + 3600, value: 1100 },
      { ts: base + 7200, value: 1500 },
    ])
    expect([...host.querySelectorAll('.samples-card thead th')].map(cell => cell.textContent?.trim())).toEqual(['采样时间', '浏览量', '浏览量较前次', '笔记数', '笔记数较前次', '讨论量', '讨论较前次', '来源'])
    expect(host.querySelector('.samples-card tbody tr td:nth-child(6)')?.textContent?.trim()).toBe('1,500')
    expect(host.querySelector('.samples-card tbody tr td:nth-child(7) .delta')?.textContent?.trim()).toBe('+400')
    // 小红书 8 列：列头与数据单元格的右对齐必须逐列一致
    const headerAligned = [...host.querySelectorAll('.samples-card thead th')].map(cell => cell.classList.contains('num'))
    const firstRowAligned = [...host.querySelectorAll('.samples-card tbody tr:first-child > td')].map(cell => cell.classList.contains('num'))
    expect(firstRowAligned).toEqual(headerAligned)
    expect(host.querySelectorAll('.samples-card tbody tr:first-child > td')).toHaveLength(8)
    expect(host.querySelectorAll('.other-metric-card')).toHaveLength(0)
  })
  it('小时采样明细展示全部原始采样，不按小时去重或限制 168 条', async () => {
    const base = new Date(2026, 0, 1, 10, 0).getTime() / 1000
    const history = Array.from({ length: 180 }, (_, index) => ({
      ts: base + index * 10,
      value: index + 1,
      secondary: index + 2,
      source: index % 2,
    }))
    const current = { ...row('dy', 'dy-id', '全部采样'), ts: history[history.length - 1].ts, value: 180 }
    const loadHistorySeries = vi.fn(async () => ({ history: { [current.id]: history } }))
    vi.mocked(createApiClient).mockReturnValue({ loadHistorySeries } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = { ...platformData('dy', current), history: { [current.id]: history } }
    store.data.xhs = platformData('xhs', row('xhs', 'xhs-other', '其他主题'))
    store.platform = 'dy'
    store.selectedId = current.id
    store.trendMode = 'total'
    store.rangeDays = 1 / 24

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/topic/:platform/:id', component: WorkbenchPage }],
    })
    await router.push('/topic/dy/dy-id')
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp({ render: () => h(WorkbenchPage) })
      .use(pinia)
      .use(router)
      .component('AppIcon', defineComponent({ render: () => h('i') }))
      .component('MetricDelta', defineComponent({
        props: { value: { type: Number, default: null } },
        setup: props => () => h('span', { class: 'delta-probe' }, props.value == null ? '' : String(props.value)),
      }))
      .component('EmptyState', defineComponent({ render: () => h('div') }))
    mounted.mount(host)

    await vi.waitFor(() => expect(host.querySelectorAll('.samples-card tbody tr')).toHaveLength(180))
    expect(loadHistorySeries).toHaveBeenCalledWith('dy', current.id, { days: 36500, force: false })
    expect(host.querySelector('.samples-card .tag')?.textContent?.trim()).toBe('180 条')
    expect(host.querySelector('.samples-card tbody tr td:nth-child(2)')?.textContent?.trim()).toBe('180')
    expect(host.querySelector('.samples-card tbody tr td:nth-child(4)')?.textContent?.trim()).toBe('181')
    expect(host.querySelector('.samples-card tbody tr .delta')?.textContent).toBe('+1')
    expect(host.querySelectorAll('.samples-card tbody tr:first-child .delta')[1]?.textContent).toBe('+1')
    expect(host.querySelector('.samples-card thead th:nth-child(3)')?.textContent?.trim()).toBe('播放量较前次')
    // 列头右对齐，数据单元格也必须右对齐，否则「列名和数据不对齐」
    const headerAligned = [...host.querySelectorAll('.samples-card thead th')].map(cell => cell.classList.contains('num'))
    const firstRowAligned = [...host.querySelectorAll('.samples-card tbody tr:first-child > td')].map(cell => cell.classList.contains('num'))
    expect(firstRowAligned).toEqual(headerAligned)
  })
  it('请求完成后移除加载提示，而不是把嵌套 ref 当作真值', async () => {
    let resolve!: (value: { history: Record<string, never[]> }) => void
    const pending = new Promise<{ history: Record<string, never[]> }>(done => { resolve = done })
    const loadHistorySeries = vi.fn(() => pending)
    vi.mocked(createApiClient).mockReturnValue({ loadHistorySeries } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = platformData('dy', row('dy', 'dy-id', '同名词'))
    store.data.xhs = platformData('xhs', row('xhs', 'xhs-id', '同名词'))

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/topic/:platform/:id', component: WorkbenchPage }],
    })
    await router.push('/topic/dy/dy-id')
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp({
      render: () => h(WorkbenchPage),
    })
      .use(pinia)
      .use(router)
      .component('AppIcon', defineComponent({ render: () => h('i') }))
      .component('MetricDelta', defineComponent({ render: () => h('span') }))
      .component('EmptyState', defineComponent({ render: () => h('div') }))
      .component('TrendChart', defineComponent({ render: () => h('div') }))
    mounted.mount(host)
    await nextTick()
    expect(host.querySelector('.history-status')?.textContent).toContain('正在加载')

    resolve({ history: {} })
    await pending
    await nextTick()
    await nextTick()
    expect(store.historyLoading).toBe(false)
    expect(host.querySelector('.history-status')).toBeNull()
  })
  it('小时增量图不把首个小总量写入曲线，对照曲线使用相同规则', async () => {
    const base = new Date(2026, 0, 1, 10, 1).getTime() / 1000
    const current = { ...row('dy', 'dy-id', '当前主题'), value: 190, ts: base + 7200, count: 3 }
    const compare = { ...row('dy', 'compare-id', '对照主题'), value: 70, ts: base + 7200, count: 3 }
    const currentHistory = [
      { ts: base, value: 100, secondary: 4, source: 1 },
      { ts: base + 3600, value: 160, secondary: 5, source: 1 },
      { ts: base + 7200, value: 190, secondary: 6, source: 1 },
    ]
    const compareHistory = [
      { ts: base, value: 40, secondary: 4, source: 1 },
      { ts: base + 3600, value: 55, secondary: 5, source: 1 },
      { ts: base + 7200, value: 70, secondary: 6, source: 1 },
    ]
    vi.mocked(createApiClient).mockReturnValue({
      loadHistorySeries: vi.fn(async (side: 'dy' | 'xhs', id: string) => ({
        history: { [id]: side === 'dy' && id === current.id ? currentHistory : compareHistory },
      })),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = { platform: 'dy', topics: [], rows: [current, compare], history: { [current.id]: currentHistory, [compare.id]: compareHistory }, meta: {}, loadedAt: base }
    store.data.xhs = platformData('xhs', row('xhs', 'xhs-id', '其他主题'))
    store.platform = 'dy'
    store.selectedId = current.id
    store.compareId = compare.id
    store.trendMode = 'delta'

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/topic/:platform/:id', component: WorkbenchPage }],
    })
    await router.push('/topic/dy/dy-id')
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp({ render: () => h(WorkbenchPage) })
      .use(pinia)
      .use(router)
      .component('AppIcon', defineComponent({ render: () => h('i') }))
      .component('MetricDelta', defineComponent({ render: () => h('span') }))
      .component('EmptyState', defineComponent({ render: () => h('div') }))
    mounted.mount(host)
    await nextTick()
    await nextTick()
    await nextTick()

    const series = JSON.parse(host.querySelector('.chart-probe')?.textContent || '[]') as Array<{ name: string; secondary?: boolean; points: Array<{ ts: number; value: number }> }>
    expect(series).toHaveLength(2)
    expect(series[0].points).toEqual([
      { ts: base + 3600, value: 60 },
      { ts: base + 7200, value: 30 },
    ])
    expect(series[1].points).toEqual([
      { ts: base + 3600, value: 15 },
      { ts: base + 7200, value: 15 },
    ])

    const chartProbe = host.querySelector('.chart-probe')
    expect(chartProbe?.getAttribute('data-mode')).toBe('bar')
    expect(host.querySelector('.detail-kpi.accent .kpi-foot')?.textContent).not.toContain('快照')
    const spanSelect = [...host.querySelectorAll<HTMLSelectElement>('select')].find(select =>
      [...select.options].some(option => option.textContent?.trim() === '1 小时'),
    )
    expect(spanSelect).toBeTruthy()
    expect([...spanSelect!.options].map(option => option.textContent?.trim())).toEqual(expect.arrayContaining(['1 小时', '6 小时', '12 小时', '24 小时']))
    const stepSelect = host.querySelector<HTMLSelectElement>('select[aria-label="每根柱显示的小时数"]')
    expect(stepSelect).toBeTruthy()
    expect([...stepSelect!.options].map(option => option.textContent?.trim())).toEqual(expect.arrayContaining(['1 小时', '3 小时', '6 小时', '12 小时']))
    expect(stepSelect!.value).toBe('1')
    stepSelect!.value = '3'
    stepSelect!.dispatchEvent(new Event('change'))
    await nextTick()
    expect(host.querySelector('.chart-probe')?.getAttribute('data-bar-step-hours')).toBe('3')
    expect(host.querySelector('.chart-probe')?.getAttribute('data-bar-aggregate')).toBe('sum')
    // 多线对比时线名标识「哪条线是谁」（主题名/日期），不再用「每3小时增量」这类口径词
    expect(JSON.parse(host.querySelector('.chart-probe')?.textContent || '[]')[0].name).toBe('当前主题')
    const lineButton = [...host.querySelectorAll('button')].find(button => button.textContent?.trim() === '折线')
    lineButton?.click()
    await nextTick()
    expect(host.querySelector('.chart-probe')?.getAttribute('data-mode')).toBe('line')
    expect(lineButton?.getAttribute('aria-pressed')).toBe('true')
    const barButton = [...host.querySelectorAll('button')].find(button => button.textContent?.trim() === '柱状')
    barButton?.click()
    await nextTick()
    expect(host.querySelector('.chart-probe')?.getAttribute('data-mode')).toBe('bar')
    expect(barButton?.getAttribute('aria-pressed')).toBe('true')
  })
})

describe('数据工作台平台切换', () => {
  async function settle(): Promise<void> {
    // 平台切换会 router.replace + 重新拉历史，路由落地要等几轮宏任务，纯 nextTick 不够
    for (let i = 0; i < 4; i++) await new Promise(resolve => setTimeout(resolve, 0))
    await nextTick()
  }

  function mountWorkbench(pinia: ReturnType<typeof createPinia>, path: string): Promise<{ host: HTMLElement; router: ReturnType<typeof createRouter> }> {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/workbench', name: 'workbench', component: WorkbenchPage },
        { path: '/topic/:platform/:id', name: 'topic', component: WorkbenchPage },
      ],
    })
    return router.push(path).then(async () => {
      const host = document.createElement('div')
      document.body.append(host)
      mounted = createApp({ render: () => h(WorkbenchPage) })
        .use(pinia)
        .use(router)
        .component('AppIcon', defineComponent({ render: () => h('i') }))
        .component('MetricDelta', defineComponent({ render: () => h('span') }))
        .component('EmptyState', defineComponent({ render: () => h('div') }))
      mounted.mount(host)
      await settle()
      return { host, router }
    })
  }

  it('切到小红书时优先跳到同名主题，切回抖音同理', async () => {
    const dy = row('dy', 'dy-same', '同名剧')
    const xhs = row('xhs', 'xhs-same', '同名剧')
    vi.mocked(createApiClient).mockReturnValue({
      loadPlatformData: vi.fn(async (platform: 'dy' | 'xhs') => (platform === 'dy' ? platformData('dy', dy) : platformData('xhs', xhs))),
      loadHistorySeries: vi.fn(async () => ({ history: {} })),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = platformData('dy', dy)
    store.data.xhs = platformData('xhs', xhs)
    store.platform = 'dy'
    store.selectedId = dy.id

    const { host, router } = await mountWorkbench(pinia, '/topic/dy/dy-same')
    const tabs = [...host.querySelectorAll<HTMLButtonElement>('.detail-switch .platform-tabs button')]
    expect(tabs.map(tab => tab.textContent?.trim())).toEqual(['抖音', '小红书'])
    expect(tabs[0].getAttribute('aria-selected')).toBe('true')

    tabs[1].click()
    await settle()
    expect(router.currentRoute.value.name).toBe('topic')
    expect(router.currentRoute.value.params).toMatchObject({ platform: 'xhs', id: 'xhs-same' })
    expect(store.platform).toBe('xhs')
    expect(store.selectedId).toBe('xhs-same')
    expect(host.querySelector('.detail-title .eyebrow')?.textContent).toContain('小红书')

    const back = [...host.querySelectorAll<HTMLButtonElement>('.detail-switch .platform-tabs button')][0]
    back.click()
    await settle()
    expect(router.currentRoute.value.params).toMatchObject({ platform: 'dy', id: 'dy-same' })
    expect(host.querySelector('.detail-title .eyebrow')?.textContent).toContain('抖音')
  })

  it('对方平台没有同名主题时落到该平台第一条，并可用主题下拉继续切换', async () => {
    const dy = row('dy', 'dy-only', '只有抖音')
    const xhsFirst = row('xhs', 'xhs-a', '小红书甲')
    const xhsSecond = row('xhs', 'xhs-b', '小红书乙')
    vi.mocked(createApiClient).mockReturnValue({
      loadPlatformData: vi.fn(async () => ({ ...platformData('xhs', xhsFirst), rows: [xhsFirst, xhsSecond] })),
      loadHistorySeries: vi.fn(async () => ({ history: {} })),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = platformData('dy', dy)
    store.data.xhs = { ...platformData('xhs', xhsFirst), rows: [xhsFirst, xhsSecond] }
    store.platform = 'dy'
    store.selectedId = dy.id

    const { host, router } = await mountWorkbench(pinia, '/topic/dy/dy-only')
    ;[...host.querySelectorAll<HTMLButtonElement>('.detail-switch .platform-tabs button')][1].click()
    await settle()

    // 没有同名主题：回到 /workbench，页面落在该平台第一条
    expect(router.currentRoute.value.name).toBe('workbench')
    expect(store.platform).toBe('xhs')
    expect(host.querySelector('.detail-title h2')?.textContent).toBe('小红书甲')
    expect([...host.querySelectorAll('.detail-title .eyebrow')].map(node => node.textContent?.trim())).toEqual(['小红书 · 主题详情'])

    const jump = host.querySelector<HTMLSelectElement>('select[aria-label="切换当前平台的主题"]')
    expect(jump).toBeTruthy()
    expect([...jump!.options].map(option => option.textContent?.trim())).toEqual(['小红书甲', '小红书乙'])
    jump!.value = 'xhs-b'
    jump!.dispatchEvent(new Event('change'))
    await settle()
    expect(router.currentRoute.value.params).toMatchObject({ platform: 'xhs', id: 'xhs-b' })
    expect(host.querySelector('.detail-title h2')?.textContent).toBe('小红书乙')
  })
})

describe('每柱默认档位', () => {
  it('时间跨度 7 天及以上默认每柱 1 个自然日，改回小跨度默认 1 小时', async () => {
    const latest = new Date(2026, 0, 2, 12, 1).getTime() / 1000
    const current = { ...row('dy', 'dy-id', '自然日默认'), ts: latest, value: 145 }
    vi.mocked(createApiClient).mockReturnValue({
      loadHistorySeries: vi.fn(async () => ({ history: {} })),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = platformData('dy', current)
    store.platform = 'dy'
    store.selectedId = current.id
    store.trendMode = 'total'
    store.rangeDays = 1

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/topic/:platform/:id', component: WorkbenchPage }],
    })
    await router.push('/topic/dy/dy-id')
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp({ render: () => h(WorkbenchPage) })
      .use(pinia)
      .use(router)
      .component('AppIcon', defineComponent({ render: () => h('i') }))
      .component('MetricDelta', defineComponent({ render: () => h('span') }))
      .component('EmptyState', defineComponent({ render: () => h('div') }))
    mounted.mount(host)
    await nextTick()
    const probe = () => host.querySelector('.chart-probe')?.getAttribute('data-bar-step-hours')
    expect(probe()).toBe('1')
    store.rangeDays = 7
    await nextTick()
    expect(probe()).toBe('24')
    store.rangeDays = 3
    await nextTick()
    expect(probe()).toBe('1')
  })
})

