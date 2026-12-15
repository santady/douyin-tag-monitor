import { gunzipSync } from 'fflate'
import {
  filterSnapshots,
  normalizeDyHistory,
  normalizeLocalState,
  normalizeMirrorDataset,
  normalizeXhsSeries,
  stripRetryHistory,
} from '@/domain'
import type {
  AddTopicInput,
  AnomalyReport,
  AppSettings,
  CategoryWindow,
  ChartOptions,
  DiscussPoint,
  Platform,
  PlatformData,
  SearchResult,
  RunStatus,
  Snapshot,
} from '@/types'
import {
  MIRROR_DATA_BASE,
  mirrorDatasetCache,
  orderMirrorBases,
  readMirrorCachedFile,
  readMirrorGzip,
  readMirrorJson,
} from './mirror'
import { getPlatformData, savePlatformData } from './offline'

const GITHUB_API = 'https://api.github.com'
const DEFAULT_GITHUB_REPO = 'santady/pulse-atlas'

export interface LoadPlatformOptions {
  force?: boolean
  bulk?: boolean
}

export interface LoadHistoryOptions {
  days?: number
  from?: number
  to?: number
  force?: boolean
  /** Request the same-name XHS overlay from the local DY history endpoint. */
  xhs?: boolean
}

export interface HistoryBundle {
  history: Record<string, Snapshot[]>
  discuss?: Record<string, DiscussPoint[]>
}

export interface AssetImage {
  platform: Platform
  file: string
  title: string
  url: string
  stale: boolean
  modifiedAt: number | null
  source: 'imglist' | 'state'
}

export interface RebuildResult {
  ok: boolean
  pngs: string[]
  msg?: string
}

type JsonObject = Record<string, unknown>

export interface ApiClient {
  loadPlatformData(platform: Platform, opts?: LoadPlatformOptions): Promise<PlatformData>
  loadHistory(platform: Platform, id: string, opts?: LoadHistoryOptions): Promise<Snapshot[]>
  loadHistorySeries(platform: Platform, id: string, opts?: LoadHistoryOptions): Promise<HistoryBundle>
  loadAnomaly(platform: Platform): Promise<AnomalyReport>
  chartOptions(): Promise<ChartOptions>
  search(platform: Platform, q: string): Promise<SearchResult[]>
  addTopic(input: AddTopicInput): Promise<JsonObject>
  deleteTopic(platform: Platform, id: string, both?: boolean): Promise<JsonObject>
  collect(platform?: Platform, id?: string): Promise<JsonObject>
  run(action?: 'dispatch' | 'status'): Promise<JsonObject>
  runStatus(): Promise<RunStatus>
  git(action: 'status' | 'pull' | 'push' | 'sync-data'): Promise<JsonObject>
  renderChart(payload: JsonObject): Promise<JsonObject>
  categoryChart(cat: string, win?: CategoryWindow): Promise<JsonObject>
  combineCharts(names?: string[]): Promise<JsonObject>
  loadReport(platform: Platform): Promise<string>
  loadImages(): Promise<AssetImage[]>
  imageUrl(platform: Platform, file: string): string
  rebuildCharts(platform: Platform, category?: string): Promise<RebuildResult>
  douban(payload: JsonObject): Promise<JsonObject>
  doubanStatus(): Promise<JsonObject>
}

function isObject(value: unknown): value is JsonObject {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function query(values: Record<string, string | number | undefined>): string {
  const params = Object.entries(values)
    .filter(([, value]) => value !== undefined)
    .map(([key, value]) => `${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`)
  return params.length ? `?${params.join('&')}` : ''
}

/** JSON request helper. Authorization is opt-in and restricted to one origin. */
async function requestJson<T = JsonObject>(
  url: string,
  init: RequestInit = {},
  auth?: { token: string; origin: string },
  force = false,
): Promise<T> {
  const headers = new Headers(init.headers)
  if (!headers.has('Accept')) headers.set('Accept', 'application/json')
  if (init.body !== undefined && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  if (auth?.token) {
    const base = typeof location === 'undefined' ? 'https://pulse-atlas.local' : location.href
    if (new URL(url, base).origin === new URL(auth.origin).origin) {
      headers.set('Authorization', `Bearer ${auth.token}`)
    } else {
      headers.delete('Authorization')
    }
  }
  const options: RequestInit = { ...init, headers, credentials: 'omit' }
  if (force) options.cache = 'no-store'
  const response = await fetch(url, options)
  const text = await response.text()
  let data: unknown
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    throw new Error(response.ok ? '响应不是有效 JSON' : `HTTP ${response.status}`)
  }
  if (!response.ok) {
    throw new Error(isObject(data) && typeof data.error === 'string' && data.error
      ? data.error
      : `HTTP ${response.status}`)
  }
  if (isObject(data) && typeof data.error === 'string' && data.error) {
    throw new Error(data.error)
  }
  return data as T
}

async function requestText(url: string, force = false): Promise<string> {
  const response = await fetch(url, {
    headers: { Accept: 'text/markdown, text/plain;q=0.9' },
    credentials: 'omit',
    ...(force ? { cache: 'no-store' } : {}),
  })
  const text = await response.text()
  if (!response.ok) throw new Error(text.trim() || `HTTP ${response.status}`)
  return text
}

function parseDiscuss(raw: unknown): Record<string, DiscussPoint[]> {
  if (!isObject(raw)) return {}
  const grouped: Record<string, DiscussPoint[]> = {}
  for (const [batch, records] of Object.entries(raw)) {
    const batchTs = Number(batch)
    if (!Number.isFinite(batchTs) || !Array.isArray(records)) continue
    for (const record of records) {
      if (!isObject(record)) continue
      const pageId = String(record.page_id || '')
      const discuss = record.discuss
      const displayText = typeof record.discuss_text === 'string' ? record.discuss_text.trim() : ''
      const capped = record.capped === true
      const valid = pageId
        && String(record.source || '').includes('App 网关')
        && record.precision === 1
        && (record.capped === false || (capped && !!displayText))
        && typeof discuss === 'number'
        && Number.isFinite(discuss)
      if (!valid) continue
      const recordedAt = record.at == null ? NaN : Number(record.at)
      const point: DiscussPoint = { ts: Number.isFinite(recordedAt) ? recordedAt : batchTs, value: discuss }
      if (displayText) point.displayText = displayText
      // Legacy capped App rows are display-only: retain their text/precision instead of
      // silently treating the numeric placeholder as an exact observation.
      if (capped) {
        point.capped = true
        point.precision = 1
        point.origin = String(record.source || '')
      }
      ;(grouped[pageId] ||= []).push(point)
    }
  }
  for (const points of Object.values(grouped)) points.sort((a, b) => a.ts - b.ts)
  return grouped
}

function normalizeRemoteDataset(
  platform: Platform,
  topics: unknown,
  history: unknown,
  discuss: Record<string, DiscussPoint[]>,
  cached = false,
): PlatformData {
  return normalizeMirrorDataset(
    Array.isArray(topics) ? topics.filter(isObject) : [],
    isObject(history) ? history : {},
    platform,
    discuss,
    cached ? { cached: true } : {},
  )
}

function localPath(platform: Platform, path: string): string {
  return `${platform === 'xhs' ? '/noteapi/api' : '/api'}${path}`
}

function normalizeSearchResults(platform: Platform, payload: unknown): SearchResult[] {
  if (!Array.isArray(payload) && !isObject(payload)) return []
  const candidates = Array.isArray(payload) ? payload
    : Array.isArray(payload.rows) ? payload.rows
      : Array.isArray(payload.items) ? payload.items
        : Array.isArray(payload.results) ? payload.results
          : []
  const seen = new Set<string>()
  const out: SearchResult[] = []
  for (const candidate of candidates) {
    if (!isObject(candidate)) continue
    const id = candidate.id ?? candidate.ch_id ?? candidate.page_id
    const name = candidate.name ?? candidate.title ?? candidate.keyword
    if ((typeof id !== 'string' && typeof id !== 'number') || !id) continue
    if (typeof name !== 'string' || !name.trim()) continue
    const resultPlatform = candidate.platform === 'dy' || candidate.platform === 'xhs'
      ? candidate.platform
      : platform
    const category = candidate.category ?? candidate.cat
    const result: SearchResult = {
      platform: resultPlatform,
      id: String(id),
      name: name.trim(),
    }
    if (typeof category === 'string' && category.trim()) result.category = category.trim()
    const key = `${result.platform}:${result.id}`
    if (!seen.has(key)) {
      seen.add(key)
      out.push(result)
    }
  }
  return out
}

function githubRepo(settings: AppSettings): string {
  const repo = settings.repo.trim()
  if (!repo) throw new Error('请先配置 GitHub 仓库（owner/repo）')
  if (!/^[^/\s]+\/[^/\s]+$/.test(repo)) throw new Error('GitHub 仓库配置应为 owner/repo')
  return repo
}

async function readGithubFile(
  path: string,
  settings: AppSettings,
  force: boolean,
): Promise<Uint8Array> {
  const repo = githubRepo(settings)
  const encodedPath = path.split('/').map(encodeURIComponent).join('/')
  const encodedRepo = repo.split('/').map(encodeURIComponent).join('/')
  const url = `${GITHUB_API}/repos/${encodedRepo}/contents/${encodedPath}?ref=main`
  const file = await requestJson<JsonObject>(
    url,
    { headers: { Accept: 'application/vnd.github+json' } },
    { token: settings.token, origin: GITHUB_API },
    force,
  )
  if (typeof file.content === 'string' && file.content) {
    try {
      const binary = atob(file.content.replace(/\s/g, ''))
      return Uint8Array.from(binary, char => char.charCodeAt(0))
    } catch {
      throw new Error(`${path} 的 GitHub 内容编码无效`)
    }
  }
  if (typeof file.download_url === 'string' && file.download_url) {
    // A raw download URL is a different origin: deliberately send no token.
    const response = await fetch(file.download_url, force ? { cache: 'no-store', credentials: 'omit' } : { credentials: 'omit' })
    if (!response.ok) throw new Error(`${path} 下载失败 HTTP ${response.status}`)
    return new Uint8Array(await response.arrayBuffer())
  }
  throw new Error(`${path} 无可用内容`)
}

async function readGithubJson<T>(path: string, settings: AppSettings, force: boolean): Promise<T> {
  return JSON.parse(new TextDecoder().decode(await readGithubFile(path, settings, force))) as T
}

async function readGithubGzip<T>(path: string, settings: AppSettings, force: boolean): Promise<T> {
  const bytes = await readGithubFile(path, settings, force)
  const decoded = bytes[0] === 0x1f && bytes[1] === 0x8b ? gunzipSync(bytes) : bytes
  return JSON.parse(new TextDecoder().decode(decoded)) as T
}

function safeAssetFile(platform: Platform, value: unknown): string | null {
  if (typeof value !== 'string') return null
  const file = value.trim()
  const prefix = platform === 'xhs' ? 'xhs_chart_' : 'combined_'
  if (!file.startsWith(prefix) || !file.endsWith('.png')) return null
  if (file.includes('/') || file.includes('\\') || file.includes('..') || file.includes('\0')) return null
  return file
}

function imageTitle(platform: Platform, file: string): string {
  const prefix = platform === 'xhs' ? 'xhs_chart_' : 'combined_'
  return file.slice(prefix.length, -'.png'.length) || '未分类'
}

export function buildImageUrl(platform: Platform, file: string): string {
  const safe = safeAssetFile(platform, file)
  if (!safe) throw new Error('图片文件名不合法')
  return platform === 'xhs'
    ? `/noteapi/png?f=${encodeURIComponent(safe)}`
    : `/file/${encodeURIComponent(safe)}`
}

/** Normalize GET /api/imglist without trusting filenames from the response. */
export function normalizeCombinedImages(raw: unknown): AssetImage[] {
  if (!isObject(raw) || !Array.isArray(raw.files)) return []
  const stale = new Set(Array.isArray(raw.stale) ? raw.stale.filter(item => typeof item === 'string') : [])
  const files = [...new Set(raw.files
    .map(file => safeAssetFile('dy', file))
    .filter((file): file is string => file !== null))]
    .sort((a, b) => a.localeCompare(b, 'zh-CN'))
  return files.map(file => ({
    platform: 'dy',
    file,
    title: imageTitle('dy', file),
    url: buildImageUrl('dy', file),
    stale: stale.has(file),
    modifiedAt: null,
    source: 'imglist',
  }))
}

/** Normalize XHS state.meta.pngs entries ({ f, t }) from GET /noteapi/api/state. */
export function normalizeXhsImages(raw: unknown, latestDataTs: number | null = null): AssetImage[] {
  if (!Array.isArray(raw)) return []
  const latest = latestDataTs != null && Number.isFinite(latestDataTs) ? latestDataTs : null
  const images = new Map<string, AssetImage>()
  for (const entry of raw) {
    const file = safeAssetFile('xhs', isObject(entry) ? entry.f : entry)
    if (!file || images.has(file)) continue
    const rawTime = isObject(entry) ? entry.t : null
    const modifiedAt = typeof rawTime === 'number' && Number.isFinite(rawTime) && rawTime > 0 ? rawTime : null
    images.set(file, {
      platform: 'xhs',
      file,
      title: imageTitle('xhs', file),
      url: buildImageUrl('xhs', file),
      stale: modifiedAt != null && latest != null && modifiedAt + 600 < latest,
      modifiedAt,
      source: 'state',
    })
  }
  return [...images.values()].sort((a, b) => b.title.localeCompare(a.title, 'zh-CN'))
}

export function normalizeRebuildResult(raw: unknown, platform: Platform): RebuildResult {
  if (!isObject(raw)) return { ok: false, pngs: [] }
  const pngs = Array.isArray(raw.pngs)
    ? [...new Set(raw.pngs
      .map(file => safeAssetFile(platform, file))
      .filter((file): file is string => file !== null))]
    : []
  return {
    ok: raw.ok === true,
    pngs,
    ...(typeof raw.msg === 'string' && raw.msg.trim() ? { msg: raw.msg.trim() } : {}),
  }
}

export function createApiClient(settings: Partial<AppSettings> = {}): ApiClient {
  const config: AppSettings = {
    mode: settings.mode ?? 'auto',
    token: settings.token ?? '',
    repo: settings.repo ?? DEFAULT_GITHUB_REPO,
    pwaDataBase: settings.pwaDataBase || MIRROR_DATA_BASE,
  }
  const hostname = typeof location === 'undefined' ? '' : location.hostname.toLowerCase()
  const localHost = hostname === 'localhost' || hostname === '127.0.0.1'
  const mode = config.mode === 'auto' ? (localHost ? 'local' : 'mirror') : config.mode
  const mirrorBase = config.pwaDataBase || MIRROR_DATA_BASE
  const inflight = new Map<string, Promise<PlatformData>>()
  const historyInflight = new Map<string, Promise<HistoryBundle>>()
  const datasetCache = new Map<Platform, PlatformData>()

  function requireLocal(action: string): void {
    if (mode === 'github') {
      throw new Error(`GitHub 模式仅支持读取，请连接本机服务后再${action}`)
    }
    if (mode !== 'local') {
      throw new Error(`当前为只读数据模式，请连接本机服务后再${action}`)
    }
  }

  async function cacheMirrorDataset(platform: Platform): Promise<PlatformData | null> {
    try {
      const topics = await readMirrorCachedFile(
        platform === 'xhs' ? 'xhs_topics.json' : 'topics.json',
        { base: mirrorBase },
      )
      if (!topics) return null
      const history = await readMirrorCachedFile(
        platform === 'xhs' ? 'xhs_history.json.gz' : 'history.json.gz',
        { base: mirrorBase },
      )
      if (!history) return null
      let rawDiscuss: unknown = null
      if (platform === 'xhs') {
        try {
          const discuss = await readMirrorCachedFile('xhs_topic_discuss.json.gz', { base: mirrorBase })
          if (discuss) {
            const decoded = discuss[0] === 0x1f && discuss[1] === 0x8b ? gunzipSync(discuss) : discuss
            rawDiscuss = JSON.parse(new TextDecoder().decode(decoded))
          }
        } catch {
          rawDiscuss = null
        }
      }
      return normalizeRemoteDataset(
        platform,
        JSON.parse(new TextDecoder().decode(topics)),
        JSON.parse(new TextDecoder().decode(history[0] === 0x1f && history[1] === 0x8b
          ? gunzipSync(history)
          : history)),
        platform === 'xhs' ? parseDiscuss(rawDiscuss) : {},
        true,
      )
    } catch {
      return null
    }
  }

  async function fetchRemoteDataset(platform: Platform, force: boolean): Promise<PlatformData> {
    const isXhs = platform === 'xhs'
    let fromCache = false
    const onCache = () => { fromCache = true }
    // 自定义镜像地址只按它自己读；默认地址先在 raw 与各 jsDelivr 节点间挑最新的一份。
    const custom = mirrorBase.replace(/\/+$/, '') !== MIRROR_DATA_BASE.replace(/\/+$/, '')
    const options = {
      force,
      base: mirrorBase,
      bases: custom ? undefined : await orderMirrorBases(force),
      onCache,
    }
    const [topics, history, rawDiscuss] = await Promise.all([
      isXhs
        ? readMirrorJson('xhs_topics.json', options)
        : readMirrorJson('topics.json', options),
      isXhs
        ? readMirrorGzip('xhs_history.json.gz', options)
        : readMirrorGzip('history.json.gz', options),
      isXhs
        ? readMirrorGzip('xhs_topic_discuss.json.gz', options).catch(() => null)
        : Promise.resolve(null),
    ])
    return normalizeRemoteDataset(
      platform,
      topics,
      history,
      isXhs ? parseDiscuss(rawDiscuss) : {},
      fromCache,
    )
  }

  async function fetchGithubDataset(platform: Platform, force: boolean): Promise<PlatformData> {
    githubRepo(config) // Fail before issuing any request when configuration is blank.
    const isXhs = platform === 'xhs'
    const [topics, history, rawDiscuss] = await Promise.all([
      isXhs
        ? readGithubJson('xhs_topics.json', config, force)
        : readGithubJson('topics.json', config, force),
      isXhs
        ? readGithubGzip('xhs_history.json.gz', config, force)
        : readGithubGzip('history.json.gz', config, force),
      isXhs
        ? readGithubGzip('xhs_topic_discuss.json.gz', config, force).catch(() => null)
        : Promise.resolve(null),
    ])
    return normalizeRemoteDataset(
      platform,
      topics,
      history,
      isXhs ? parseDiscuss(rawDiscuss) : {},
    )
  }

  async function loadRemote(platform: Platform, force: boolean): Promise<PlatformData> {
    const requestKey = `${platform}:${force ? 'force' : 'read'}`
    const existing = inflight.get(requestKey) ?? (!force ? inflight.get(`${platform}:force`) : undefined)
    if (existing) return existing
    const pending: Promise<PlatformData> = (async () => {
      try {
        const data = mode === 'github'
          ? await fetchGithubDataset(platform, force)
          : await fetchRemoteDataset(platform, force)
        datasetCache.set(platform, data)
        mirrorDatasetCache.set(platform, data)
        await savePlatformData(platform, data)
        return data
      } catch (error) {
        if (mode === 'mirror') {
          const fromResponseCache = await cacheMirrorDataset(platform)
          if (fromResponseCache) {
            datasetCache.set(platform, fromResponseCache)
            mirrorDatasetCache.set(platform, fromResponseCache)
            await savePlatformData(platform, fromResponseCache)
            return fromResponseCache
          }
          const fromDatabase = await getPlatformData(platform)
          if (fromDatabase) {
            const data = { ...stripRetryHistory(fromDatabase), cached: true }
            datasetCache.set(platform, data)
            mirrorDatasetCache.set(platform, data)
            return data
          }
        }
        throw error
      }
    })().finally(() => {
      if (inflight.get(requestKey) === pending) inflight.delete(requestKey)
    })
    inflight.set(requestKey, pending)
    return pending
  }

  async function loadPlatformData(platform: Platform, opts: LoadPlatformOptions = {}): Promise<PlatformData> {
    if (mode === 'local') {
      const payload = await requestJson(
        localPath(platform, '/state?spark=0'),
        {},
        undefined,
        opts.force,
      )
      return normalizeLocalState(payload, platform)
    }
    const cached = datasetCache.get(platform)
    if (cached && !opts.force) return { ...cached, cached: true }
    return loadRemote(platform, !!opts.force)
  }

  async function fetchHistorySeries(
    platform: Platform,
    id: string,
    opts: LoadHistoryOptions = {},
  ): Promise<HistoryBundle> {
    const url = mode === 'local'
      ? localPath(platform, platform === 'xhs' ? '/series' : '/history')
        + query({
          ...(platform === 'xhs' ? { page_id: id } : { ch_id: id }),
          days: opts.days,
          from: opts.from,
          to: opts.to,
          ...(platform === 'dy' && opts.xhs ? { xhs: 1 } : {}),
        })
      : ''
    const requestKey = mode === 'local'
      ? `${url}|force=${!!opts.force}`
      : `${platform}|${id}|${opts.days ?? ''}|${opts.from ?? ''}|${opts.to ?? ''}|force=${!!opts.force}`
    const existing = historyInflight.get(requestKey)
    if (existing) return existing
    const pending: Promise<HistoryBundle> = (async (): Promise<HistoryBundle> => {
      let history: Record<string, Snapshot[]>
      let discuss: Record<string, DiscussPoint[]> | undefined
      if (mode === 'local') {
        const payload = await requestJson(url, {}, undefined, opts.force)
        if (platform === 'xhs') {
          const normalized = normalizeXhsSeries(payload)
          history = normalized.history
          discuss = normalized.discuss
        } else {
          history = normalizeDyHistory(payload)
        }
      } else {
        let data = datasetCache.get(platform)
        if (!data || opts.force) data = await loadPlatformData(platform, { force: opts.force, bulk: true })
        history = data.history
        discuss = data.discuss
      }
      const filteredHistory = Object.fromEntries(
        Object.entries(history ?? {}).map(([key, points]) => [
          key,
          filterSnapshots(points, opts.days, opts.from, opts.to),
        ]),
      )
      const filteredDiscuss = discuss && Object.fromEntries(
        Object.entries(discuss).map(([key, points]) => [
          key,
          filterSnapshots<DiscussPoint>(points, opts.days, opts.from, opts.to),
        ]),
      )
      return {
        history: filteredHistory,
        ...(filteredDiscuss ? { discuss: filteredDiscuss } : {}),
      }
    })().finally(() => {
      if (historyInflight.get(requestKey) === pending) historyInflight.delete(requestKey)
    })
    historyInflight.set(requestKey, pending)
    return pending
  }

  return {
    loadPlatformData,
    loadHistorySeries: fetchHistorySeries,

    async loadHistory(platform, id, opts = {}) {
      const bundle = await fetchHistorySeries(platform, id, opts)
      return bundle.history[id] ?? []
    },

    async loadAnomaly(platform) {
      if (mode !== 'local') {
        return { ok: true, items: [], shorts: [], drops: [], unavailable: true }
      }
      return requestJson<AnomalyReport>(localPath(platform, '/anomaly'))
    },

    async chartOptions() {
      if (mode !== 'local') throw new Error('出图工作台需要连接本机服务')
      return requestJson<ChartOptions>('/api/chart/options')
    },

    async search(platform, q) {
      if (mode === 'mirror') throw new Error('镜像模式为只读模式，请连接本机服务后搜索主题')
      if (mode === 'github') throw new Error('GitHub 模式不提供主题搜索，请连接本机服务后搜索')
      const payload = await requestJson(
        platform === 'xhs'
          ? localPath(platform, `/search${query({ kw: q })}`)
          : localPath(platform, `/topics/lookup${query({ q })}`),
      )
      return normalizeSearchResults(platform, payload)
    },

    async addTopic(input) {
      requireLocal('添加主题')
      return requestJson('/api/topics/both', {
        method: 'POST',
        body: JSON.stringify({
          name: input.name,
          dy_name: input.dyName,
          xhs_name: input.xhsName,
          category: input.category,
          categories: input.categories?.length ? input.categories : [input.category],
          dy: input.dy,
          xhs: input.xhs,
          force: input.force,
        }),
      })
    },

    async deleteTopic(platform, id, both = true) {
      requireLocal('删除主题')
      return requestJson(localPath(platform, '/topics') + query({
        ...(platform === 'xhs' ? { page_id: id } : { ch_id: id }),
        both: both ? 1 : 0,
      }), { method: 'DELETE' })
    },

    async collect(platform = 'dy', id) {
      requireLocal('采集')
      return requestJson(localPath(platform, '/collect'), {
        method: 'POST',
        body: JSON.stringify(platform === 'xhs' ? { page_id: id } : { ch_id: id, platform }),
      })
    },

    async run(action = 'dispatch') {
      requireLocal('运行云端任务')
      return requestJson('/api/run', { method: 'POST', body: JSON.stringify({ action }) })
    },

    async runStatus() {
      if (mode !== 'local') return { ok: false, found: false, status: 'unavailable' }
      return requestJson<RunStatus>('/api/run')
    },

    async git(action) {
      requireLocal('同步 Git')
      return requestJson('/api/git', { method: 'POST', body: JSON.stringify({ action }) })
    },

    async renderChart(payload) {
      requireLocal('出图')
      return requestJson('/api/chart/render', { method: 'POST', body: JSON.stringify(payload) })
    },

    async categoryChart(cat, win = {}) {
      requireLocal('分类出图')
      // win 三选一：{date} 补历史某天 / {hours} 近 N 小时 / {start,end} 自选起止；
      // 空对象 = 最新滚动 24 小时（覆盖默认那张 combined_分类.png）
      return requestJson('/api/chart/category', { method: 'POST', body: JSON.stringify({ cat, ...win }) })
    },

    async combineCharts(names = []) {
      requireLocal('合成图表')
      return requestJson('/api/combine', { method: 'POST', body: JSON.stringify({ names }) })
    },

    async loadReport(platform) {
      requireLocal('读取报表')
      return requestText(platform === 'xhs' ? '/noteapi/api/report' : '/file/report.md', true)
    },

    async loadImages() {
      requireLocal('读取素材')
      return normalizeCombinedImages(await requestJson<unknown>('/api/imglist', {}, undefined, true))
    },

    imageUrl(platform, file) {
      return buildImageUrl(platform, file)
    },

    async rebuildCharts(platform, category) {
      requireLocal('重新出图')
      const cat = category?.trim()
      const payload = platform === 'xhs' && cat ? { cat } : {}
      const raw = await requestJson<unknown>(
        platform === 'xhs' ? '/noteapi/api/charts' : '/api/charts',
        { method: 'POST', body: JSON.stringify(payload) },
      )
      return normalizeRebuildResult(raw, platform)
    },

    async douban(payload) {
      requireLocal('发布豆瓣内容')
      return requestJson('/api/douban', { method: 'POST', body: JSON.stringify(payload) })
    },

    async doubanStatus() {
      if (mode !== 'local') return { ok: false }
      return requestJson<JsonObject>('/api/douban')
    },
  }
}
