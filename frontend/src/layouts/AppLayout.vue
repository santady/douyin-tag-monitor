<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'
import { useAppStore } from '@/stores/app'
import { useUiStore } from '@/stores/ui'
import { formatClock, formatDateTime } from '@/domain'
import type { PlatformData } from '@/types'
import AppIcon from '@/components/AppIcon.vue'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import ToastHost from '@/components/ToastHost.vue'
import TopicManager from '@/components/TopicManager.vue'

const route = useRoute()
const app = useAppStore()
const ui = useUiStore()
const addOpen = ref(false)
const refreshing = ref(false)
const AUTO_REFRESH_MS = 5 * 60 * 1000
let autoTimer: number | null = null
let autoBusy = false
const title = computed(() => String(route.meta.title || '主题观测台'))
function latestDataTs(data: PlatformData | null): number {
  return data ? Math.max(0, ...data.rows.map(row => row.ts ?? 0)) : 0
}
const latestTs = computed(() => latestDataTs(app.currentData))
const updated = computed(() => {
  return latestTs.value ? formatDateTime(latestTs.value) : app.currentData?.loadedAt ? formatDateTime(app.currentData.loadedAt / 1000) : '等待首次读取'
})
const stale = computed(() => latestTs.value > 0 && Date.now() / 1000 - latestTs.value > 2 * 60 * 60)
// 顶栏窄标签：没数据时别显示 updated.slice(5) 那半个「取」字。
const updatedShort = computed(() => (latestTs.value ? updated.value.slice(5) : '待数据'))
// 云端每小时 :01 左右采集一次，本轮快照之后的下一批就在下一个整点。
const nextSnapshot = computed(() => (latestTs.value ? formatClock(latestTs.value + 3600) : ''))
// 顶栏「数据截至」的完整说明：桌面端挂在 title 上，手机端点一下弹 toast。
const syncTitle = computed(() => `${app.platform === 'dy' ? '抖音' : '小红书'}数据截至 ${updated.value}`
  + `（云端每小时约 :01 采集一次${nextSnapshot.value ? `，下一批约 ${nextSnapshot.value}` : ''}）`
  + `${stale.value ? '，数据可能已过期' : ''}${app.currentData?.cached ? '，当前为离线缓存' : ''}`)
const observationNav = [
  { path: '/overview', label: '趋势总览', icon: 'overview' },
  { path: '/cross', label: '跨平台榜', icon: 'cross' },
  { path: '/workbench', label: '数据工作台', icon: 'workbench' },
]
const deliveryNav = [
  { path: '/assets', label: '报表与素材', icon: 'file' },
  { path: '/studio', label: '出图工作台', icon: 'studio' },
  { path: '/operations', label: '任务与发布', icon: 'operations' },
  { path: '/settings', label: '设置', icon: 'settings' },
]
const mobileNav = computed(() => [...observationNav, ...deliveryNav]
  .filter(item => !['/operations', '/settings'].includes(item.path))
  .map(item => ({ ...item, mobileLabel: item.path === '/assets' ? '报表素材' : item.label.replace('工作台', '') })))
function isActive(path: string): boolean {
  if (path === '/workbench') return route.path.startsWith('/workbench') || route.path.startsWith('/topic/')
  return route.path === path
}
function notifyRefreshResult(data: PlatformData | null): void {
  if (!data) ui.notify('刷新失败，仍显示上次数据', 'error')
  else if (data.cached) ui.notify('网络不可用，当前显示离线缓存', 'error')
  else ui.notify('数据已更新', 'success')
}
async function refresh(): Promise<void> {
  refreshing.value = true
  const previousTs = latestTs.value
  try {
    // 本机服务不会自己变成新数据：先让后端从云端镜像拉一次，再来读状态。
    let syncNote = ''
    if (app.isLocal && (!previousTs || Date.now() / 1000 - previousTs > 5 * 60)) {
      const message = await app.syncData()
      if (/失败|不可达/.test(message)) syncNote = message
    }
    const data = await app.refresh()
    if (!data) {
      const reason = app.errors[app.platform]
      ui.notify(reason ? `刷新失败：${reason}` : '刷新失败，仍显示上次数据', 'error')
    } else if (data.cached) {
      ui.notify(`网络不可用，显示的是 ${updated.value} 的离线缓存`, 'error')
    } else if (previousTs > 0 && latestDataTs(data) <= previousTs) {
      // 云端每小时才出一条快照，同一小时内刷新本来就不会有新数据，这不算失败。
      if (syncNote) ui.notify(`${syncNote}；当前仍是 ${updated.value}`, 'error')
      else ui.notify(`已是最新：云端快照 ${updated.value}，下一批约 ${nextSnapshot.value} 采集`, 'info')
    } else {
      ui.notify('数据已更新', 'success')
    }
  } finally {
    refreshing.value = false
  }
}
async function autoRefresh(): Promise<void> {
  if (autoBusy || refreshing.value || document.visibilityState === 'hidden') return
  if (Date.now() - (app.lastRefresh ?? 0) < AUTO_REFRESH_MS) return
  autoBusy = true
  try { await app.refresh() } finally { autoBusy = false }
}
function refreshWhenActive(): void {
  if (document.visibilityState === 'visible') void autoRefresh()
}
onMounted(() => {
  void app.refresh().then(data => { if (data?.cached) notifyRefreshResult(data) })
  autoTimer = window.setInterval(() => { void autoRefresh() }, AUTO_REFRESH_MS)
  window.addEventListener('focus', refreshWhenActive)
  window.addEventListener('pageshow', refreshWhenActive)
  window.addEventListener('pointerdown', refreshWhenActive, { capture: true, passive: true })
  document.addEventListener('visibilitychange', refreshWhenActive)
})
onUnmounted(() => {
  if (autoTimer != null) window.clearInterval(autoTimer)
  window.removeEventListener('focus', refreshWhenActive)
  window.removeEventListener('pageshow', refreshWhenActive)
  window.removeEventListener('pointerdown', refreshWhenActive, true)
  document.removeEventListener('visibilitychange', refreshWhenActive)
})
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar">
      <RouterLink to="/overview" class="brand" aria-label="主题观测台首页">
        <span class="brand-mark"><i /><i /><i /><i /></span>
        <span><b>主题观测台</b><small>TOPIC ATLAS</small></span>
      </RouterLink>
      <div class="side-label">数据观测</div>
      <nav class="side-nav" aria-label="数据观测">
        <RouterLink v-for="item in observationNav" :key="item.path" :to="item.path" :class="{ active: isActive(item.path) }">
          <AppIcon :name="item.icon" :size="18" /><span>{{ item.label }}</span><i v-if="isActive(item.path)" />
        </RouterLink>
      </nav>
      <div class="side-label side-label-second">交付与管理</div>
      <nav class="side-nav" aria-label="交付与管理">
        <RouterLink v-for="item in deliveryNav" :key="item.path" :to="item.path" :class="{ active: isActive(item.path) }">
          <AppIcon :name="item.icon" :size="18" /><span>{{ item.label }}</span><i v-if="isActive(item.path)" />
        </RouterLink>
      </nav>
      <div class="side-spacer" />
      <div class="source-status">
        <span class="live-dot" />
        <span><b>{{ app.isLocal ? '本机服务' : '公开镜像' }}</b><small>{{ app.currentData?.rows.length || 0 }} 个主题</small></span>
        <RouterLink v-if="!app.isLocal" to="/settings" aria-label="切换数据源"><AppIcon name="chevron" :size="14" /></RouterLink>
      </div>
    </aside>

    <div class="app-stage">
      <header class="topbar">
        <div class="mobile-brand"><span class="brand-mark"><i /><i /><i /><i /></span><b>观测站</b></div>
        <div class="page-ident"><span>{{ route.path.startsWith('/topic/') ? '主题档案' : 'WORKSPACE' }}</span><h1>{{ title }}</h1></div>
        <div class="top-actions">
          <span class="sync-state" :class="{ stale }" role="button" tabindex="0" :title="syncTitle" @click="ui.notify(syncTitle, 'info')" @keydown.enter="ui.notify(syncTitle, 'info')"><i class="live-dot" />{{ app.currentData?.cached ? '缓存 ' : '' }}{{ updatedShort }}</span>
          <RouterLink class="icon-button mobile-only" to="/operations" title="任务与发布" aria-label="任务与发布"><AppIcon name="operations" /></RouterLink>
          <RouterLink class="icon-button mobile-only" to="/settings" title="设置" aria-label="设置"><AppIcon name="settings" /></RouterLink>
          <button class="icon-button" :disabled="refreshing" title="刷新数据" aria-label="刷新数据" @click="refresh"><AppIcon name="refresh" :class="{ spin: refreshing }" /></button>
          <button class="button primary add-topic" @click="addOpen = true"><AppIcon name="plus" :size="17" /><span>新增主题</span></button>
        </div>
      </header>
      <main class="page-main">
        <RouterView v-slot="{ Component }"><component :is="Component" /></RouterView>
      </main>
    </div>

    <nav class="bottom-nav" aria-label="移动端导航">
      <RouterLink v-for="item in mobileNav" :key="item.path" :to="item.path" :class="{ active: isActive(item.path) }">
        <AppIcon :name="item.icon" :size="20" /><span>{{ item.mobileLabel }}</span>
      </RouterLink>
    </nav>

    <TopicManager :open="addOpen" @close="addOpen = false" />
    <ToastHost />
    <ConfirmDialog />
  </div>
</template>

<style scoped>
.mobile-only { display: none; }
/* 数据截至：桌面悬停看完整说明，手机点一下弹 toast */
.sync-state { cursor: pointer; -webkit-tap-highlight-color: transparent; }
.sync-state.stale { color: #b45309; }
.sync-state.stale .live-dot { background: #d97706; }
.side-label-second { margin-top: 14px; }
@media (max-width: 820px) {
  .mobile-only { display: inline-flex; }
  .bottom-nav { grid-template-columns: repeat(6, minmax(0, 1fr)); padding-left: 4px; padding-right: 4px; }
  .bottom-nav a { min-width: 0; gap: 3px; padding: 3px 1px; font-size: 8px; line-height: 1.2; }
  .bottom-nav a span { display: block; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
}
</style>
