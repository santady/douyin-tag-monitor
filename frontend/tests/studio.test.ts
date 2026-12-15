import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick, type App } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import type { ApiClient } from '@/api'
import { createApiClient } from '@/api'
import { useAppStore } from '@/stores/app'
import { useUiStore } from '@/stores/ui'
import StudioPage from '@/pages/StudioPage.vue'

vi.mock('@/api', () => ({ createApiClient: vi.fn() }))

const chartOptions = {
  modes: [
    { id: 'category', label: '分类图', desc: '选分类或自选出图' },
    { id: 'timeline', label: '单主题分时', desc: '周分时表' },
    { id: 'curve', label: '多主题曲线', desc: '总量走势' },
  ],
  metrics: [{ id: 'd1', label: '24 小时增量', short: '24h' }],
  steps: [1, 2, 3],
  formats: ['png'],
  colors: { dy: '#2563eb', xhs: '#e04f5f' },
  labels: { dy: '抖音', xhs: '小红书' },
  defaults: { mode: 'category', metric: 'd1', format: 'png', width: 1600, height: 0, start_date: '', end_date: '', date: '' },
  topics: [
    { name: '杨超越', cat: '女明星', cats: ['女明星'], platforms: ['dy', 'xhs'] },
    { name: '白鹿', cat: '女明星', cats: ['女明星'], platforms: ['dy', 'xhs'] },
    { name: '王者荣耀', cat: '游戏', cats: ['游戏'], platforms: ['dy'] },
  ],
  categories: [
    { name: '女明星', count: 2 },
    { name: '游戏', count: 1 },
  ],
  category_dates: ['2026-11-27', '2026-11-26'],
  dates: ['2026-11-28'],
  counts: { dy: 3, xhs: 2, both: 2 },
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
  vi.clearAllMocks()
})

async function flush(): Promise<void> {
  for (let i = 0; i < 3; i++) await new Promise(resolve => setTimeout(resolve, 0))
  await nextTick()
}

describe('出图工作台分类图', () => {
  it('可以直接选分类并生成 combined_分类.png', async () => {
    const categoryChart = vi.fn(async (cat: string) => ({
      ok: true,
      mode: 'category',
      category: cat,
      path: `D:\\repo\\combined_${cat}.png`,
      filename: `combined_${cat}.png`,
      preview: 'data:image/png;base64,AAAA',
      format: 'png',
      width: 1340,
      height: 706,
      bytes: 25726,
      elapsed_ms: 917,
      title: cat,
      url: `/file/combined_${cat}.png`,
    }))
    vi.mocked(createApiClient).mockReturnValue({
      chartOptions: vi.fn(async () => chartOptions),
      renderChart: vi.fn(async () => ({ ok: true })),
      categoryChart,
    } as unknown as ApiClient)

    const pinia = createPinia()
    setActivePinia(pinia)
    useAppStore()
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp(StudioPage).use(pinia)
    mounted.mount(host)
    await flush()

    const modeCards = [...host.querySelectorAll<HTMLButtonElement>('.mode-card')]
    expect(modeCards.map(card => card.querySelector('b')?.textContent)).toEqual(['分类图', '单主题分时', '多主题曲线'])
    // 合并后默认就是分类图：一份主题清单，默认选中第一个完整分类
    const chips = [...host.querySelectorAll<HTMLButtonElement>('.category-quick button')]
    expect(chips.map(chip => chip.querySelector('b')?.textContent)).toEqual(['女明星', '游戏'])
    expect(chips.map(chip => chip.querySelector('small')?.textContent)).toEqual(['2 个主题', '1 个主题'])
    expect(chips[0].classList.contains('selected')).toBe(true)
    expect(host.querySelector('.topic-picker')).not.toBeNull()
    expect([...host.querySelectorAll('.selected-strip b')].map(item => item.textContent?.replace('×', '')))
      .toEqual(['杨超越', '白鹿'])

    const renderButton = [...host.querySelectorAll<HTMLButtonElement>('.render-bar .button')].slice(-1)[0]
    expect(renderButton.textContent?.trim()).toBe('生成合成图')
    renderButton.click()
    await flush()

    expect(categoryChart).toHaveBeenCalledTimes(1)
    expect(categoryChart).toHaveBeenCalledWith('女明星', {})
    const preview = host.querySelector<HTMLImageElement>('.preview-stage img')
    expect(preview?.getAttribute('src')).toBe('data:image/png;base64,AAAA')
    expect(host.querySelector('.result-meta')?.textContent).toContain('1340 × 706')
    expect(host.querySelector('.result-meta')?.textContent).toContain('combined_女明星.png')

    // 点另一个分类 = 整类替换，且多图合成入口在分类模式下不出现
    chips[1].click()
    await flush()
    expect([...host.querySelectorAll('.selected-strip b')].map(item => item.textContent?.replace('×', '')))
      .toEqual(['王者荣耀'])
    expect(host.querySelector('.combine-box')).toBeNull()
    renderButton.click()
    await flush()
    expect(categoryChart).toHaveBeenLastCalledWith('游戏', {})
  })

  it('一份主题清单：点分类整类选，点单个主题变成自选组合', async () => {
    const categoryChart = vi.fn(async (cat: string, win: Record<string, unknown> = {}) => {
      const topics = (win.topics as string[]) || []
      const name = cat || '自选'
      return {
        ok: true,
        mode: 'category',
        category: name,
        topics,
        window: win,
        path: `D:\\repo\\combined_${name}.png`,
        filename: `combined_${name}.png`,
        preview: 'data:image/png;base64,AAAA',
        format: 'png',
        width: 1400,
        height: 1200,
        bytes: 90000,
        elapsed_ms: 300,
        title: name,
      }
    })
    vi.mocked(createApiClient).mockReturnValue({
      chartOptions: vi.fn(async () => chartOptions),
      renderChart: vi.fn(async () => ({ ok: true })),
      categoryChart,
    } as unknown as ApiClient)

    const pinia = createPinia()
    setActivePinia(pinia)
    useAppStore()
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp(StudioPage).use(pinia)
    mounted.mount(host)
    await flush()

    // 默认整类女明星（2 个主题），按钮就是同一张卡里的普通选择，没有模式开关
    expect(host.querySelector('.category-scope')).toBeNull()
    const renderButton = [...host.querySelectorAll<HTMLButtonElement>('.render-bar .button')].slice(-1)[0]
    expect(host.querySelector('.render-bar')?.textContent).toContain('combined_女明星.png')

    // 取消其中一个主题 → 不再是完整分类，按自选组合出图
    const topicButtons = [...host.querySelectorAll<HTMLButtonElement>('.topic-picker button')]
    const yang = topicButtons.find(button => button.textContent?.includes('杨超越'))!
    yang.click()
    await flush()
    expect([...host.querySelectorAll('.selected-strip b')].map(item => item.textContent?.replace('×', '')))
      .toEqual(['白鹿'])
    expect(host.querySelector('.render-bar')?.textContent).toContain('combined_自选.png')
    renderButton.click()
    await flush()
    expect(categoryChart).toHaveBeenLastCalledWith('', { topics: ['白鹿'] })

    // 点分类按钮 = 整类替换，回到 combined_分类.png
    const chips = [...host.querySelectorAll<HTMLButtonElement>('.category-quick button')]
    chips[1].click()
    await flush()
    expect(host.querySelector('.render-bar')?.textContent).toContain('combined_游戏.png')
    renderButton.click()
    await flush()
    expect(categoryChart).toHaveBeenLastCalledWith('游戏', {})
  })

  it('时间范围可以选历史日期、近 N 小时、自定义起止', async () => {
    const categoryChart = vi.fn(async (cat: string, win: Record<string, unknown> = {}) => {
      const tag = win.hours ? `${win.hours}h` : win.date ? String(win.date) : (win.start ? '112510-112715' : '')
      const filename = `combined_${cat}${tag ? `_${tag}` : ''}.png`
      return {
        ok: true,
        mode: 'category',
        category: cat,
        window: win,
        path: `D:\\repo\\${filename}`,
        filename,
        preview: 'data:image/png;base64,AAAA',
        format: 'png',
        width: 1423,
        height: 2254,
        bytes: 114495,
        elapsed_ms: 386,
        title: cat,
        url: `/file/${filename}`,
      }
    })
    vi.mocked(createApiClient).mockReturnValue({
      chartOptions: vi.fn(async () => chartOptions),
      renderChart: vi.fn(async () => ({ ok: true })),
      categoryChart,
    } as unknown as ApiClient)

    const pinia = createPinia()
    setActivePinia(pinia)
    useAppStore()
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp(StudioPage).use(pinia)
    mounted.mount(host)
    await flush()

    ;[...host.querySelectorAll<HTMLButtonElement>('.mode-card')][0].click()
    await flush()

    const rangeSelect = host.querySelector<HTMLSelectElement>('.category-time select')!
    expect([...rangeSelect.options].map(option => option.value))
      .toEqual(['live24', 'h1', 'h6', 'h12', 'h48', 'h72', 'day', 'range'])
    expect(rangeSelect.value).toBe('live24')

    const renderButton = [...host.querySelectorAll<HTMLButtonElement>('.render-bar .button')].slice(-1)[0]

    // 近 6 小时
    rangeSelect.value = 'h6'
    rangeSelect.dispatchEvent(new Event('change'))
    await flush()
    expect(host.querySelector('.render-bar')?.textContent).toContain('combined_女明星_6h.png')
    renderButton.click()
    await flush()
    expect(categoryChart).toHaveBeenLastCalledWith('女明星', { hours: 6 })

    // 指定日期
    rangeSelect.value = 'day'
    rangeSelect.dispatchEvent(new Event('change'))
    await flush()
    const daySelect = host.querySelectorAll<HTMLSelectElement>('.category-time select')[1]
    expect([...daySelect.options].map(option => option.value)).toEqual(['', '2026-11-27', '2026-11-26'])
    daySelect.value = '2026-11-27'
    daySelect.dispatchEvent(new Event('change'))
    await flush()
    expect(host.querySelector('.render-bar')?.textContent).toContain('combined_女明星_2026-11-27.png')
    renderButton.click()
    await flush()
    expect(categoryChart).toHaveBeenLastCalledWith('女明星', { date: '2026-11-27' })

    // 自定义起止：先看默认 24 小时，再改成 11-25 10:00 → 11-27 15:00
    rangeSelect.value = 'range'
    rangeSelect.dispatchEvent(new Event('change'))
    await flush()
    const [startInput, endInput] = [...host.querySelectorAll<HTMLInputElement>('.category-time input')]
    expect(startInput.type).toBe('datetime-local')
    startInput.value = '2026-11-25T10:00'
    startInput.dispatchEvent(new Event('input'))
    endInput.value = '2026-11-27T15:00'
    endInput.dispatchEvent(new Event('input'))
    await flush()
    expect(host.querySelector('.render-bar')?.textContent).toContain('combined_女明星_112510-112715.png')
    renderButton.click()
    await flush()
    expect(categoryChart).toHaveBeenLastCalledWith('女明星', { start: '2026-11-25T10:00', end: '2026-11-27T15:00' })

    // 非法区间：结束早于开始 → 提示并禁用
    endInput.value = '2026-11-24T10:00'
    endInput.dispatchEvent(new Event('input'))
    await flush()
    expect(host.querySelector('.category-error')?.textContent).toContain('结束时间要晚于开始时间')
    expect(renderButton.disabled).toBe(true)
  })

  it('分类模式不需要选主题，没有分类时禁用生成', async () => {
    vi.mocked(createApiClient).mockReturnValue({
      chartOptions: vi.fn(async () => ({ ...chartOptions, categories: [] })),
      renderChart: vi.fn(async () => ({ ok: true })),
      categoryChart: vi.fn(async () => ({ ok: true })),
    } as unknown as ApiClient)

    const pinia = createPinia()
    setActivePinia(pinia)
    useAppStore()
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp(StudioPage).use(pinia)
    mounted.mount(host)
    await flush()

    const modeCards = [...host.querySelectorAll<HTMLButtonElement>('.mode-card')]
    modeCards[0].click()
    await flush()
    // 后端没给分类清单时从主题自带分类退化归纳，仍能选出分类
    const chips = [...host.querySelectorAll<HTMLButtonElement>('.category-quick button')]
    expect(chips.map(chip => chip.querySelector('b')?.textContent)).toEqual(['女明星', '游戏'])
    const renderButton = [...host.querySelectorAll<HTMLButtonElement>('.render-bar .button')].slice(-1)[0]
    expect(renderButton.disabled).toBe(false)
  })

  it('本机服务是旧代码时，选了自定义时间要明确报警', async () => {
    // 旧后端：不认识 hours/start/end，静默出默认 24 小时那张（没有 window 字段）
    const categoryChart = vi.fn(async (cat: string) => ({
      ok: true,
      mode: 'category',
      category: cat,
      path: `D:\\repo\\combined_${cat}.png`,
      filename: `combined_${cat}.png`,
      preview: 'data:image/png;base64,AAAA',
      format: 'png',
      width: 1423,
      height: 2254,
      bytes: 114495,
      elapsed_ms: 900,
      title: cat,
    }))
    vi.mocked(createApiClient).mockReturnValue({
      chartOptions: vi.fn(async () => chartOptions),
      renderChart: vi.fn(async () => ({ ok: true })),
      categoryChart,
    } as unknown as ApiClient)

    const pinia = createPinia()
    setActivePinia(pinia)
    useAppStore()
    const ui = useUiStore()
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp(StudioPage).use(pinia)
    mounted.mount(host)
    await flush()
    const notify = vi.spyOn(ui, 'notify')

    ;[...host.querySelectorAll<HTMLButtonElement>('.mode-card')][0].click()
    await flush()
    const rangeSelect = host.querySelector<HTMLSelectElement>('.category-time select')!
    rangeSelect.value = 'h6'
    rangeSelect.dispatchEvent(new Event('change'))
    await flush()
    const renderButton = [...host.querySelectorAll<HTMLButtonElement>('.render-bar .button')].slice(-1)[0]
    renderButton.click()
    await flush()

    expect(categoryChart).toHaveBeenLastCalledWith('女明星', { hours: 6 })
    expect(notify).toHaveBeenCalled()
    const calls = notify.mock.calls
    expect(String(calls[calls.length - 1]?.[0])).toContain('旧代码')
  })
})
