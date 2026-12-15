import { gunzipSync } from 'fflate'
import type { Platform, PlatformData } from '@/types'

export const MIRROR_DATA_BASE = 'https://raw.githubusercontent.com/santady/pulse-atlas-data/mirror/data/'
export const MIRROR_CDN_BASE = 'https://cdn.jsdelivr.net/gh/santady/pulse-atlas-data@mirror/data/'
/** jsDelivr 的不同节点各自缓存同一个文件，新鲜度可能相差十几个小时。 */
export const MIRROR_CDN_BASES = [
  MIRROR_CDN_BASE,
  'https://fastly.jsdelivr.net/gh/santady/pulse-atlas-data@mirror/data/',
]
export const MIRROR_DATA_CACHE = 'pulse-atlas-data-v3'
/** v3 之前的缓存可能留着「重试点覆盖正点」的旧快照，升级时一次性清掉。 */
const LEGACY_DATA_CACHES = ['pulse-atlas-data-v2', 'pulse-atlas-data-v1']

export interface MirrorReadOptions {
  force?: boolean
  base?: string
  /** Ordered endpoints to try; defaults to GitHub raw followed by every jsDelivr node. */
  bases?: string[]
  /** Internal notification when a persistent response cache satisfies a read. */
  onCache?: () => void
}

/** Normalized bulk datasets, kept only in memory. */
export const mirrorDatasetCache = new Map<Platform, PlatformData>()

export interface MirrorMeta {
  source_sha?: string
  updated?: string
  keep_days?: number
}

function trimBase(base: string): string {
  return base.replace(/\/+$/, '')
}

function isDefaultBase(base: string | undefined): boolean {
  return !base || trimBase(base) === trimBase(MIRROR_DATA_BASE)
}

function mirrorUrl(path: string, base: string): string {
  const root = base.endsWith('/') ? base : `${base}/`
  const relative = path.replace(/^\/+/, '').split('/').map(encodeURIComponent).join('/')
  return root + relative
}

let legacyPurged = false

async function purgeLegacyCaches(): Promise<void> {
  if (legacyPurged || typeof caches === 'undefined') return
  legacyPurged = true
  try {
    const keys = await caches.keys()
    await Promise.all(keys
      .filter(key => LEGACY_DATA_CACHES.includes(key))
      .map(key => caches.delete(key)))
  } catch {
    // Cache API may be unavailable; the fresh network response is still valid.
  }
}

async function openCache(): Promise<Cache | null> {
  try {
    if (typeof caches === 'undefined') return null
    await purgeLegacyCaches()
    return await caches.open(MIRROR_DATA_CACHE)
  } catch {
    return null
  }
}

async function cachedFile(url: string): Promise<Uint8Array | null> {
  const cache = await openCache()
  if (!cache) return null
  try {
    const response = await cache.match(url)
    return response ? new Uint8Array(await response.arrayBuffer()) : null
  } catch {
    return null
  }
}

/** A manual refresh must change the cache key: jsDelivr edges ignore query strings
 *  for branch paths often enough that a plain re-request returns a file up to
 *  12 hours old, which reads as "refreshed but still stale" to the user. */
function bustUrl(url: string, force: boolean): string {
  if (!force) return url
  return `${url}${url.includes('?') ? '&' : '?'}t=${Date.now()}`
}

async function fetchBytes(url: string, force: boolean): Promise<Uint8Array | null> {
  try {
    const response = await fetch(bustUrl(url, force), force
      ? { cache: 'no-store' }
      : { cache: 'no-cache' })
    if (!response.ok) return null
    return new Uint8Array(await response.arrayBuffer())
  } catch {
    return null
  }
}

function metaTimestamp(value: unknown): number {
  if (typeof value !== 'string') return 0
  const parsed = Date.parse(value)
  return Number.isFinite(parsed) ? parsed : 0
}

/**
 * Order the public endpoints by their own `meta.json` freshness. Every jsDelivr
 * node caches each file independently, so `cdn.jsdelivr.net` can trail `fastly`
 * by half a day; reading `meta.json` (a few hundred bytes) first and then taking
 * the data files from the freshest reachable node keeps devices from pinning an
 * old hourly sample. Unreachable nodes are dropped, and the plain raw-first order
 * is kept when nothing answers.
 */
export async function orderMirrorBases(force = false): Promise<string[]> {
  const bases = [MIRROR_DATA_BASE, ...MIRROR_CDN_BASES]
  const probed = await Promise.all(bases.map(async base => {
    const bytes = await fetchBytes(mirrorUrl('meta.json', base), force)
    if (!bytes) return { base, updated: 0 }
    try {
      const meta = JSON.parse(new TextDecoder().decode(bytes)) as MirrorMeta
      return { base, updated: metaTimestamp(meta.updated) }
    } catch {
      return { base, updated: 0 }
    }
  }))
  const reachable = probed.filter(item => item.updated > 0)
  if (!reachable.length) return bases
  reachable.sort((a, b) => b.updated - a.updated)
  return reachable.map(item => item.base)
}

function endpointUrls(path: string, options: MirrorReadOptions): string[] {
  const { base, bases } = options
  if (bases?.length) return bases.map(item => mirrorUrl(path, item))
  const urls = [mirrorUrl(path, base ?? MIRROR_DATA_BASE)]
  if (isDefaultBase(base)) urls.push(...MIRROR_CDN_BASES.map(item => mirrorUrl(path, item)))
  return [...new Set(urls)]
}

/**
 * Read a public mirror file, preferring the network and falling back to the
 * persistent response cache. Cache failures must never make online reads fail.
 */
export async function readMirrorFile(
  path: string,
  options: MirrorReadOptions = {},
): Promise<Uint8Array> {
  const { force = false, base, onCache } = options
  const cache = await openCache()
  // 无论最终由哪个节点供给，持久缓存都按规范 URL 存放，离线读取不受节点影响。
  const cacheKey = mirrorUrl(path, isDefaultBase(base) ? MIRROR_DATA_BASE : (base as string))
  for (const candidate of endpointUrls(path, options)) {
    const bytes = await fetchBytes(candidate, force)
    if (!bytes) continue
    if (cache) {
      try {
        await cache.put(cacheKey, new Response(bytes.buffer as ArrayBuffer))
      } catch {
        // Storage can be unavailable or full; the fetched bytes are still valid.
      }
    }
    return bytes
  }

  const cached = await cachedFile(cacheKey)
  if (cached) {
    onCache?.()
    return cached
  }
  throw new Error(`数据镜像读取失败（GitHub raw 与 jsDelivr 都不通）：${path}`)
}

/** Cache-only read used to assemble a complete dataset after a network failure. */
export async function readMirrorCachedFile(
  path: string,
  { base = MIRROR_DATA_BASE }: MirrorReadOptions = {},
): Promise<Uint8Array | null> {
  return cachedFile(mirrorUrl(path, base))
}

export async function readMirrorJson<T = unknown>(
  path: string,
  options: MirrorReadOptions = {},
): Promise<T> {
  const bytes = await readMirrorFile(path, options)
  return JSON.parse(new TextDecoder().decode(bytes)) as T
}

export async function readMirrorGzip<T = unknown>(
  path: string,
  options: MirrorReadOptions = {},
): Promise<T> {
  const bytes = await readMirrorFile(path, options)
  const decoded = bytes[0] === 0x1f && bytes[1] === 0x8b ? gunzipSync(bytes) : bytes
  return JSON.parse(new TextDecoder().decode(decoded)) as T
}
