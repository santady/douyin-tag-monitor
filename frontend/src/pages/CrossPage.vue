<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { storeToRefs } from 'pinia'
import { useRouter } from 'vue-router'
import { CROSS_METRICS, crossPlatformRankRows, csvCell, downloadText, formatNumber } from '@/domain'
import type { CrossSort } from '@/domain'
import type { CrossMetric, CrossRow, Platform } from '@/types'
import { useAppStore } from '@/stores/app'
import { useUiStore } from '@/stores/ui'
import AppIcon from '@/components/AppIcon.vue'
import EmptyState from '@/components/EmptyState.vue'
import SelectMenu from '@/components/SelectMenu.vue'

const PAGE_SIZE = 50
const app = useAppStore()
const state = storeToRefs(app)
const ui = useUiStore()
const router = useRouter()
const metric = ref<CrossMetric>('d1')
const sort = ref<CrossSort>('avg')
const bothOnly = ref(true)
const q = ref('')
const cat = ref('')
const metricSelectOptions = computed(() => Object.entries(CROSS_METRICS).map(([key, value]) => ({ value: key, label: value.label })))
const sortSelectOptions = [
  { value: 'avg', label: '平均增长率' },
  { value: 'max', label: '最高增长率' },
  { value: 'dy', label: '抖音增量' },
  { value: 'xhs', label: '小红书增量' },
]
const catSelectOptions = computed(() => [
  { value: '', label: '全部分类' },
  ...app.categories.map(item => ({ value: item, label: item })),
])
const expanded = ref(false)
const rows = computed(() => crossPlatformRankRows(state.data.value.dy, state.data.value.xhs, {
  metric: metric.value, sort: sort.value, bothOnly: bothOnly.value, q: q.value, cat: cat.value,
}))
const visibleRows = computed(() => rows.value.slice(0, expanded.value ? rows.value.length : PAGE_SIZE))
const complete = computed(() => rows.value.filter(row => row.complete).length)

function open(row: CrossRow, side: Platform): void {
  const topic = row[side]
  if (!topic) return
  state.platform.value = side
  state.selectedId.value = topic.id
  router.push({ name: 'workbench', params: { platform: side, id: topic.id } })
}
function exportCsv(): void {
  const header = ['排名', '主题', '分类', '抖音总量', '抖音增量', '抖音增长率', '小红书总量', '小红书增量', '小红书增长率', '领先平台', '领先百分点', '指标']
  const body = rows.value.map(row => [row.rank, row.name, row.categories.join('/'), row.dy?.value, row.dy?.delta, row.dy?.rate,
    row.xhs?.value, row.xhs?.delta, row.xhs?.rate, row.leading, row.gap, CROSS_METRICS[row.metric].short])
  const csv = '\ufeff' + [header, ...body].map(line => line.map(csvCell).join(',')).join('\r\n')
  if (!downloadText(`cross-growth-${metric.value}.csv`, csv, 'text/csv;charset=utf-8')) ui.notify('当前浏览器无法导出文件', 'error')
}
onMounted(() => app.ensureBoth(true))
</script>

<template>
  <section>
    <div class="card rank-card">
      <div class="card-head cross-card-head">
        <div class="cross-card-title"><h3>完整增长榜</h3><span class="tag">{{ rows.length }} 个 · 完整 {{ complete }}</span></div>
        <button class="button ghost" :disabled="!rows.length" @click="exportCsv"><AppIcon name="download" :size="16" />导出榜单</button>
      </div>
      <div class="card-body" style="padding: 0 0 14px">
        <div class="toolbar cross-toolbar">
          <div class="search-field"><AppIcon name="search" :size="17" /><input v-model="q" class="input" placeholder="搜索名称、ID 或分类" /></div>
          <label class="field"><span>增长窗口</span><SelectMenu v-model="metric" class="select" aria-label="增长窗口" :options="metricSelectOptions" /></label>
          <label class="field"><span>排序</span><SelectMenu v-model="sort" class="select" aria-label="排序方式" :options="sortSelectOptions" /></label>
          <label class="field"><span>分类</span><SelectMenu v-model="cat" class="select" aria-label="分类筛选" :options="catSelectOptions" /></label>
          <label class="check-control"><input v-model="bothOnly" type="checkbox" /><span>仅双平台</span></label>
        </div>

        <div v-if="(app.loading.dy || app.loading.xhs) && !app.data.dy" class="skeleton cross-skeleton" />
        <template v-else-if="visibleRows.length">
          <div class="table-wrap"><table class="data-table cross-table">
            <thead><tr><th>#</th><th>主题</th><th>领先平台</th><th class="num">领先百分点</th><th class="num side-dy">抖音增长率</th><th class="num side-xhs">小红书增长率</th><th>最近采样</th></tr></thead>
            <tbody><tr v-for="row in visibleRows" :key="row.name">
              <td><span class="rank-num" :class="{ top: row.rank <= 3 }">{{ row.rank }}</span></td>
              <td><div class="topic-cell"><span class="topic-name"><b>{{ row.name }}</b><small>{{ row.categories.join(' · ') }}</small></span></div></td>
              <td><span class="tag" :class="row.leading === '抖音' ? 'dy' : row.leading === '小红书' ? 'xhs' : ''">{{ row.leading || '不可比' }}</span></td>
              <td class="num mono"><b>{{ row.gap == null ? '—' : `${row.gap.toFixed(1)} pp` }}</b></td>
              <td class="num side-cell side-dy" @click.stop="open(row, 'dy')"><b class="mono">{{ row.dy?.rate == null ? '—' : `${row.dy.rate.toFixed(1)}%` }}</b><small>增量 {{ formatNumber(row.dy?.delta, 0, 'wan') }}</small></td>
              <td class="num side-cell side-xhs" @click.stop="open(row, 'xhs')"><b class="mono">{{ row.xhs?.rate == null ? '—' : `${row.xhs.rate.toFixed(1)}%` }}</b><small>增量 {{ formatNumber(row.xhs?.delta, 0, 'wan') }}</small></td>
              <td class="muted mono small">{{ row.latest ? new Date(row.latest * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—' }}</td>
            </tr></tbody>
          </table></div>
          <div class="mobile-list">
            <article v-for="row in visibleRows" :key="row.name" class="cross-mobile">
              <header><span class="rank-num" :class="{ top: row.rank <= 3 }">{{ row.rank }}</span><span class="topic-name"><b>{{ row.name }}</b><small>{{ row.categories.join(' · ') }}<template v-if="row.gap != null"> · 领先 {{ row.gap.toFixed(1) }} pp</template></small></span><span class="tag" :class="row.leading === '抖音' ? 'dy' : row.leading === '小红书' ? 'xhs' : ''">{{ row.leading || '不可比' }}</span></header>
              <div class="cross-mobile-sides">
                <button :disabled="!row.dy" @click="open(row, 'dy')"><span><i class="platform-dot dy" />抖音</span><b>{{ row.dy?.rate == null ? '—' : `${row.dy.rate.toFixed(1)}%` }}</b><small>增量 {{ formatNumber(row.dy?.delta, 0, 'wan') }}</small></button>
                <button :disabled="!row.xhs" @click="open(row, 'xhs')"><span><i class="platform-dot xhs" />小红书</span><b>{{ row.xhs?.rate == null ? '—' : `${row.xhs.rate.toFixed(1)}%` }}</b><small>增量 {{ formatNumber(row.xhs?.delta, 0, 'wan') }}</small></button>
              </div>
            </article>
          </div>
          <button v-if="rows.length > PAGE_SIZE" class="button soft expand-button" @click="expanded = !expanded">{{ expanded ? '收起列表' : `展开全部 ${rows.length} 个主题` }}<AppIcon name="chevron" :size="15" :class="{ rotated: expanded }" /></button>
        </template>
        <EmptyState v-else title="暂无可比较的同名主题" description="可关闭“仅双平台”查看单侧数据，或先连接数据源。" />
      </div>
    </div>
  </section>
</template>

<style scoped>
.rank-card { overflow: hidden; }
.cross-card-head { padding-bottom: 8px; }
.cross-card-title { display: flex; align-items: center; gap: 8px; min-width: 0; }
.cross-toolbar { padding: 0 12px 8px; }
.check-control { min-height: 34px; display: inline-flex; align-items: center; gap: 7px; color: var(--muted); font-size: 10px; padding: 0 5px; }
.check-control input { accent-color: var(--deep); }
.side-cell { cursor: pointer; }
.side-cell:hover { background: #f9fafb; }
.side-cell b, .side-cell small { display: block; margin: 3px 0; }
.side-cell small { color: var(--muted); font-family: var(--mono); font-size: 10px; }
.side-dy { border-left: 2px solid #b2ccff; }.side-xhs { border-left: 2px solid #fecdca; }
.cross-skeleton { height: 330px; margin: 0 14px 12px; }
.expand-button { display: flex; width: calc(100% - 32px); margin: 8px 16px 0; }
.rotated { transform: rotate(180deg); }
.cross-mobile { padding: 10px 12px; border-bottom: 1px solid var(--line); }
.cross-mobile header { display: flex; align-items: center; gap: 8px; }
.cross-mobile header .topic-name { flex: 1; }
.cross-mobile-sides { display: grid; grid-template-columns: 1fr 1fr; gap: 7px; margin-top: 8px; }
.cross-mobile-sides button { display: grid; grid-template-columns: 1fr auto; gap: 3px 8px; align-items: baseline; padding: 8px 9px; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); text-align: left; }
.cross-mobile-sides button > span { display: flex; align-items: center; gap: 5px; color: var(--muted); font-size: 8px; }
.cross-mobile-sides b { font-family: var(--mono); font-size: 14px; }
.cross-mobile-sides small { grid-column: 1 / -1; color: var(--muted); font-family: var(--mono); font-size: 10px; }
@media (max-width: 820px) {
  .cross-card-head { align-items: center; flex-direction: row; }
  .cross-card-head .button { flex: none; }
  .cross-toolbar { padding: 0 12px 10px; }
  .expand-button { width: calc(100% - 24px); margin: 10px 12px 0; }
}
</style>
