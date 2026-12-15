import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick, type App } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createPinia, setActivePinia } from 'pinia'
import type { ApiClient } from '@/api'
import { createApiClient } from '@/api'
import type { PlatformData, TopicRow } from '@/types'
import { useAppStore } from '@/stores/app'
import OverviewPage from '@/pages/OverviewPage.vue'

vi.mock('@/api', () => ({ createApiClient: vi.fn() }))

let mounted: App | null = null

function row(index: number, platform: 'dy' | 'xhs' = 'dy'): TopicRow {
  return {
    platform, id: `${platform}-id-${index}`, name: `主题 ${index}`, category: '测试', categories: ['测试'],
    value: 1000 + index, secondary: 14_000_000 + index, ts: 200, count: 3,
    d1: 100 - index, d12: 120 - index, d7: 140 - index, h1: 5, h1qoq: 12.5, qoq: -8.4 + index * 5,
    d7qoq: 10 + index, d7qoqDelta: 2,
    usersMetrics: { h1: 1_000_000 + index * 1000, h1qoq: 20 + index, d1: 10_000_000, qoq: 5 + index, d7: 30_000_000, d7qoq: 8 + index },
    discussAppMetrics: { h1: 10_000_000 + index * 1000000, h1qoq: 50 + index, d1: 20_000_000, qoq: 15 + index, d7: 30_000_000, d7qoq: 25 + index },
    discussApp: 500 - index, discussAppText: `${500 - index}万`, discussAppCapped: false, discussAppPrecision: 1,
  }
}

function platformData(count = 35, platform: 'dy' | 'xhs' = 'dy'): PlatformData {
  const rows = Array.from({ length: count }, (_, index) => row(index, platform))
  return {
    platform, topics: [], rows, meta: {}, loadedAt: 200,
    history: Object.fromEntries(rows.map(item => [item.id, [
      { ts: 100, value: item.value! - item.d1! },
      { ts: 200, value: item.value! },
    ]])),
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
})

afterEach(() => {
  mounted?.unmount()
  mounted = null
  document.body.innerHTML = ''
})

describe('总览数据密度', () => {
  it('首屏只保留主题表，汇总数字条整块删除，不再渲染焦点曲线、迷你曲线和洞察卡片', async () => {
    const data = platformData()
    vi.mocked(createApiClient).mockReturnValue({
      loadPlatformData: vi.fn().mockResolvedValue(data),
      loadAnomaly: vi.fn().mockResolvedValue({ ok: true, unavailable: true, items: [], shorts: [], drops: [] }),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = data
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/overview', component: OverviewPage }] })
    await router.push('/overview')
    const host = document.createElement('div')
    document.body.append(host)
    const app = createApp({ render: () => h(OverviewPage) }).use(pinia).use(router)
    mounted = app
    app.mount(host)
    await nextTick()
    await nextTick()

    // 汇总数字条整块删除（当前总量/净增/涨跌家数等摆设都没用），首屏只剩主题表
    expect(host.querySelector('.overview-stats')).toBeNull()
    expect(host.querySelector('.overview-card-title .tag')?.textContent).toContain('35 条')
    expect(host.querySelector('.hero-copy')).toBeNull()
    expect(host.querySelector('.signal-card')).toBeNull()
    expect(host.querySelector('.spotlight-card')).toBeNull()
    expect(host.querySelector('.sparkline')).toBeNull()
    expect(host.querySelector('.topic-avatar')).toBeNull()
    const headers = [...host.querySelectorAll('.overview-table thead th')].map(item => item.textContent?.trim())
    expect(headers).toEqual(expect.arrayContaining(['1h 增量', '1h 环比', '24h 增量', '24h 环比']))
    expect(host.querySelectorAll('.overview-table tbody tr')).toHaveLength(35)
    const firstTopicMeta = host.querySelector('.overview-table .topic-name small')
    expect(firstTopicMeta?.textContent?.trim()).toBe('测试')
    expect(firstTopicMeta?.textContent).not.toContain('点')
  })

  it('点击列名可以切换该列升降序', async () => {
    const data = platformData(5)
    vi.mocked(createApiClient).mockReturnValue({
      loadPlatformData: vi.fn().mockResolvedValue(data),
      loadAnomaly: vi.fn().mockResolvedValue({ ok: true, unavailable: true, items: [], shorts: [], drops: [] }),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = data
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/overview', component: OverviewPage }] })
    await router.push('/overview')
    const host = document.createElement('div')
    document.body.append(host)
    const app = createApp({ render: () => h(OverviewPage) }).use(pinia).use(router)
    mounted = app
    app.mount(host)
    await nextTick()
    await nextTick()

    const deltaHeader = [...host.querySelectorAll<HTMLTableCellElement>('.overview-table th')]
      .find(header => header.textContent?.includes('24h 增量'))!
    expect(deltaHeader.getAttribute('aria-sort')).toBe('descending')
    expect(host.querySelector('.overview-table tbody tr')?.textContent).toContain('主题 0')
    deltaHeader.click()
    await nextTick()
    expect(deltaHeader.getAttribute('aria-sort')).toBe('ascending')
    expect(host.querySelector('.overview-table tbody tr')?.textContent).toContain('主题 4')
    deltaHeader.click()
    await nextTick()
    expect(deltaHeader.getAttribute('aria-sort')).toBe('descending')
    expect(host.querySelector('.overview-table tbody tr')?.textContent).toContain('主题 0')

    const totalHeader = [...host.querySelectorAll<HTMLTableCellElement>('.overview-table th')]
      .find(header => header.textContent?.includes('播放量'))!
    totalHeader.click()
    await nextTick()
    expect(totalHeader.getAttribute('aria-sort')).toBe('descending')
    expect(host.querySelector('.overview-table tbody tr')?.textContent).toContain('主题 4')

    totalHeader.click()
    await nextTick()
    expect(totalHeader.getAttribute('aria-sort')).toBe('ascending')
    expect(host.querySelector('.overview-table tbody tr')?.textContent).toContain('主题 0')

    const nameHeader = [...host.querySelectorAll<HTMLTableCellElement>('.overview-table th')]
      .find(header => header.textContent?.includes('主题 / 分类'))!
    nameHeader.click()
    await nextTick()
    expect(nameHeader.getAttribute('aria-sort')).toBe('ascending')
    expect(host.querySelector('.overview-table tbody tr')?.textContent).toContain('主题 0')
    nameHeader.click()
    await nextTick()
    expect(nameHeader.getAttribute('aria-sort')).toBe('descending')
    expect(host.querySelector('.overview-table tbody tr')?.textContent).toContain('主题 4')
  })

  it('1h、24h、7d 的增量和环比始终一起显示', async () => {
    const data = platformData(5)
    vi.mocked(createApiClient).mockReturnValue({
      loadPlatformData: vi.fn().mockResolvedValue(data),
      loadAnomaly: vi.fn().mockResolvedValue({ ok: true, unavailable: true, items: [], shorts: [], drops: [] }),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = data
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/overview', component: OverviewPage }] })
    await router.push('/overview')
    const host = document.createElement('div')
    document.body.append(host)
    const app = createApp({ render: () => h(OverviewPage) }).use(pinia).use(router)
    mounted = app
    app.mount(host)
    await nextTick()
    await nextTick()

    const labels = ['1h 增量', '1h 环比', '24h 增量', '24h 环比', '7d 增量', '7d 环比']
    const headers = [...host.querySelectorAll('.overview-table thead th')].map(item => item.textContent?.trim())
    for (const label of labels) expect(headers).toEqual(expect.arrayContaining([label]))
    const firstRowCells = [...host.querySelectorAll<HTMLTableCellElement>('.overview-table tbody tr:first-child td')]
    expect(firstRowCells[7]?.textContent).toContain('140')
    expect(firstRowCells[8]?.textContent).toContain('10')
    const mobilePeriod = host.querySelector('.mobile-topic-period')
    expect(mobilePeriod?.querySelectorAll('.delta')).toHaveLength(2)
    expect(mobilePeriod?.textContent).toContain('24h 增量')
    expect(mobilePeriod?.textContent).toContain('24h 环比')
    const periodButtons = [...host.querySelectorAll<HTMLButtonElement>('.mobile-period-bar .segmented button')]
    expect(periodButtons.map(button => button.textContent?.trim())).toEqual(['1h', '24h', '7d'])
    expect(periodButtons[1]?.getAttribute('aria-selected')).toBe('true')
    periodButtons[2]?.click()
    await nextTick()
    expect(mobilePeriod?.textContent).toContain('7d 增量')
    expect(mobilePeriod?.textContent).toContain('7d 环比')

    const sortSelect = host.querySelector<HTMLSelectElement>('.mobile-sort-field select')!
    expect([...sortSelect.options].map(option => option.textContent?.trim())).toEqual(['播放量', '增量', '环比'])
    expect(sortSelect.value).toBe('delta')
    expect(host.querySelector('.mobile-topic')?.textContent).toContain('主题 0')
    sortSelect.value = 'total'
    sortSelect.dispatchEvent(new Event('change', { bubbles: true }))
    await nextTick()
    expect(host.querySelector('.mobile-topic')?.textContent).toContain('主题 4')
    sortSelect.value = 'qoq'
    sortSelect.dispatchEvent(new Event('change', { bubbles: true }))
    await nextTick()
    expect(host.querySelector('.mobile-topic')?.textContent).toContain('主题 4')

    const sevenDayHeader = [...host.querySelectorAll<HTMLTableCellElement>('.overview-table thead th')]
      .find(header => header.textContent?.includes('7d 增量'))!
    sevenDayHeader.click()
    await nextTick()
    expect(sevenDayHeader.getAttribute('aria-sort')).toBe('descending')
  })

  it('排序指标只保留总量指标，抖音可切换播放量和参与人数', async () => {
    const data = platformData(5)
    vi.mocked(createApiClient).mockReturnValue({
      loadPlatformData: vi.fn().mockResolvedValue(data),
      loadAnomaly: vi.fn().mockResolvedValue({ ok: true, unavailable: true, items: [], shorts: [], drops: [] }),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = data
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/overview', component: OverviewPage }] })
    await router.push('/overview')
    const host = document.createElement('div')
    document.body.append(host)
    const app = createApp({ render: () => h(OverviewPage) }).use(pinia).use(router)
    mounted = app
    app.mount(host)
    await nextTick()
    await nextTick()

    const metricSelect = [...host.querySelectorAll<HTMLSelectElement>('select')].find(select =>
      [...select.options].some(option => option.textContent?.trim() === '播放量'),
    )!
    expect([...metricSelect.options].map(option => option.textContent?.trim())).toEqual(['播放量', '参与人数'])
    expect(metricSelect.value).toBe('value')

    metricSelect.value = 'users'
    metricSelect.dispatchEvent(new Event('change'))
    await nextTick()
    expect([...host.querySelectorAll('.overview-table thead th')].map(item => item.textContent?.trim()))
      .toEqual(expect.arrayContaining(['参与人数']))
    const firstRowCells = [...host.querySelectorAll<HTMLTableCellElement>('.overview-table tbody tr:first-child td')]
    expect(firstRowCells[2]?.textContent).toContain('1,400')
    expect(firstRowCells[3]?.textContent).toContain('100')
    expect(host.querySelector('.overview-table tbody tr')?.textContent).toContain('主题 4')
  })

  it('切换到小红书会加载对应平台数据，不落到空状态', async () => {
    const dy = platformData(5, 'dy')
    const xhs = platformData(5, 'xhs')
    const loadPlatformData = vi.fn(async (platform: 'dy' | 'xhs') => platform === 'xhs' ? xhs : dy)
    vi.mocked(createApiClient).mockReturnValue({
      loadPlatformData,
      loadAnomaly: vi.fn().mockResolvedValue({ ok: true, unavailable: true, items: [], shorts: [], drops: [] }),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = dy
    store.platform = 'dy'
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/overview', component: OverviewPage }] })
    await router.push('/overview')
    const host = document.createElement('div')
    document.body.append(host)
    const app = createApp({ render: () => h(OverviewPage) }).use(pinia).use(router)
    mounted = app
    app.mount(host)
    await nextTick()
    await nextTick()

    const tabs = [...host.querySelectorAll<HTMLButtonElement>('.platform-tabs button')]
    tabs[1]!.click()
    await vi.waitFor(() => expect(store.data.xhs?.rows).toHaveLength(5))
    await nextTick()

    expect(loadPlatformData).toHaveBeenCalledWith('xhs', { force: true, bulk: true })
    expect(host.querySelector('.tag')?.textContent).toContain('5 条')
    expect(host.querySelectorAll('.overview-table tbody tr')).toHaveLength(5)
    expect(host.textContent).not.toContain('没有匹配的主题')
    const xhsMetricSelect = [...host.querySelectorAll<HTMLSelectElement>('select')].find(select =>
      [...select.options].some(option => option.textContent?.trim() === '浏览量'),
    )!
    expect([...xhsMetricSelect.options].map(option => option.textContent?.trim())).toEqual(['浏览量', '笔记数', '讨论量'])
    expect(xhsMetricSelect.value).toBe('value')
  })

  it('小红书排序选项包含 讨论量，选中后显示对应列和数据', async () => {
    const data = platformData(5, 'xhs')
    vi.mocked(createApiClient).mockReturnValue({
      loadPlatformData: vi.fn().mockResolvedValue(data),
      loadAnomaly: vi.fn().mockResolvedValue({ ok: true, unavailable: true, items: [], shorts: [], drops: [] }),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.xhs = data
    store.platform = 'xhs'
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/overview', component: OverviewPage }] })
    await router.push('/overview')
    const host = document.createElement('div')
    document.body.append(host)
    const app = createApp({ render: () => h(OverviewPage) }).use(pinia).use(router)
    mounted = app
    app.mount(host)
    await nextTick()
    await nextTick()

    const metricSelect = [...host.querySelectorAll<HTMLSelectElement>('select')].find(select =>
      [...select.options].some(option => option.textContent?.trim() === '讨论量'),
    )
    expect(metricSelect).toBeTruthy()
    metricSelect!.value = 'discussApp'
    metricSelect!.dispatchEvent(new Event('change'))
    await nextTick()

    const deltaHeader = [...host.querySelectorAll<HTMLTableCellElement>('.overview-table thead th')]
      .find(header => header.textContent?.includes('24h 增量'))
    expect(deltaHeader?.getAttribute('aria-sort')).toBe('descending')
    const appHeader = [...host.querySelectorAll<HTMLTableCellElement>('.overview-table thead th')]
      .find(header => header.textContent?.includes('讨论量'))
    expect(appHeader).toBeTruthy()
    appHeader!.click()
    await nextTick()
    expect(appHeader!.getAttribute('aria-sort')).toBe('descending')
    const firstRowCells = [...host.querySelectorAll<HTMLTableCellElement>('.overview-table tbody tr:first-child td')]
    expect(firstRowCells[2]?.textContent).toContain('500万')
    expect(firstRowCells[3]?.textContent).toContain('1,000')
    const mobileSort = host.querySelector<HTMLSelectElement>('.mobile-sort-field select')!
    expect(mobileSort.value).toBe('delta')
    mobileSort.value = 'total'
    mobileSort.dispatchEvent(new Event('change', { bubbles: true }))
    await nextTick()
    expect(host.querySelector('.mobile-topic')?.textContent).toContain('讨论量')
    expect(host.querySelector('.mobile-topic')?.textContent).toContain('500万')
  })

  it('长榜单默认显示前 50 条，展开后显示全部结果', async () => {
    const data = platformData(60)
    vi.mocked(createApiClient).mockReturnValue({
      loadPlatformData: vi.fn().mockResolvedValue(data),
      loadAnomaly: vi.fn().mockResolvedValue({ ok: true, unavailable: true, items: [], shorts: [], drops: [] }),
    } as unknown as ApiClient)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAppStore()
    store.data.dy = data
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/overview', component: OverviewPage }] })
    await router.push('/overview')
    const host = document.createElement('div')
    document.body.append(host)
    const app = createApp({ render: () => h(OverviewPage) }).use(pinia).use(router)
    mounted = app
    app.mount(host)
    await nextTick()
    await nextTick()

    expect(host.querySelectorAll('.overview-table tbody tr')).toHaveLength(50)
    const expand = [...host.querySelectorAll('button')].find(button => button.textContent?.includes('展开全部 60')) as HTMLButtonElement
    expand.click()
    await nextTick()
    expect(host.querySelectorAll('.overview-table tbody tr')).toHaveLength(60)
  })
})
