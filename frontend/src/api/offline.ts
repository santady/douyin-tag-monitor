import { del, get, set } from 'idb-keyval'
import type { Platform, PlatformData } from '@/types'
import { MIRROR_DATA_CACHE } from './mirror'

export function platformDataKey(platform: Platform): string {
  return `platform-data-${platform}`
}

/** Persist only public monitoring data, never settings, tokens, or credentials. */
export async function savePlatformData(platform: Platform, data: PlatformData): Promise<boolean> {
  try {
    await set(platformDataKey(platform), data)
    return true
  } catch {
    return false
  }
}

export async function getPlatformData(platform: Platform): Promise<PlatformData | null> {
  try {
    const data = await get<PlatformData>(platformDataKey(platform))
    return data && data.platform === platform ? data : null
  } catch {
    return null
  }
}

/** Explicit user action only; normal loading never deletes fallback data. */
export async function clearOfflineData(): Promise<void> {
  await Promise.all((['dy', 'xhs'] as const).map(platform => del(platformDataKey(platform))))
  if (typeof caches === 'undefined') return
  for (const name of [MIRROR_DATA_CACHE, 'pulse-atlas-data-v2', 'pulse-atlas-data-v1']) {
    try {
      const cache = await caches.open(name)
      for (const key of await cache.keys()) await cache.delete(key)
      await caches.delete(name)
    } catch {
      // A missing or locked cache must not block clearing the rest.
    }
  }
}
