import { computed, reactive, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { createApiClient } from '@/api'
import type { ApiClient, HistoryBundle, LoadHistoryOptions } from '@/api'
import { mergePlatformData } from '@/domain'
import type { AppSettings, Platform, PlatformData, TopicRow } from '@/types'

const SETTINGS_KEY = 'pulse-atlas.settings.v1'
const PRIMARY_KEY = 'pulse-atlas.primary.v1'
type PrimaryMetric = 'value' | 'users' | 'discussApp'
const PRIMARY_DEFAULT: Record<Platform, PrimaryMetric> = { dy: 'value', xhs: 'value' }

/** 每个平台上次挑的主指标：切平台、刷新页面都还记着（抖音 value/users，小红书 value/discussApp）。 */
function loadPrimary(): Record<Platform, PrimaryMetric> {
  try {
    const saved = JSON.parse(localStorage.getItem(PRIMARY_KEY) || '{}') as Partial<Record<Platform, PrimaryMetric>>
    return { ...PRIMARY_DEFAULT, ...saved }
  } catch {
    return { ...PRIMARY_DEFAULT }
  }
}

const DEFAULTS: AppSettings = {
  mode: 'auto',
  token: '',
  repo: 'santady/pulse-atlas',
  pwaDataBase: 'https://raw.githubusercontent.com/santady/pulse-atlas-data/mirror/data/',
}

function loadSettings(): AppSettings {
  try {
    const saved = JSON.parse(localStorage.getItem(SETTINGS_KEY) || '{}') as Partial<AppSettings>
    return { ...DEFAULTS, ...saved }
  } catch {
    return { ...DEFAULTS }
  }
}

export const useAppStore = defineStore('app', () => {
  const settings = ref<AppSettings>(loadSettings())
  const platform = ref<Platform>('dy')
  const data = reactive<Record<Platform, PlatformData | null>>({ dy: null, xhs: null })
  const loading = reactive<Record<Platform, boolean>>({ dy: false, xhs: false })
  const errors = reactive<Record<Platform, string>>({ dy: '', xhs: '' })
  const primaryByPlatform = loadPrimary()
  const filters = reactive({ q: '', cat: '', primary: primaryByPlatform.dy as PrimaryMetric, metric: 'd1', sort: 'desc' })
  const rangeDays = ref(1)
  const trendMode = ref<'total' | 'delta'>('delta')
  const selectedId = ref('')
  const compareId = ref('')
  const lastRefresh = ref<number | null>(null)
  const historyLoading = ref(false)
  const historyError = ref('')
  const loadInflight = new Map<string, Promise<PlatformData | null>>()
  const loadSequence = new Map<Platform, number>()
  const historyInflight = new Map<string, { scope: number; promise: Promise<void> }>()
  const historyDone = new Set<string>()
  const historyLatest = new Map<string, number>()
  let historySequence = 0
  let historyScope = 0

  const api = computed<ApiClient>(() => createApiClient(settings.value))
  const currentData = computed(() => data[platform.value])
  const currentRows = computed(() => data[platform.value]?.rows ?? [])
  const categories = computed(() => {
    const values = new Set<string>()
    for (const side of ['dy', 'xhs'] as const) {
      for (const row of data[side]?.rows ?? []) {
        for (const category of row.categories) values.add(category)
      }
    }
    return [...values].sort((a, b) => a.localeCompare(b, 'zh-CN'))
  })
  const selectedTopic = computed<TopicRow | null>(() =>
    currentRows.value.find(row => row.id === selectedId.value) ?? null,
  )
  const isLocal = computed(() => {
    if (settings.value.mode !== 'auto') return settings.value.mode === 'local'
    return ['localhost', '127.0.0.1'].includes(location.hostname)
  })

  function invalidateHistory(): void {
    historyScope += 1
    historyLoading.value = false
    historyError.value = ''
  }

  watch([platform, selectedId, compareId, rangeDays], invalidateHistory, { flush: 'sync' })
  watch(platform, (next, prev) => {
    // 切平台不再把主指标打回「浏览量」：各平台各记各的，切回来还是上次那列。
    if (prev) {
      primaryByPlatform[prev] = filters.primary as PrimaryMetric
      try {
        localStorage.setItem(PRIMARY_KEY, JSON.stringify(primaryByPlatform))
      } catch { /* private mode */ }
    }
    filters.primary = primaryByPlatform[next] ?? 'value'
    filters.metric = 'd1'
    filters.sort = 'desc'
  })
  watch(() => filters.primary, value => {
    // users 是「第二列」的通用键：抖音=参与人数，小红书=笔记数
    const valid = value === 'value' ||
      value === 'users' ||
      (platform.value === 'xhs' && value === 'discussApp')
    if (!valid) {
      filters.primary = 'value'
      return
    }
    primaryByPlatform[platform.value] = value
    try {
      localStorage.setItem(PRIMARY_KEY, JSON.stringify(primaryByPlatform))
    } catch { /* private mode */ }
    filters.metric = 'd1'
    filters.sort = 'desc'
  })
  watch(() => [
    settings.value.mode,
    settings.value.repo,
    settings.value.pwaDataBase,
  ], invalidateHistory, { flush: 'sync' })

  function saveSettings(): void {
    try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings.value)) } catch { /* private mode */ }
  }

  async function load(side: Platform = platform.value, force = false): Promise<PlatformData | null> {
    const requestKey = `${side}:${force ? 'force' : 'read'}`
    const existing = loadInflight.get(requestKey) ?? (!force ? loadInflight.get(`${side}:force`) : undefined)
    if (existing) return existing
    const serial = (loadSequence.get(side) ?? 0) + 1
    loadSequence.set(side, serial)
    loading[side] = true
    errors[side] = ''
    const pending = (async (): Promise<PlatformData | null> => {
      try {
        const result = await api.value.loadPlatformData(side, { force, bulk: true })
        if (loadSequence.get(side) !== serial) return data[side]
        data[side] = mergePlatformData(data[side], result)
        lastRefresh.value = Date.now()
        return data[side]
      } catch (error) {
        if (loadSequence.get(side) === serial) {
          errors[side] = error instanceof Error ? error.message : '数据加载失败'
        }
        return null
      } finally {
        if (loadSequence.get(side) === serial) loading[side] = false
      }
    })().finally(() => {
      if (loadInflight.get(requestKey) === pending) loadInflight.delete(requestKey)
    })
    loadInflight.set(requestKey, pending)
    return pending
  }

  async function ensureBoth(force = false): Promise<void> {
    await Promise.all([load('dy', force), load('xhs', force)])
  }

  async function refresh(force = true): Promise<PlatformData | null> {
    return load(platform.value, force)
  }

  function mergeHistoryBundle(side: Platform, bundle: HistoryBundle): void {
    const patches = new Map<Platform, HistoryBundle>()
    const add = (target: Platform, id: string, points: HistoryBundle['history'][string]) => {
      const patch = patches.get(target) ?? { history: {} }
      patch.history[id] = points
      patches.set(target, patch)
    }
    for (const [id, points] of Object.entries(bundle.history)) {
      if (side === 'dy' && id.startsWith('xhs:')) add('xhs', id.slice(4), points)
      else add(side, id, points)
    }
    for (const [id, points] of Object.entries(bundle.discuss ?? {})) {
      const patch = patches.get(side) ?? { history: {} }
      patch.discuss = { ...(patch.discuss ?? {}), [id]: points }
      patches.set(side, patch)
    }
    for (const [target, patch] of patches) {
      const current = data[target]
      if (current) data[target] = mergePlatformData(current, { ...current, ...patch })
    }
  }

  async function ensureHistory(
    side: Platform,
    id: string,
    opts: LoadHistoryOptions = {},
  ): Promise<void> {
    if (!id) return
    const options = { days: rangeDays.value, ...opts }
    const requestKey = [
      side, id, options.days ?? '', options.from ?? '', options.to ?? '', options.xhs ? 1 : 0,
    ].join('|')
    if (!options.force && historyDone.has(requestKey)) return
    const scope = historyScope
    const existing = historyInflight.get(requestKey)
    if (existing?.scope === scope) return existing.promise
    const targetKey = `${side}|${id}`
    const serial = ++historySequence
    historyLatest.set(targetKey, serial)
    if (![...historyInflight.values()].some(item => item.scope === scope)) historyError.value = ''
    historyLoading.value = true
    const request: { scope: number; promise: Promise<void> } = { scope, promise: Promise.resolve() }
    const promise = (async (): Promise<void> => {
      try {
        const bundle = await api.value.loadHistorySeries(side, id, options)
        if (scope !== historyScope || historyLatest.get(targetKey) !== serial) return
        mergeHistoryBundle(side, bundle)
        historyDone.add(requestKey)
      } catch (error) {
        if (scope === historyScope && historyLatest.get(targetKey) === serial) {
          historyError.value = error instanceof Error ? error.message : '历史趋势加载失败'
        }
      } finally {
        if (historyInflight.get(requestKey) === request) historyInflight.delete(requestKey)
        if (scope === historyScope) {
          historyLoading.value = [...historyInflight.values()].some(item => item.scope === scope)
        }
      }
    })()
    request.promise = promise
    historyInflight.set(requestKey, request)
    return promise
  }

  function setPlatform(side: Platform): void {
    platform.value = side
    filters.cat = ''
    filters.q = ''
    // 主指标交给 watch(platform)：各平台记着上次选的那列（小红书「App 讨论量」不再被打回浏览量）。
    filters.metric = 'd1'
    filters.sort = 'desc'
    selectedId.value = ''
    compareId.value = ''
    // 切换到尚未加载的平台时补一次强制请求；否则总览会直接落到空状态。
    if (!data[side]) void load(side, true)
  }

  function updateSettings(patch: Partial<AppSettings>): void {
    historyDone.clear()
    settings.value = { ...settings.value, ...patch }
    saveSettings()
  }

  function selectTopic(row: TopicRow): void {
    platform.value = row.platform
    selectedId.value = row.id
    compareId.value = ''
  }

  /** 本机服务专有：让后端立刻从云端镜像同步数据文件（不重启、不动 git）。 */
  async function syncData(): Promise<string> {
    if (!isLocal.value) return '公开镜像会自动读最新数据，无需同步'
    try {
      const result = await api.value.git('sync-data')
      return String(result.msg || '数据已同步')
    } catch {
      // 老后端没有这个动作时静默跳过，别让「刷新」因此报错。
      return ''
    }
  }

  async function collect(row?: TopicRow): Promise<void> {
    const target = row ?? selectedTopic.value
    if (!target) throw new Error('请先选择主题')
    await api.value.collect(target.platform, target.id)
    await Promise.all([load(target.platform, true)])
  }

  async function removeTopic(row: TopicRow, both = true): Promise<void> {
    await api.value.deleteTopic(row.platform, row.id, both)
    selectedId.value = ''
    compareId.value = ''
    await Promise.all([load('dy', true), load('xhs', true)])
  }

  return {
    settings, platform, data, loading, errors, filters, rangeDays, trendMode,
    selectedId, compareId, lastRefresh, historyLoading, historyError, api, currentData, currentRows, categories,
    selectedTopic, isLocal, load, ensureBoth, refresh, syncData, ensureHistory, setPlatform, updateSettings,
    selectTopic, collect, removeTopic, saveSettings,
  }
})
