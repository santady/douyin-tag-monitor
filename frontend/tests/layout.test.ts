import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, type App } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createPinia, setActivePinia } from 'pinia'
import type { ApiClient } from '@/api'
import type { PlatformData } from '@/types'
import { createApiClient } from '@/api'
import AppLayout from '@/layouts/AppLayout.vue'

vi.mock('@/api', () => ({ createApiClient: vi.fn() }))

let mounted: App | null = null

afterEach(() => {
  mounted?.unmount()
  mounted = null
  vi.useRealTimers()
  document.body.innerHTML = ''
  localStorage.clear()
})

describe('数据自动刷新', () => {
  it('页面持续打开或系统挂起后恢复交互都能强制刷新', async () => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
    setActivePinia(createPinia())
    const loadPlatformData = vi.fn().mockResolvedValue({
      platform: 'dy', topics: [], rows: [], history: {}, meta: {}, loadedAt: Date.now() / 1000,
    })
    vi.mocked(createApiClient).mockReturnValue({ loadPlatformData } as unknown as ApiClient)

    const router = createRouter({
      history: createMemoryHistory(),
      routes: ['/overview', '/cross', '/workbench', '/assets', '/studio', '/operations', '/settings']
        .map(path => ({ path, component: defineComponent({ render: () => h('div', '测试页面') }) })),
    })
    await router.push('/overview')
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp(AppLayout).use(createPinia()).use(router)
    mounted.mount(host)
    await nextTick()
    expect(loadPlatformData).toHaveBeenNthCalledWith(1, 'dy', { force: true, bulk: true })

    await vi.advanceTimersByTimeAsync(5 * 60 * 1000)
    await nextTick()
    expect(loadPlatformData).toHaveBeenNthCalledWith(2, 'dy', { force: true, bulk: true })

    vi.setSystemTime(Date.now() + 10 * 60 * 1000)
    window.dispatchEvent(new Event('pointerdown'))
    await vi.advanceTimersByTimeAsync(0)
    expect(loadPlatformData).toHaveBeenNthCalledWith(3, 'dy', { force: true, bulk: true })

    vi.setSystemTime(Date.now() + 10 * 60 * 1000)
    window.dispatchEvent(new Event('pageshow'))
    await vi.advanceTimersByTimeAsync(0)
    expect(loadPlatformData).toHaveBeenNthCalledWith(4, 'dy', { force: true, bulk: true })
  })
  it('刷新回退到缓存时明确提示离线数据，不误报更新成功', async () => {
    setActivePinia(createPinia())
    const fresh = { platform: 'dy', topics: [], rows: [], history: {}, meta: {}, loadedAt: Date.now() / 1000 }
    const loadPlatformData = vi.fn()
      .mockResolvedValueOnce(fresh)
      .mockResolvedValueOnce({ ...fresh, cached: true })
    vi.mocked(createApiClient).mockReturnValue({ loadPlatformData } as unknown as ApiClient)

    const router = createRouter({
      history: createMemoryHistory(),
      routes: ['/overview', '/cross', '/workbench', '/assets', '/studio', '/operations', '/settings']
        .map(path => ({ path, component: defineComponent({ render: () => h('div', '测试页面') }) })),
    })
    await router.push('/overview')
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp(AppLayout).use(createPinia()).use(router)
    mounted.mount(host)
    await vi.waitFor(() => expect(loadPlatformData).toHaveBeenCalledTimes(1))
    await vi.waitFor(() => expect(host.querySelector<HTMLButtonElement>('[aria-label="刷新数据"]')?.disabled).toBe(false))

    host.querySelector<HTMLButtonElement>('[aria-label="刷新数据"]')!.click()
    await vi.waitFor(() => expect(document.querySelector('.toast-stack')?.textContent).toContain('离线缓存'))
    expect(document.querySelector('.toast-stack')?.textContent).not.toContain('数据已更新')
  })
  it('同一小时内刷新没有新快照时说明已是最新而不是报错', async () => {
    setActivePinia(createPinia())
    const ts = Math.floor(Date.now() / 1000) - 60
    const fresh = {
      platform: 'dy', topics: [], rows: [{ ts }], history: {}, meta: {}, loadedAt: Date.now() / 1000,
    } as unknown as PlatformData
    const loadPlatformData = vi.fn().mockResolvedValue(fresh)
    vi.mocked(createApiClient).mockReturnValue({ loadPlatformData } as unknown as ApiClient)

    const router = createRouter({
      history: createMemoryHistory(),
      routes: ['/overview', '/cross', '/workbench', '/assets', '/studio', '/operations', '/settings']
        .map(path => ({ path, component: defineComponent({ render: () => h('div', '测试页面') }) })),
    })
    await router.push('/overview')
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp(AppLayout).use(createPinia()).use(router)
    mounted.mount(host)
    await vi.waitFor(() => expect(host.querySelector<HTMLButtonElement>('[aria-label="刷新数据"]')?.disabled).toBe(false))

    host.querySelector<HTMLButtonElement>('[aria-label="刷新数据"]')!.click()
    await vi.waitFor(() => expect(document.querySelector('.toast-stack')?.textContent).toContain('已是最新'))
    const toast = document.querySelector('.toast-stack')?.textContent || ''
    expect(toast).toContain('下一批约')
    expect(toast).not.toContain('刷新失败')
    expect(document.querySelector('.toast-stack')?.textContent).not.toContain('数据已更新')
  })
})

describe('移动端导航', () => {
  it('底部保留五个观测与交付入口，管理与设置从顶部进入', async () => {
    setActivePinia(createPinia())
    vi.mocked(createApiClient).mockReturnValue({
      loadPlatformData: vi.fn().mockRejectedValue(new Error('测试环境不读取数据')),
    } as unknown as ApiClient)

    const router = createRouter({
      history: createMemoryHistory(),
      routes: ['/overview', '/cross', '/workbench', '/assets', '/studio', '/operations', '/settings']
        .map(path => ({ path, component: defineComponent({ render: () => h('div', '测试页面') }) })),
    })
    await router.push('/overview')

    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp(AppLayout).use(createPinia()).use(router)
    mounted.mount(host)
    await nextTick()

    const bottomLinks = [...host.querySelectorAll('.bottom-nav a')]
    expect(bottomLinks.map(link => link.textContent?.trim())).toEqual([
      '趋势总览', '跨平台榜', '数据', '报表素材', '出图',
    ])
    expect(bottomLinks.some(link => link.getAttribute('href') === '/operations')).toBe(false)
    expect(bottomLinks.some(link => link.getAttribute('href') === '/settings')).toBe(false)
    expect(host.querySelector('.top-actions a[href="/operations"]')).not.toBeNull()
    expect(host.querySelector('.top-actions a[href="/settings"]')).not.toBeNull()
  })
})
