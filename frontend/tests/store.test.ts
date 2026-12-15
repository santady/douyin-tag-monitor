import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { ApiClient } from '@/api'
import { createApiClient } from '@/api'
import type { PlatformData } from '@/types'
import { useAppStore } from '@/stores/app'

vi.mock('@/api', () => ({ createApiClient: vi.fn() }))

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}

const loadHistorySeries = vi.fn()

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  loadHistorySeries.mockReset()
  vi.mocked(createApiClient).mockReturnValue({ loadHistorySeries } as unknown as ApiClient)
})

describe('数据刷新竞态', () => {
  it('强制刷新不被普通请求复用，旧响应也不会覆盖新数据', async () => {
    const cached = deferred<PlatformData>()
    const fresh = deferred<PlatformData>()
    const loadPlatformData = vi.fn()
      .mockReturnValueOnce(cached.promise)
      .mockReturnValueOnce(fresh.promise)
    vi.mocked(createApiClient).mockReturnValue({ loadPlatformData } as unknown as ApiClient)
    const app = useAppStore()
    const data = (value: string): PlatformData => ({
      platform: 'dy', topics: [], rows: [], history: {}, meta: { value }, loadedAt: Date.now() / 1000,
    })

    const cachedRun = app.load('dy')
    const freshRun = app.load('dy', true)
    expect(loadPlatformData).toHaveBeenCalledTimes(2)
    expect(loadPlatformData.mock.calls[0][1]).toEqual({ force: false, bulk: true })
    expect(loadPlatformData.mock.calls[1][1]).toEqual({ force: true, bulk: true })

    fresh.resolve(data('最新'))
    await freshRun
    expect(app.data.dy?.meta.value).toBe('最新')

    cached.resolve(data('昨晚'))
    await cachedRun
    expect(app.data.dy?.meta.value).toBe('最新')
    expect(app.loading.dy).toBe(false)
  })
})

describe('历史请求状态', () => {
  it('并行请求全部结束后才清除加载状态，并共享同键请求', async () => {
    const first = deferred<{ history: { a: [] } }>()
    const second = deferred<{ history: { b: [] } }>()
    loadHistorySeries.mockImplementation((_side: string, id: string) => id === 'a' ? first.promise : second.promise)
    const app = useAppStore()

    const firstRun = app.ensureHistory('dy', 'a', { days: 7 })
    const duplicate = app.ensureHistory('dy', 'a', { days: 7 })
    const secondRun = app.ensureHistory('dy', 'b', { days: 7 })
    expect(loadHistorySeries).toHaveBeenCalledTimes(2)
    expect(app.historyLoading).toBe(true)

    second.resolve({ history: { b: [] } })
    await secondRun
    expect(app.historyLoading).toBe(true)
    first.resolve({ history: { a: [] } })
    await Promise.all([firstRun, duplicate])
    expect(app.historyLoading).toBe(false)
  })

  it('切换时间范围后，旧请求不会覆盖新范围或重新打开加载状态', async () => {
    const oldRange = deferred<{ history: { a: [] } }>()
    const newRange = deferred<{ history: { a: [] } }>()
    loadHistorySeries.mockReturnValueOnce(oldRange.promise).mockReturnValueOnce(newRange.promise)
    const app = useAppStore()

    const oldRun = app.ensureHistory('dy', 'a', { days: 7 })
    app.rangeDays = 3
    const newRun = app.ensureHistory('dy', 'a', { days: 3 })
    newRange.resolve({ history: { a: [] } })
    await newRun
    expect(app.historyLoading).toBe(false)

    oldRange.resolve({ history: { a: [] } })
    await oldRun
    expect(app.historyLoading).toBe(false)
    expect(app.historyError).toBe('')
  })
})
