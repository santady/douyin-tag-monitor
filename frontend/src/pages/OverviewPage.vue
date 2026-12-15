<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useRouter, useRoute } from 'vue-router'
import {
  compactNumber,
  csvCell,
  downloadText,
  filterTopicRows,
  formatDateTime,
  formatNumber,
} from '@/domain'
import type { DataMetric, TopicRow } from '@/types'
import { useAppStore } from '@/stores/app'
import { useUiStore } from '@/stores/ui'
import AppIcon from '@/components/AppIcon.vue'
import EmptyState from '@/components/EmptyState.vue'
import MetricDelta from '@/components/MetricDelta.vue'
import PlatformTabs from '@/components/PlatformTabs.vue'
import SelectMenu from '@/components/SelectMenu.vue'

const PAGE_SIZE = 50
const app = useAppStore()
const state = storeToRefs(app)
const ui = useUiStore()
const router = useRouter()
const route = useRoute()
const expanded = ref(false)

const rows = computed(() => filterTopicRows(state.currentRows.value.map(activeRow), {
  q: app.filters.q, cat: app.filters.cat, metric: app.filters.metric as DataMetric | 'name', sort: app.filters.sort as 'asc' | 'desc',
}))
const visibleRows = computed(() => rows.value.slice(0, expanded.value ? rows.value.length : PAGE_SIZE))
const metricOptions = computed(() => state.platform.value === 'dy'
  ? [{ id: 'value', label: '播放量' }, { id: 'users', label: '参与人数' }]
  : [{ id: 'value', label: '浏览量' }, { id: 'users', label: '笔记数' }, { id: 'discussApp', label: '讨论量' }])
const metricSelectOptions = computed(() => metricOptions.value.map(option => ({ value: option.id, label: option.label })))
const catSelectOptions = computed(() => [
  { value: '', label: '全部分类' },
  ...app.categories.map(cat => ({ value: cat, label: cat })),
])
const sortSelectOptions = [
  { value: 'desc', label: '从高到低' },
  { value: 'asc', label: '从低到高' },
]
const mobileSortOptions = computed(() => [
  { value: 'total', label: primaryLabel.value },
  { value: 'delta', label: '增量' },
  { value: 'qoq', label: '环比' },
])
const primaryMetric = computed<'value' | 'users' | 'discussApp'>(() => {
  if (app.filters.primary === 'users') return 'users'
  if (state.platform.value === 'xhs' && app.filters.primary === 'discussApp') return 'discussApp'
  return 'value'
})
function activeRow(row: TopicRow): TopicRow {
  if (primaryMetric.value === 'value') return row
  const metrics = primaryMetric.value === 'users' ? row.usersMetrics : row.discussAppMetrics
  return {
    ...row,
    h1: metrics?.h1 ?? null,
    h1qoq: metrics?.h1qoq ?? null,
    d1: metrics?.d1 ?? null,
    qoq: metrics?.qoq ?? null,
    d7: metrics?.d7 ?? null,
    d7qoq: metrics?.d7qoq ?? null,
  }
}
const primaryLabel = computed(() => {
  if (primaryMetric.value === 'users') return state.platform.value === 'dy' ? '参与人数' : '笔记数'
  if (primaryMetric.value === 'discussApp') return '讨论量'
  return state.platform.value === 'dy' ? '播放量' : '浏览量'
})
type PeriodKey = 'h1' | 'd1' | 'd7'
type PeriodQoqKey = 'h1qoq' | 'qoq' | 'd7qoq'
type MobileSort = 'total' | 'delta' | 'qoq'
const mobilePeriod = ref<PeriodKey>('d1')
const mobileSort = ref<MobileSort>('delta')
const mobilePeriods: { id: PeriodKey; label: string; delta: PeriodKey; qoq: PeriodQoqKey }[] = [
  { id: 'h1', label: '1h', delta: 'h1', qoq: 'h1qoq' },
  { id: 'd1', label: '24h', delta: 'd1', qoq: 'qoq' },
  { id: 'd7', label: '7d', delta: 'd7', qoq: 'd7qoq' },
]
const activeMobilePeriod = computed(() => mobilePeriods.find(period => period.id === mobilePeriod.value) ?? mobilePeriods[1])
const mobileSortMetric = computed<DataMetric>(() => {
  if (mobileSort.value === 'delta') return activeMobilePeriod.value.delta
  if (mobileSort.value === 'qoq') return activeMobilePeriod.value.qoq
  return primaryMetric.value
})
const mobileRows = computed(() => filterTopicRows(state.currentRows.value.map(activeRow), {
  q: app.filters.q,
  cat: app.filters.cat,
  metric: mobileSortMetric.value,
  sort: app.filters.sort as 'asc' | 'desc',
}))
const mobileVisibleRows = computed(() => mobileRows.value.slice(0, expanded.value ? mobileRows.value.length : PAGE_SIZE))
function primaryDisplay(row: TopicRow): string {
  if (primaryMetric.value === 'users') return compactNumber(row.secondary, 1, 'wan')
  if (primaryMetric.value === 'discussApp') {
    if (row.discussAppCapped) return row.discussAppText || '已封顶'
    return row.discussAppText || compactNumber(row.discussApp, 1, 'wan')
  }
  return formatNumber(row.value)
}
function periodValue(row: TopicRow, key: 'h1' | 'h1qoq' | 'd1' | 'qoq' | 'd7' | 'd7qoq'): number | null {
  return row[key] ?? null
}
type SortColumn = 'name' | 'value' | 'h1' | 'h1qoq' | 'd1' | 'qoq' | 'd7' | 'd7qoq' | 'd12' | 'users' | 'discussApp'
function sortBy(column: SortColumn): void {
  if (app.filters.metric === column) {
    app.filters.sort = app.filters.sort === 'asc' ? 'desc' : 'asc'
    return
  }
  app.filters.metric = column
  app.filters.sort = column === 'name' ? 'asc' : 'desc'
}
function sortAria(column: SortColumn): 'ascending' | 'descending' | 'none' {
  if (app.filters.metric !== column) return 'none'
  return app.filters.sort === 'asc' ? 'ascending' : 'descending'
}
function open(row: TopicRow): void {
  app.selectTopic(row)
  router.push({ name: 'workbench', params: { platform: row.platform, id: row.id } })
}
function exportCsv(): void {
  const header = ['平台', '主题', '分类', primaryLabel.value, state.platform.value === 'dy' ? '参与人数' : '笔记数', '小红书讨论量', '24h增量', '12h增量', '7d增量', '7d环比', '1h增量', '1h环比', '24h环比', '采样时间', 'ID']
  const body: unknown[][] = rows.value.map(row => [row.platform === 'dy' ? '抖音' : '小红书', row.name, row.categories.join('/'),
    row.value, row.secondary, row.discussApp, row.d1, row.d12, row.d7, row.d7qoq, row.h1, row.h1qoq, row.qoq,
    row.ts ? formatDateTime(row.ts) : '', row.id,
  ])
  const csv = '\ufeff' + [header, ...body].map(line => line.map(csvCell).join(',')).join('\r\n')
  if (!downloadText(`${state.platform.value}-topics-${new Date().toISOString().slice(0, 10)}.csv`, csv, 'text/csv;charset=utf-8')) {
    ui.notify('当前浏览器无法导出文件', 'error')
  }
}
watch(state.platform, () => {
  expanded.value = false
})
onMounted(() => {
  if (route.query.platform === 'dy' || route.query.platform === 'xhs') app.setPlatform(route.query.platform)
})
</script>

<template>
  <section class="overview-page">
    <div v-if="app.errors[app.platform]" class="notice error overview-error"><AppIcon name="info" :size="18" /><div>{{ app.errors[app.platform] }}<br><button class="button ghost small" @click="app.refresh()">重新连接</button></div></div>

    <div class="card monitor-card">
      <div class="card-head overview-card-head">
        <div class="overview-card-title"><h3>全部主题</h3><span class="tag">{{ rows.length }} 条 · 显示 {{ visibleRows.length }}</span></div>
        <PlatformTabs :model-value="app.platform" @update:model-value="app.setPlatform" />
      </div>
      <div class="card-body ranking-body">
        <div class="toolbar overview-toolbar">
          <div class="search-field"><AppIcon name="search" :size="17" /><input v-model="app.filters.q" class="input" placeholder="搜索主题名称或 ID" /></div>
          <label class="field"><span>分类</span><SelectMenu v-model="app.filters.cat" class="select" aria-label="分类筛选" :options="catSelectOptions" /></label>
          <label class="field"><span>指标</span><SelectMenu v-model="app.filters.primary" class="select" aria-label="指标筛选" :options="metricSelectOptions" /></label>
          <label class="field"><span>方向</span><SelectMenu v-model="app.filters.sort" class="select" aria-label="排序方向" :options="sortSelectOptions" /></label>
          <button class="button ghost" :disabled="!rows.length" @click="exportCsv"><AppIcon name="download" :size="16" />导出 CSV</button>
        </div>
        <div class="mobile-period-bar">
          <span class="mobile-period-label">时间段</span>
          <div class="segmented" role="tablist" aria-label="主题指标时间段">
            <button
              v-for="period in mobilePeriods"
              :key="period.id"
              type="button"
              role="tab"
              :class="{ active: mobilePeriod === period.id }"
              :aria-selected="mobilePeriod === period.id"
              @click="mobilePeriod = period.id"
            >{{ period.label }}</button>
          </div>
          <label class="mobile-sort-field">
            <span>排序</span>
            <SelectMenu v-model="mobileSort" class="select" aria-label="排序方式" :options="mobileSortOptions" />
          </label>
        </div>
        <div v-if="app.loading[app.platform] && !app.currentData" class="table-wrap"><div class="skeleton ranking-skeleton" /></div>
        <template v-else-if="visibleRows.length">
          <div class="table-wrap"><table class="data-table overview-table">
            <thead><tr><th>#</th><th class="sortable" :class="{ sorted: app.filters.metric === 'name' }" :aria-sort="sortAria('name')" tabindex="0" @click="sortBy('name')" @keydown.enter.prevent="sortBy('name')" @keydown.space.prevent="sortBy('name')">主题 / 分类<AppIcon v-if="app.filters.metric === 'name'" :name="app.filters.sort === 'asc' ? 'arrowUp' : 'arrowDown'" :size="12" /></th><th class="num sortable" :class="{ sorted: app.filters.metric === primaryMetric }" :aria-sort="sortAria(primaryMetric)" tabindex="0" @click="sortBy(primaryMetric)" @keydown.enter.prevent="sortBy(primaryMetric)" @keydown.space.prevent="sortBy(primaryMetric)">{{ primaryLabel }}<AppIcon v-if="app.filters.metric === primaryMetric" :name="app.filters.sort === 'asc' ? 'arrowUp' : 'arrowDown'" :size="12" /></th><th class="num sortable" :class="{ sorted: app.filters.metric === 'h1' }" :aria-sort="sortAria('h1')" tabindex="0" @click="sortBy('h1')" @keydown.enter.prevent="sortBy('h1')" @keydown.space.prevent="sortBy('h1')">1h 增量<AppIcon v-if="app.filters.metric === 'h1'" :name="app.filters.sort === 'asc' ? 'arrowUp' : 'arrowDown'" :size="12" /></th><th class="num sortable" :class="{ sorted: app.filters.metric === 'h1qoq' }" :aria-sort="sortAria('h1qoq')" tabindex="0" @click="sortBy('h1qoq')" @keydown.enter.prevent="sortBy('h1qoq')" @keydown.space.prevent="sortBy('h1qoq')">1h 环比<AppIcon v-if="app.filters.metric === 'h1qoq'" :name="app.filters.sort === 'asc' ? 'arrowUp' : 'arrowDown'" :size="12" /></th><th class="num sortable" :class="{ sorted: app.filters.metric === 'd1' }" :aria-sort="sortAria('d1')" tabindex="0" @click="sortBy('d1')" @keydown.enter.prevent="sortBy('d1')" @keydown.space.prevent="sortBy('d1')">24h 增量<AppIcon v-if="app.filters.metric === 'd1'" :name="app.filters.sort === 'asc' ? 'arrowUp' : 'arrowDown'" :size="12" /></th><th class="num sortable" :class="{ sorted: app.filters.metric === 'qoq' }" :aria-sort="sortAria('qoq')" tabindex="0" @click="sortBy('qoq')" @keydown.enter.prevent="sortBy('qoq')" @keydown.space.prevent="sortBy('qoq')">24h 环比<AppIcon v-if="app.filters.metric === 'qoq'" :name="app.filters.sort === 'asc' ? 'arrowUp' : 'arrowDown'" :size="12" /></th><th class="num sortable" :class="{ sorted: app.filters.metric === 'd7' }" :aria-sort="sortAria('d7')" tabindex="0" @click="sortBy('d7')" @keydown.enter.prevent="sortBy('d7')" @keydown.space.prevent="sortBy('d7')">7d 增量<AppIcon v-if="app.filters.metric === 'd7'" :name="app.filters.sort === 'asc' ? 'arrowUp' : 'arrowDown'" :size="12" /></th><th class="num sortable" :class="{ sorted: app.filters.metric === 'd7qoq' }" :aria-sort="sortAria('d7qoq')" tabindex="0" @click="sortBy('d7qoq')" @keydown.enter.prevent="sortBy('d7qoq')" @keydown.space.prevent="sortBy('d7qoq')">7d 环比<AppIcon v-if="app.filters.metric === 'd7qoq'" :name="app.filters.sort === 'asc' ? 'arrowUp' : 'arrowDown'" :size="12" /></th><th></th></tr></thead>
            <tbody><tr v-for="(row, index) in visibleRows" :key="row.id" @click="open(row)">
              <td><span class="rank-num" :class="{ top: index < 3 }">{{ index + 1 }}</span></td>
              <td><div class="topic-cell"><span class="topic-name"><b>{{ row.name }}</b><small>{{ row.categories.join(' · ') }}</small></span></div></td>
              <td class="num mono">{{ primaryDisplay(row) }}</td>
              <td class="num"><MetricDelta :value="periodValue(row, 'h1')" compact /></td>
              <td class="num"><MetricDelta :value="periodValue(row, 'h1qoq')" kind="percent" /></td>
              <td class="num"><MetricDelta :value="periodValue(row, 'd1')" compact /></td>
              <td class="num"><MetricDelta :value="periodValue(row, 'qoq')" kind="percent" /></td>
              <td class="num"><MetricDelta :value="periodValue(row, 'd7')" compact /></td>
              <td class="num"><MetricDelta :value="periodValue(row, 'd7qoq')" kind="percent" /></td>
              <td><button class="row-action" title="查看详情" aria-label="查看 {{ row.name }} 详情"><AppIcon name="chevron" :size="16" /></button></td>
            </tr></tbody>
          </table></div>
          <div class="mobile-list">
            <article v-for="(row, index) in mobileVisibleRows" :key="row.id" class="mobile-topic" @click="open(row)">
              <span class="rank-num" :class="{ top: index < 3 }">{{ index + 1 }}</span>
              <span class="topic-name">
                <b>{{ row.name }}</b>
                <small class="mobile-topic-meta">
                  <span>{{ row.category }}</span>
                  <span class="mobile-total">{{ primaryLabel }} <b>{{ primaryDisplay(row) }}</b></span>
                </small>
              </span>
              <span class="mobile-topic-period">
                <small>{{ activeMobilePeriod.label }} 增量</small>
                <MetricDelta :value="periodValue(row, activeMobilePeriod.delta)" compact />
                <small>{{ activeMobilePeriod.label }} 环比</small>
                <MetricDelta :value="periodValue(row, activeMobilePeriod.qoq)" kind="percent" />
              </span>
            </article>
          </div>
          <button v-if="rows.length > PAGE_SIZE" class="button soft expand-button" @click="expanded = !expanded">{{ expanded ? '收起列表' : `展开全部 ${rows.length} 个主题` }}<AppIcon name="chevron" :size="15" :class="{ rotated: expanded }" /></button>
        </template>
        <EmptyState v-else title="没有匹配的主题" description="调整关键词或分类，或新增一个监控主题。" />
      </div>
    </div>
  </section>
</template>

<style scoped>
.overview-error { margin-bottom: 10px; }
.monitor-card { overflow: hidden; }
.overview-card-head { padding-bottom: 8px; }
.overview-card-title { display: flex; align-items: center; gap: 8px; min-width: 0; }
.ranking-body { padding: 0 0 8px; }
.overview-toolbar { padding: 0 12px 8px; }
.overview-table td { height: 38px; }
.overview-table th.sortable { cursor: pointer; user-select: none; }
.overview-table th.sortable:hover { color: var(--ink); background: #f2f4f7; }
.overview-table th.sortable.sorted { color: var(--deep); }
.overview-table th.sortable svg { margin-left: 2px; vertical-align: -1px; }
.num { text-align: right !important; }
.ranking-skeleton { height: 330px; margin: 0 14px 12px; border-radius: 10px; }
.expand-button { display: flex; width: calc(100% - 32px); margin: 8px 16px 0; }
.rotated { transform: rotate(180deg); }
@media (max-width: 820px) {
  .overview-card-head { align-items: stretch; flex-direction: column; }
  .overview-card-head .platform-tabs { width: 100%; }
  .overview-card-head .platform-tabs button { flex: 1; justify-content: center; }
  .ranking-body { padding-bottom: 10px; }
  .overview-toolbar { padding: 0 12px 10px; }
  .expand-button { width: calc(100% - 24px); margin: 10px 12px 0; }
}
</style>
