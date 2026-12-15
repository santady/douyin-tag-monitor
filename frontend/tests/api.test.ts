import { gzipSync } from 'fflate'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Platform, PlatformData } from '@/types'
import { createApiClient } from '@/api/client'
import {
  MIRROR_DATA_BASE,
  MIRROR_CDN_BASE,
  MIRROR_DATA_CACHE,
  mirrorDatasetCache,
  readMirrorFile,
} from '@/api/mirror'
import { getPlatformData, platformDataKey, savePlatformData } from '@/api/offline'
import { normalizeLocalState, normalizeMirrorDataset } from '@/domain'

const domain = vi.hoisted(() => {
  const record = (value: unknown): value is Record<string, unknown> =>
    !!value && typeof value === 'object' && !Array.isArray(value)
  const normalizeHistory = (raw: unknown, platform: string) => {
    const body = record(raw) && 'series' in raw ? raw.series : raw
    const output: Record<string, unknown> = {}
    if (Array.isArray(body)) {
      for (const item of body) {
        if (!record(item)) continue
        const id = String(item.ch_id ?? item.page_id ?? '')
        const points = platform === 'dy' ? item.points : item.snaps
        if (id) output[id] = points
      }
    } else if (record(body)) {
      for (const [id, item] of Object.entries(body)) {
        output[id] = record(item) ? (platform === 'dy' ? item.points : item.snaps) : item
      }
    }
    return Object.fromEntries(Object.entries(output).map(([id, points]) => [id,
      Array.isArray(points)
        ? points.map(point => {
          const snapshot: Record<string, number> = { ts: Number(point[0]), value: Number(point[1]) }
          if (point.length > 2) snapshot.secondary = Number(point[2])
          if (point.length > 3) snapshot.source = Number(point[3])
          return snapshot
        }).sort((a, b) => a.ts - b.ts)
        : points,
    ]))
  }
  return {
    normalizeLocalState: vi.fn((raw: unknown, platform: string) => ({
      platform,
      topics: [],
      rows: [],
      history: {},
      meta: { raw },
      loadedAt: 1,
    })),
    normalizeMirrorDataset: vi.fn((
      topics: unknown,
      history: unknown,
      platform: string,
      discuss: unknown = {},
      meta: Record<string, unknown> = {},
    ) => ({
      platform,
      topics: Array.isArray(topics) ? topics : [],
      rows: [],
      history: normalizeHistory(history, platform),
      discuss,
      meta,
      loadedAt: 2,
      cached: meta.cached === true,
    })),
    normalizeDyHistory: vi.fn((raw: unknown) => normalizeHistory(raw, 'dy')),
    normalizeXhsHistory: vi.fn((raw: unknown) => normalizeHistory(raw, 'xhs')),
    normalizeXhsSeries: vi.fn((raw: unknown) => {
      const body = record(raw) && 'series' in raw ? raw.series : raw
      const discuss: Record<string, unknown> = {}
      const add = (key: string, entry: Record<string, unknown>) => {
        const id = String(entry.page_id ?? entry.id ?? key)
        const points = entry.discuss_points
        if (id && Array.isArray(points)) {
          discuss[id] = points.map(point => ({ ts: Number(point[0]), value: Number(point[1]) }))
        }
      }
      if (Array.isArray(body)) {
        for (const entry of body) if (record(entry)) add('', entry)
      } else if (record(body)) {
        for (const [key, entry] of Object.entries(body)) if (record(entry)) add(key, entry)
      }
      return { history: normalizeHistory(raw, 'xhs'), discuss }
    }),
    filterSnapshots: vi.fn((points: unknown, days?: number, from?: number, to?: number) => {
      if (!Array.isArray(points) || !points.length) return []
      const latest = Math.max(...points.map(point => Number(point.ts)))
      const start = from ?? (days == null ? undefined : latest - days * 86400)
      const end = to ?? latest
      return points.filter(point => point.ts >= (start ?? -Infinity) && point.ts <= end)
    }),
    stripRetryHistory: vi.fn((data: unknown) => data),
  }
})

const idb = vi.hoisted(() => ({ get: vi.fn(), set: vi.fn() }))

vi.mock('@/domain', () => domain)
vi.mock('idb-keyval', () => idb)

class MemoryCache {
  entries = new Map<string, Response>()
  delete = vi.fn(async () => true)

  async match(url: string) {
    return this.entries.get(url)?.clone() ?? null
  }

  async put(url: string, response: Response) {
    this.entries.set(url, response.clone())
  }
}

const encoder = new TextEncoder()
const jsonResponse = (value: unknown, status = 200) => new Response(JSON.stringify(value), {
  status,
  headers: { 'Content-Type': 'application/json' },
})
const gzipResponse = (value: unknown) => {
  const bytes = gzipSync(encoder.encode(JSON.stringify(value)))
  return new Response(bytes.buffer as ArrayBuffer, {
    headers: { 'Content-Type': 'application/gzip' },
  })
}
const dataset = (platform: Platform): PlatformData => ({
  platform,
  topics: [],
  rows: [],
  history: { a: [{ ts: 100, value: 10 }, { ts: 200, value: 20 }] },
  meta: {},
  loadedAt: 100,
})

let cache: MemoryCache
let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  cache = new MemoryCache()
  fetchMock = vi.fn()
  mirrorDatasetCache.clear()
  idb.get.mockReset().mockResolvedValue(null)
  idb.set.mockReset().mockResolvedValue(undefined)
  vi.stubGlobal('fetch', fetchMock)
  vi.stubGlobal('caches', { open: vi.fn(async () => cache) })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('local API', () => {
  it('uses the platform state URLs and no-store only for forced reads', async () => {
    fetchMock.mockImplementation(async () => jsonResponse({ ok: true, topics: [] }))
    const client = createApiClient({ mode: 'local', token: 'local-secret' })

    await client.loadPlatformData('dy', { force: true })
    await client.loadPlatformData('xhs')

    expect(fetchMock.mock.calls[0][0]).toBe('/api/state?spark=0')
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ cache: 'no-store', credentials: 'omit' })
    expect(fetchMock.mock.calls[1][0]).toBe('/noteapi/api/state?spark=0')
    expect(fetchMock.mock.calls[1][1].cache).toBeUndefined()
    expect(new Headers(fetchMock.mock.calls[0][1].headers).get('Authorization')).toBeNull()
    expect(new Headers(fetchMock.mock.calls[1][1].headers).get('Authorization')).toBeNull()
    expect(normalizeLocalState).toHaveBeenNthCalledWith(1, { ok: true, topics: [] }, 'dy')
    expect(normalizeLocalState).toHaveBeenNthCalledWith(2, { ok: true, topics: [] }, 'xhs')
  })

  it('builds DY and XHS history queries, including dates and overlay', async () => {
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ series: [{ ch_id: 'a', points: [[100, 10], [200, 20]] }] }))
      .mockResolvedValueOnce(jsonResponse({ series: { p1: { snaps: [[200, 20]] } } }))
    const client = createApiClient({ mode: 'local' })

    expect(await client.loadHistory('dy', 'a', { days: 7, from: 100, to: 200, xhs: true }))
      .toEqual([{ ts: 100, value: 10 }, { ts: 200, value: 20 }])
    expect(await client.loadHistory('xhs', 'p1', { days: 2 }))
      .toEqual([{ ts: 200, value: 20 }])

    expect(fetchMock.mock.calls[0][0]).toBe('/api/history?ch_id=a&days=7&from=100&to=200&xhs=1')
    expect(fetchMock.mock.calls[1][0]).toBe('/noteapi/api/series?page_id=p1&days=2')
  })

  it('returns XHS App discussion rounds separately from web-note history', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ series: {
      p1: {
        snaps: [[100, 900, 90, 1]],
        discuss_points: [[90, 1000], [110, 1500]],
      },
    } }))
    const bundle = await createApiClient({ mode: 'local' }).loadHistorySeries('xhs', 'p1', { days: 2 })

    expect(bundle.history.p1).toEqual([{ ts: 100, value: 900, secondary: 90, source: 1 }])
    expect(bundle.discuss?.p1).toEqual([{ ts: 90, value: 1000 }, { ts: 110, value: 1500 }])
    expect(fetchMock.mock.calls[0][0]).toBe('/noteapi/api/series?page_id=p1&days=2')
  })

  it('deduplicates identical in-flight history requests', async () => {
    let resolveFetch!: (response: Response) => void
    fetchMock.mockImplementation(() => new Promise<Response>(resolve => { resolveFetch = resolve }))
    const client = createApiClient({ mode: 'local' })

    const first = client.loadHistorySeries('dy', 'a', { days: 7 })
    const second = client.loadHistorySeries('dy', 'a', { days: 7 })
    expect(fetchMock).toHaveBeenCalledOnce()
    resolveFetch(jsonResponse({ series: [{ ch_id: 'a', points: [[100, 10]] }] }))

    await expect(first).resolves.toEqual({ history: { a: [{ ts: 100, value: 10 }] } })
    await expect(second).resolves.toEqual({ history: { a: [{ ts: 100, value: 10 }] } })
  })

  it('normalizes defensive search results and rejects malformed entries', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ rows: [
      { platform: 'xhs', page_id: 'p1', name: '  小红书  ', cat: '生活' },
      { ch_id: 'd1', name: '抖音' },
      { ch_id: 'd1', name: '重复' },
      { ch_id: '', name: '无 ID' },
      null,
      'bad',
    ] }))

    const results = await createApiClient({ mode: 'local' }).search('dy', '测试')

    expect(fetchMock.mock.calls[0][0]).toBe('/api/topics/lookup?q=%E6%B5%8B%E8%AF%95')
    expect(results).toEqual([
      { platform: 'xhs', id: 'p1', name: '小红书', category: '生活' },
      { platform: 'dy', id: 'd1', name: '抖音' },
    ])
  })

  it('uses exact local write endpoints and backend JSON field names', async () => {
    fetchMock.mockImplementation(async () => jsonResponse({ ok: true }))
    const client = createApiClient({ mode: 'local' })

    await client.addTopic({
      name: '主题', dyName: '抖音名', xhsName: '小红书名', dy: 'dy-id', xhs: 'xhs-id',
      category: '生活', force: true,
    })
    await client.deleteTopic('dy', 'd1', false)
    await client.deleteTopic('xhs', 'p1')
    await client.collect('xhs', 'p1')
    await client.run('status')
    await client.git('pull')
    await client.renderChart({ mode: 'curve' })
    await client.combineCharts()
    await client.douban({ mode: 'post' })

    expect(fetchMock.mock.calls.map(call => call[0])).toEqual([
      '/api/topics/both',
      '/api/topics?ch_id=d1&both=0',
      '/noteapi/api/topics?page_id=p1&both=1',
      '/noteapi/api/collect',
      '/api/run',
      '/api/git',
      '/api/chart/render',
      '/api/combine',
      '/api/douban',
    ])
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      name: '主题', dy_name: '抖音名', xhs_name: '小红书名', category: '生活',
      categories: ['生活'], dy: 'dy-id', xhs: 'xhs-id', force: true,
    })
    expect(JSON.parse(fetchMock.mock.calls[3][1].body)).toEqual({ page_id: 'p1' })
    expect(JSON.parse(fetchMock.mock.calls[4][1].body)).toEqual({ action: 'status' })
    expect(JSON.parse(fetchMock.mock.calls[5][1].body)).toEqual({ action: 'pull' })
    expect(JSON.parse(fetchMock.mock.calls[7][1].body)).toEqual({ names: [] })
  })

  it('surfaces the server error message', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ error: '服务不可用' }, 503))
    await expect(createApiClient({ mode: 'local' }).loadAnomaly('dy')).rejects.toThrow('服务不可用')
  })
})

describe('mirror and offline data', () => {
  it('encodes each relative path segment and uses the named cache', async () => {
    fetchMock.mockResolvedValue(new Response('ok'))
    await readMirrorFile('nested/a b.json', { base: 'https://example.com/data', force: true })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [calledUrl, calledInit] = fetchMock.mock.calls[0]
    expect(String(calledUrl).startsWith('https://example.com/data/nested/a%20b.json?t=')).toBe(true)
    expect(calledInit).toEqual({ cache: 'no-store' })
    expect(caches.open).toHaveBeenCalledWith(MIRROR_DATA_CACHE)
    expect(cache.entries.has('https://example.com/data/nested/a%20b.json')).toBe(true)
  })

  it('uses the CDN when the primary mirror endpoint fails and refreshes the offline cache', async () => {
    fetchMock
      .mockRejectedValueOnce(new TypeError('connection reset'))
      .mockResolvedValueOnce(new Response('fresh'))

    const bytes = await readMirrorFile('topics.json', { force: true })

    expect(new TextDecoder().decode(bytes)).toBe('fresh')
    const urls = fetchMock.mock.calls.map(([url]) => String(url))
    expect(urls[0].startsWith(`${MIRROR_DATA_BASE}topics.json?t=`)).toBe(true)
    // 手动刷新走 CDN 也必须换缓存键，否则 jsDelivr 会给回最多 12 小时前的旧文件。
    expect(urls[1].startsWith(`${MIRROR_CDN_BASE}topics.json?t=`)).toBe(true)
    expect(await cache.entries.get(`${MIRROR_DATA_BASE}topics.json`)?.text()).toBe('fresh')
  })

  it('parses gzip mirror data and filters XHS discuss batches exactly', async () => {
    fetchMock.mockImplementation(async (url: string) => {
      if (url.endsWith('/xhs_topics.json')) return jsonResponse([{ page_id: 'p1', name: '主题' }])
      if (url.endsWith('/xhs_history.json.gz')) return gzipResponse({ p1: [[200, 20], [100, 10]] })
      if (url.endsWith('/xhs_topic_discuss.json.gz')) return gzipResponse({
        '200': [
          { page_id: 'p1', source: 'App 网关 · 精确', precision: 1, capped: false, discuss: 20 },
          { page_id: 'p1', source: 'H5', precision: 1, capped: false, discuss: 999 },
          { page_id: 'p1', source: 'App 网关', precision: 2, capped: false, discuss: 999 },
          { page_id: 'p1', source: 'App 网关', precision: 1, capped: true, discuss: 999 },
          { page_id: 'p2', source: 'App 网关', precision: 1, capped: true, discuss: 9990000, discuss_text: '999万+', at: 150 },
          { page_id: 'p1', source: 'App 网关', precision: 1, capped: false, discuss: '999' },
          { source: 'App 网关', precision: 1, capped: false, discuss: 999 },
          { page_id: 'p1', source: 'App 网关', precision: 1, capped: false, discuss: null },
          { page_id: 'p1', source: 'App 网关', precision: 1, discuss: 999 },
        ],
        '100': [{ page_id: 'p1', source: 'App 网关', precision: 1, capped: false, discuss: 10 }],
        invalid: [{ page_id: 'p1', source: 'App 网关', precision: 1, capped: false, discuss: 999 }],
      })
      throw new Error(`unexpected URL ${url}`)
    })

    const data = await createApiClient({ mode: 'mirror', token: 'mirror-secret' }).loadPlatformData('xhs')

    expect(data.history).toEqual({ p1: [{ ts: 100, value: 10 }, { ts: 200, value: 20 }] })
    expect(data.discuss).toEqual({
      p1: [{ ts: 100, value: 10 }, { ts: 200, value: 20 }],
      p2: [{ ts: 150, value: 9990000, displayText: '999万+', capped: true, precision: 1, origin: 'App 网关' }],
    })
    expect(normalizeMirrorDataset).toHaveBeenCalledWith(
      [{ page_id: 'p1', name: '主题' }],
      { p1: [[200, 20], [100, 10]] },
      'xhs',
      {
        p1: [{ ts: 100, value: 10 }, { ts: 200, value: 20 }],
        p2: [{ ts: 150, value: 9990000, displayText: '999万+', capped: true, precision: 1, origin: 'App 网关' }],
      },
      {},
    )
    expect(cache.entries.size).toBe(3)
    for (const [url, init] of fetchMock.mock.calls) {
      expect(url).not.toContain('mirror-secret')
      expect(new Headers(init?.headers).get('Authorization')).toBeNull()
    }
  })

  it('falls back to CacheStorage on network failure without deleting data', async () => {
    cache.entries.set(`${MIRROR_DATA_BASE}topics.json`, jsonResponse([{ ch_id: 'a' }]))
    cache.entries.set(`${MIRROR_DATA_BASE}history.json.gz`, gzipResponse({ a: [[100, 10]] }))
    idb.get.mockResolvedValue(dataset('dy'))
    fetchMock.mockRejectedValue(new TypeError('offline'))

    const data = await createApiClient({ mode: 'mirror' }).loadPlatformData('dy')

    expect(data.cached).toBe(true)
    expect(data.history).toEqual({ a: [{ ts: 100, value: 10 }] })
    expect(idb.set).toHaveBeenCalledWith('platform-data-dy', data)
    expect(idb.get).not.toHaveBeenCalled()
    expect(cache.delete).not.toHaveBeenCalled()
  })

  it('falls back to the IndexedDB dataset when response files are unavailable', async () => {
    const saved = { ...dataset('dy'), cached: true }
    idb.get.mockResolvedValue(saved)
    fetchMock.mockRejectedValue(new TypeError('offline'))

    const data = await createApiClient({ mode: 'mirror' }).loadPlatformData('dy')

    expect(data).toEqual(saved)
    expect(idb.get).toHaveBeenCalledWith('platform-data-dy')
    expect(idb.set).not.toHaveBeenCalled()
    // 离线快照可能带着「重试点」，读出时必须再过滤一次。
    expect(domain.stripRetryHistory).toHaveBeenCalledWith(saved)
  })

  it('loads bulk mirror history only when needed and applies filter options', async () => {
    fetchMock.mockImplementation(async (url: string) => {
      const target = String(url)
      if (target.includes('meta.json')) return jsonResponse({ updated: '2026-11-29T14:00:00Z' })
      if (target.includes('topics.json')) return jsonResponse([])
      if (target.includes('history.json.gz')) return gzipResponse({ a: [[100, 10], [200, 20]] })
      throw new Error(`unexpected URL ${target}`)
    })
    const client = createApiClient({ mode: 'mirror' })

    const points = await client.loadHistory('dy', 'a', { days: 1 })
    await client.loadHistory('dy', 'a', { from: 150, to: 200 })

    expect(fetchMock.mock.calls.filter(([url]) => !String(url).includes('meta.json'))).toHaveLength(2)
    expect(domain.filterSnapshots).toHaveBeenNthCalledWith(
      1, [{ ts: 100, value: 10 }, { ts: 200, value: 20 }], 1, undefined, undefined,
    )
    expect(domain.filterSnapshots).toHaveBeenNthCalledWith(
      2, [{ ts: 100, value: 10 }, { ts: 200, value: 20 }], undefined, 150, 200,
    )
    expect(points).toEqual([{ ts: 100, value: 10 }, { ts: 200, value: 20 }])
  })

  it('reads mirror data from the freshest reachable node', async () => {
    const fastly = 'https://fastly.jsdelivr.net/gh/santady/pulse-atlas-data@mirror/data/'
    fetchMock.mockImplementation(async (url: string) => {
      const target = String(url)
      if (target.startsWith(MIRROR_DATA_BASE)) throw new TypeError('raw blocked')
      if (target.includes('meta.json')) {
        return target.startsWith(fastly)
          ? jsonResponse({ updated: '2026-11-29T14:25:24Z' })
          : jsonResponse({ updated: '2026-11-29T02:02:31Z' })
      }
      if (target.startsWith(fastly) && target.includes('topics.json')) return jsonResponse([{ ch_id: 'a' }])
      if (target.startsWith(fastly) && target.includes('history.json.gz')) {
        return gzipResponse({ a: [[1795960860, 10, null, 1]] })
      }
      throw new Error(`unexpected URL ${target}`)
    })

    const data = await createApiClient({ mode: 'mirror' }).loadPlatformData('dy')

    expect(data.history.a).toEqual([{ ts: 1795960860, value: 10, secondary: 0, source: 1 }])
    const dataCalls = fetchMock.mock.calls
      .map(([url]) => String(url))
      .filter(url => !url.includes('meta.json'))
    expect(dataCalls.every(url => url.startsWith(fastly))).toBe(true)
  })

  it('returns unavailable anomaly data and rejects local-only reads in mirror mode', async () => {
    const client = createApiClient({ mode: 'mirror' })
    await expect(client.loadAnomaly('xhs')).resolves.toEqual({
      ok: true, items: [], shorts: [], drops: [], unavailable: true,
    })
    await expect(client.chartOptions()).rejects.toThrow('出图工作台需要连接本机服务')
    await expect(client.search('dy', 'x')).rejects.toThrow('只读')
    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe('GitHub mode and credential scope', () => {
  it('uses the default repo and never sends the runtime token to raw downloads', async () => {
    const token = 'runtime-secret-token'
    const rawUrl = 'https://raw.githubusercontent.com/owner/repo/main/history.json.gz'
    fetchMock.mockImplementation(async (url: string) => {
      if (url.includes('/contents/topics.json')) {
        return jsonResponse({ encoding: 'base64', content: btoa('[]') })
      }
      if (url.includes('/contents/history.json.gz')) {
        return jsonResponse({ encoding: 'none', download_url: rawUrl })
      }
      if (url === rawUrl) return gzipResponse({ a: [[100, 10]] })
      throw new Error(`unexpected URL ${url}`)
    })

    const data = await createApiClient({ mode: 'github', token }).loadPlatformData('dy', { force: true })

    expect(data.history).toEqual({ a: [{ ts: 100, value: 10 }] })
    const apiCalls = fetchMock.mock.calls.filter(([url]) => String(url).startsWith('https://api.github.com'))
    expect(apiCalls).toHaveLength(2)
    expect(apiCalls[0][0]).toBe('https://api.github.com/repos/santady/pulse-atlas/contents/topics.json?ref=main')
    for (const [, init] of apiCalls) {
      expect(new Headers(init.headers).get('Authorization')).toBe(`Bearer ${token}`)
      expect(init.cache).toBe('no-store')
    }
    const rawCall = fetchMock.mock.calls.find(([url]) => url === rawUrl)
    expect(rawCall?.[0]).not.toContain(token)
    expect(new Headers(rawCall?.[1].headers).get('Authorization')).toBeNull()
  })

  it('rejects blank GitHub repository configuration before fetching', async () => {
    const client = createApiClient({ mode: 'github', repo: '   ' })
    await expect(client.loadPlatformData('dy')).rejects.toThrow('配置 GitHub 仓库')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('rejects every write in GitHub mode instead of inventing a transactional writer', async () => {
    const client = createApiClient({ mode: 'github', token: 'secret' })
    const writes = [
      () => client.addTopic({ category: '生活' }),
      () => client.deleteTopic('dy', 'a'),
      () => client.collect(),
      () => client.run(),
      () => client.git('push'),
      () => client.renderChart({}),
      () => client.combineCharts(['a']),
      () => client.douban({ mode: 'post' }),
    ]
    for (const write of writes) await expect(write()).rejects.toThrow('连接本机服务')
    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe('IndexedDB helpers', () => {
  it('uses platform-specific public data keys and handles storage rejection', async () => {
    const data = dataset('xhs')
    idb.set.mockResolvedValueOnce(undefined).mockRejectedValueOnce(new Error('quota'))
    idb.get.mockResolvedValueOnce(data).mockRejectedValueOnce(new Error('blocked'))

    await expect(savePlatformData('xhs', data)).resolves.toBe(true)
    await expect(savePlatformData('dy', data)).resolves.toBe(false)
    await expect(getPlatformData('xhs')).resolves.toBe(data)
    await expect(getPlatformData('dy')).resolves.toBeNull()
    expect(platformDataKey('dy')).toBe('platform-data-dy')
    expect(platformDataKey('xhs')).toBe('platform-data-xhs')
    expect(idb.set.mock.calls[0][1]).not.toHaveProperty('token')
  })
})
