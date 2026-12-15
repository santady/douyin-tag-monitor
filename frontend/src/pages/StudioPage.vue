<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import type { ChartMode, ChartOptions } from '@/types'
import { useAppStore } from '@/stores/app'
import { useUiStore } from '@/stores/ui'
import AppIcon from '@/components/AppIcon.vue'
import EmptyState from '@/components/EmptyState.vue'
import SelectMenu from '@/components/SelectMenu.vue'

interface StudioTopic { name: string; cat?: string; cats?: string[]; platforms?: string[]; latest_label?: string; sort_value?: number }
interface RenderResult { ok?: boolean; preview?: string; url?: string; path?: string; filename?: string; format?: string; width?: number; height?: number; bytes?: number; elapsed_ms?: number; title?: string; window?: { mode?: string; hours?: number } }
const app = useAppStore()
const ui = useUiStore()
const options = ref<ChartOptions | null>(null)
const topics = ref<StudioTopic[]>([])
const selected = ref<string[]>([])
const showAllSelected = ref(false)
const visibleSelected = computed(() => showAllSelected.value ? selected.value : selected.value.slice(0, 12))
const q = ref('')
const loading = ref(false)
const rendering = ref(false)
const combining = ref(false)
const error = ref('')
const result = ref<RenderResult | null>(null)
const preview = ref<HTMLElement | null>(null)
const combineResult = ref<{ file?: string; count?: number } | null>(null)
const form = reactive({ mode: 'compare' as ChartMode, metric: 'd1', date: '', start_date: '', end_date: '', step: 2, width: 1600, height: 0, format: 'png', title: '', path: '' })
// 合并后的「分类图」：只有一份主题清单，分类按钮 = 整类勾选/取消，单个主题也能点
// 分类图的时间范围：live24 / h1 / h6 / h12 / h48 / h72 / day / range
const categoryRange = ref('live24')
const categoryDate = ref('')
const categoryStart = ref('')
const categoryEnd = ref('')
const todayStr = new Date().toLocaleDateString('sv-SE')
const pad2 = (n: number): string => String(n).padStart(2, '0')
const stampOf = (d: Date): string => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}T${pad2(d.getHours())}:${pad2(d.getMinutes())}`
const categoryRanges = [
  { id: 'live24', label: '最新 24 小时' },
  { id: 'h1', label: '近 1 小时' },
  { id: 'h6', label: '近 6 小时' },
  { id: 'h12', label: '近 12 小时' },
  { id: 'h48', label: '近 48 小时' },
  { id: 'h72', label: '近 72 小时' },
  { id: 'day', label: '指定日期（整天）' },
  { id: 'range', label: '自定义起止' },
]
const categoryDates = computed(() => {
  const fromApi = options.value?.category_dates
  if (fromApi?.length) return fromApi
  // 后端没给清单时退化：从通用日期里取今天之前的日子
  return (options.value?.dates || []).filter(date => /^\d{4}-\d{2}-\d{2}$/.test(date) && date < todayStr)
})
const categoryRangeOptions = computed(() => categoryRanges.map(item => ({ value: item.id, label: item.label })))
const categoryDateOptions = computed(() => [
  { value: '', label: '请选择' },
  ...categoryDates.value.map(date => ({ value: date, label: `${date} 当天` })),
])
const metricSelectOptions = computed(() => (options.value?.metrics || []).map(item => ({
  value: item.id,
  label: item.short ? `${item.label} · ${item.short}` : item.label,
})))
const dateSelectOptions = computed(() => (options.value?.dates || []).map(date => ({ value: date, label: date })))
const stepSelectOptions = computed(() => (options.value?.steps || []).map(step => ({ value: step, label: `${step} 小时` })))
const categoryWindow = computed<{ date?: string; hours?: number; start?: string; end?: string }>(() => {
  const id = categoryRange.value
  if (id.startsWith('h')) return { hours: Number(id.slice(1)) }
  if (id === 'day') return categoryDate.value ? { date: categoryDate.value } : {}
  if (id === 'range') return { start: categoryStart.value, end: categoryEnd.value }
  return {}
})
const categoryError = computed(() => {
  if (categoryRange.value === 'day' && !categoryDate.value) return '请先选一天'
  if (categoryRange.value !== 'range') return ''
  if (!categoryStart.value || !categoryEnd.value) return '请选择开始和结束时间'
  const start = Date.parse(categoryStart.value)
  const end = Date.parse(categoryEnd.value)
  if (!Number.isFinite(start) || !Number.isFinite(end)) return '时间格式不正确'
  if (end <= start) return '结束时间要晚于开始时间'
  const hours = (end - start) / 3600000
  if (hours < 1) return '时间范围至少 1 小时'
  return hours > 720 ? '时间范围最多 30 天' : ''
})
const categoryWindowText = computed(() => {
  const win = categoryWindow.value
  if (win.hours) return `近 ${win.hours} 小时`
  if (win.date) return `${win.date} 当天`
  if (win.start && win.end) return `${win.start.replace('T', ' ')} → ${win.end.replace('T', ' ')}`
  return '最新 24 小时'
})
const categorySpanShort = computed(() => {
  const win = categoryWindow.value
  if (win.hours) return `${win.hours}小时`
  if (win.start && win.end) {
    const hours = (Date.parse(win.end) - Date.parse(win.start)) / 3600000
    return `${Number.isInteger(hours) ? hours : hours.toFixed(1)}小时`
  }
  return '24小时'
})
const categoryOutputName = computed(() => {
  const win = categoryWindow.value
  const cat = fullCategory.value || '自选'
  const compact = (text: string): string => `${text.slice(5, 7)}${text.slice(8, 10)}${text.slice(11, 13)}`
  if (win.hours) return `combined_${cat}_${win.hours}h.png`
  if (win.date) return `combined_${cat}_${win.date}.png`
  if (win.start && win.end) return `combined_${cat}_${compact(win.start)}-${compact(win.end)}.png`
  return `combined_${cat}.png`
})
const categoryTarget = computed(() => fullCategory.value
  ? `整个「${fullCategory.value}」（${selected.value.length} 个主题）`
  : `已选 ${selected.value.length} 个主题`)
const categoryHint = computed(() => {
  if (categoryError.value) return categoryError.value
  if (!selected.value.length) return '先在 02 里选一个分类，或勾几个主题。'
  if (fullCategory.value) {
    return categoryRange.value === 'live24'
      ? `将生成「${fullCategory.value}」最新 24 小时分类图，覆盖 combined_${fullCategory.value}.png。`
      : `将生成「${fullCategory.value}」${categoryWindowText.value} 的分类图，另存 ${categoryOutputName.value}，不动默认那张。`
  }
  return categoryRange.value === 'live24'
    ? `将用这 ${selected.value.length} 个主题生成最新 24 小时合成榜，另存 combined_自选.png。`
    : `将用这 ${selected.value.length} 个主题生成${categoryWindowText.value}的合成榜，另存 ${categoryOutputName.value}。`
})
const categoryOptions = computed(() => {
  const fromApi = options.value?.categories
  if (fromApi?.length) return fromApi
  // 后端没给分类清单时，退化为从主题自带分类归纳，保证分类图模式仍可用
  const counts = new Map<string, number>()
  for (const item of topics.value) {
    for (const cat of item.cats?.length ? item.cats : [item.cat || '未分类']) {
      const name = cat.trim() || '未分类'
      counts.set(name, (counts.get(name) || 0) + 1)
    }
  }
  return [...counts.entries()].map(([name, count]) => ({ name, count })).sort((a, b) => b.count - a.count)
})
const categoryGroups = computed(() => {
  const groups = new Map<string, string[]>()
  for (const item of topics.value) {
    const cats = item.cats?.length ? item.cats : [item.cat || '未分类']
    for (const raw of cats) {
      const name = raw.trim() || '未分类'
      const list = groups.get(name) || []
      if (!list.includes(item.name)) list.push(item.name)
      groups.set(name, list)
    }
  }
  const order = categoryOptions.value.map(item => item.name)
  const rank = (name: string): number => { const i = order.indexOf(name); return i < 0 ? 999 : i }
  return [...groups.keys()].sort((a, b) => rank(a) - rank(b)).map(name => ({ name, topics: groups.get(name) || [] }))
})
// 选中的正好是一个分类的全部主题时，按分类图命名（combined_分类.png），否则算自选组合
const fullCategory = computed(() => {
  if (!selected.value.length) return ''
  const picked = new Set(selected.value)
  for (const group of categoryGroups.value) {
    if (group.topics.length === picked.size && group.topics.every(name => picked.has(name))) return group.name
  }
  return ''
})
const isCategoryMode = computed(() => form.mode === 'category')
const filteredTopics = computed(() => topics.value.filter(item => !q.value || `${item.name} ${item.cat || ''} ${(item.cats || []).join(' ')}`.toLowerCase().includes(q.value.toLowerCase())))
const limit = computed(() => form.mode === 'curve' ? 8 : form.mode === 'category' ? Math.max(topics.value.length, 1) : 1)
const dateLimit = computed(() => form.mode === 'timeline' ? 14 : 92)
const dateError = computed(() => {
  if (isCategoryMode.value) return ''
  if (form.mode === 'timeline') return /^\d{4}-\d{2}-\d{2}$/.test(form.date) ? '' : '请选择有效的数据日期'
  if (!/^\d{4}-\d{2}-\d{2}$/.test(form.start_date) || !/^\d{4}-\d{2}-\d{2}$/.test(form.end_date)) return '请选择有效的开始和结束日期'
  const start = Date.parse(`${form.start_date}T00:00:00Z`)
  const end = Date.parse(`${form.end_date}T00:00:00Z`)
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return '结束日期不能早于开始日期'
  const days = Math.round((end - start) / 86400000) + 1
  return days <= dateLimit.value ? '' : `曲线模式最多 ${dateLimit.value} 天`
})
const ready = computed(() => {
  if (isCategoryMode.value) return selected.value.length > 0 && !categoryError.value && !rendering.value
  return selected.value.length > 0 && selected.value.length <= limit.value && form.width >= 640 && form.width <= 4096 && form.height >= 0 && form.height <= 4096 && !dateError.value
})
const payload = computed(() => ({
  mode: form.mode,
  topics: selected.value,
  metric: form.mode === 'timeline' ? 'd1' : form.mode === 'curve' ? 'value' : form.metric,
  ...(form.mode === 'timeline'
    ? { date: form.date, step: form.step }
    : { start_date: form.start_date, end_date: form.end_date }),
  width: form.width,
  height: form.height,
  format: form.format,
  title: form.title,
  path: form.path,
  colors: options.value?.colors || {},
  labels: options.value?.labels || {},
}))

async function loadOptions(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const data = await app.api.chartOptions()
    options.value = data
    topics.value = (data.topics || []) as StudioTopic[]
    const defaults = data.defaults || {}
    form.mode = (defaults.mode as ChartMode) || 'compare'
    form.metric = String(defaults.metric || 'd1')
    form.date = String(defaults.date || data.dates?.[data.dates.length - 1] || '')
    form.start_date = String(defaults.start_date || '')
    form.end_date = String(defaults.end_date || '')
    form.step = Number(defaults.step || 2)
    form.format = String(defaults.format || 'png')
    form.width = Number(defaults.width || 1600)
    form.height = Number(defaults.height || 0)
    form.title = String(defaults.title || '')
    const initial = Array.isArray(defaults.topics) ? defaults.topics.map(String) : Array.isArray(defaults.names) ? defaults.names.map(String) : []
    // 默认落在一个完整分类上（等于每天 0 点那张自动图）；没有分类时才退化为前几个主题
    selected.value = initial.length ? initial : (form.mode === 'category' && categoryGroups.value[0]
      ? [...categoryGroups.value[0].topics]
      : topics.value.slice(0, Math.min(6, limit.value)).map(item => item.name))
    // 自定义起止的默认值：最近 24 小时（整点对齐）
    const nowHour = new Date()
    nowHour.setMinutes(0, 0, 0)
    categoryEnd.value = stampOf(nowHour)
    categoryStart.value = stampOf(new Date(nowHour.getTime() - 24 * 3600000))
  } catch (reason) { error.value = reason instanceof Error ? reason.message : '出图选项加载失败' }
  finally { loading.value = false }
}
function modeChanged(): void {
  if (form.mode === 'timeline') {
    if (selected.value.length !== 1) selected.value = selected.value.slice(0, 1)
    form.metric = 'd1'
  } else if (form.mode === 'curve') form.metric = 'value'
  result.value = null
  combineResult.value = null
}
function groupSelected(name: string): boolean {
  const group = categoryGroups.value.find(item => item.name === name)
  return !!group?.topics.length && group.topics.every(topic => selected.value.includes(topic))
}
function groupPartial(name: string): boolean {
  const group = categoryGroups.value.find(item => item.name === name)
  return !!group?.topics.some(topic => selected.value.includes(topic)) && !groupSelected(name)
}
// 分类按钮 = 整类加入 / 整体移出；单个主题仍可单独勾
function pickCategoryGroup(name: string): void {
  const group = categoryGroups.value.find(item => item.name === name)
  if (!group) return
  selected.value = groupSelected(name) ? [] : [...group.topics]
  result.value = null
}
function toggle(name: string): void {
  if (selected.value.includes(name)) selected.value = selected.value.filter(item => item !== name)
  else if (isCategoryMode.value) selected.value = [...selected.value, name]
  else if (selected.value.length < limit.value) selected.value = [...selected.value, name]
  else ui.notify(`${form.mode === 'timeline' ? '分时模式只能选择 1 个主题' : `当前模式最多选择 ${limit.value} 个主题`}`, 'error')
}
async function render(): Promise<void> {
  if (!ready.value || rendering.value) return
  rendering.value = true
  error.value = ''
  try {
    const categoryBody = fullCategory.value ? { ...categoryWindow.value } : { ...categoryWindow.value, topics: [...selected.value] }
    const rendered = isCategoryMode.value
      ? await app.api.categoryChart(fullCategory.value, categoryBody)
      : await app.api.renderChart(payload.value)
    if (rendered.ok === false) throw new Error(String(rendered.error || rendered.msg || '出图失败'))
    result.value = rendered
    // 本机服务是旧代码时，hours/start/end 会被静默忽略、仍然出默认 24 小时那张。
    // 这种情况必须显眼地告诉用户，别让人拿着一张开错的图去发。
    const askedWindow = isCategoryMode.value && categoryRange.value !== 'live24'
    if (askedWindow && !rendered.window) {
      ui.notify('本机服务还是旧代码：这次出的仍是默认 24 小时。重启控制台（8899 那个 python server.py）后再试。', 'error')
    } else {
      ui.notify(isCategoryMode.value
        ? `已生成${categoryTarget.value}${categoryWindowText.value}的合成榜`
        : '图表已生成', 'success')
    }
    if (window.innerWidth <= 1200) await nextTick(() => preview.value?.scrollIntoView({ behavior: 'smooth', block: 'start' }))
  } catch (reason) { error.value = reason instanceof Error ? reason.message : '出图失败' }
  finally { rendering.value = false }
}
function outputUrl(data: { url?: string; file?: string } | null): string {
  if (!data) return ''
  if (data.url) return data.url
  return data.file ? `/file/${data.file.split('/').map(encodeURIComponent).join('/')}` : ''
}
function download(url: string, filename: string): void {
  if (!url) { ui.notify('原图不在可访问目录，请下载预览', 'error'); return }
  const link = document.createElement('a')
  link.href = url
  link.download = filename || 'chart.png'
  link.target = '_blank'
  link.rel = 'noopener'
  link.click()
}
async function copyPath(): Promise<void> {
  if (!result.value?.path) return
  try { await navigator.clipboard.writeText(result.value.path); ui.notify('保存路径已复制', 'success') }
  catch { ui.notify('浏览器不允许复制，请手动选择路径', 'error') }
}
async function combine(): Promise<void> {
  if (!selected.value.length || combining.value) return
  combining.value = true
  try {
    combineResult.value = await app.api.combineCharts(selected.value)
    ui.notify(`已合成 ${combineResult.value?.count || selected.value.length} 个主题的图表`, 'success')
  } catch (reason) { ui.notify(reason instanceof Error ? reason.message : '合成失败', 'error') }
  finally { combining.value = false }
}
onMounted(loadOptions)
</script>

<template>
  <section>
    <div class="page-heading"><div><div class="eyebrow">图表生成</div><h2>出图工作台</h2></div><span class="status-pill" :class="{ warn: !app.isLocal }"><AppIcon name="database" :size="13" />{{ app.isLocal ? '本机渲染就绪' : '需连接本机服务' }}</span></div>
    <div v-if="error" class="notice error" style="margin-bottom: 15px"><AppIcon name="info" :size="17" />{{ error }}</div>
    <div v-if="loading" class="skeleton" style="height: 430px; border-radius: 8px" />
    <div v-else-if="options" class="studio-grid">
      <div class="studio-form">
        <section class="card studio-section"><div class="card-head"><div><h3>01 · 图表类型</h3><p>决定数据组织方式和主题数量上限</p></div></div><div class="mode-grid card-body">
          <button v-for="mode in options.modes" :key="mode.id" :class="['mode-card', { active: form.mode === mode.id }]" @click="form.mode = mode.id; modeChanged()"><span class="mode-icon"><AppIcon :name="mode.id === 'category' ? 'file' : mode.id === 'curve' ? 'trend' : 'clock'" :size="23" /></span><b>{{ mode.label }}</b><small>{{ mode.desc }}</small><em>{{ mode.id === 'category' ? '整类 / 单个 · 时间窗口' : mode.id === 'curve' ? '最多 8 个 · 92 天' : '恰好 1 个 · 14 天' }}</em></button>
        </div></section>

        <section v-if="isCategoryMode" class="card studio-section"><div class="card-head"><div><h3>02 · 选分类或主题 + 时间</h3><p>{{ categoryTarget }} · {{ categoryWindowText }} · 榜单前 20 名</p></div><button class="button ghost small" @click="selected = []; q = ''">清空</button></div><div class="card-body">
          <div class="category-time">
            <label class="field"><span>时间范围</span><SelectMenu v-model="categoryRange" class="select" aria-label="时间范围" :options="categoryRangeOptions" @change="result = null" /></label>
            <label v-if="categoryRange === 'day'" class="field"><span>日期</span><SelectMenu v-model="categoryDate" class="select" aria-label="日期" :options="categoryDateOptions" @change="result = null" /></label>
            <template v-if="categoryRange === 'range'"><label class="field"><span>开始</span><input v-model="categoryStart" type="datetime-local" class="input" @change="result = null" /></label><label class="field"><span>结束</span><input v-model="categoryEnd" type="datetime-local" class="input" @change="result = null" /></label></template>
          </div>
          <p v-if="categoryError" class="category-error">{{ categoryError }}</p>
          <div class="category-quick"><button v-for="group in categoryGroups" :key="group.name" :class="{ selected: groupSelected(group.name), partial: groupPartial(group.name) }" @click="pickCategoryGroup(group.name)"><span><b>{{ group.name }}</b><small>{{ group.topics.length }} 个主题</small></span><AppIcon v-if="groupSelected(group.name)" name="check" :size="15" /><em v-else-if="groupPartial(group.name)">部分</em></button></div>
          <div class="search-field studio-search"><AppIcon name="search" :size="17" /><input v-model="q" class="input" placeholder="搜索主题或分类" /></div>
          <div class="topic-picker"><button v-for="item in filteredTopics" :key="item.name" :class="{ selected: selected.includes(item.name) }" @click="toggle(item.name)"><span><b>{{ item.name }}</b><small>{{ item.cat || item.cats?.join(' / ') || '未分类' }} · {{ item.platforms?.join(' + ') || '监控主题' }}</small></span><AppIcon v-if="selected.includes(item.name)" name="check" :size="16" /></button></div>
          <EmptyState v-if="!filteredTopics.length" compact title="没有匹配的主题" description="清空搜索词，或先在监控名单里添加主题。" />
          <div class="selected-strip"><span>当前选择</span><b v-for="name in visibleSelected" :key="name">{{ name }}<button :aria-label="`移除 ${name}`" @click="toggle(name)">×</button></b><button v-if="selected.length > 12" class="selected-more" @click="showAllSelected = !showAllSelected">{{ showAllSelected ? '收起' : `展开另 ${selected.length - 12} 个` }}</button><em v-if="!selected.length">尚未选择</em></div>
          <p class="category-hint">只有一份主题清单：点上面的分类 = 整类加入 / 移出，点单个主题 = 只加减它。选中的正好是一整类时按 combined_分类.png 命名，混选则叫 combined_自选.png；图上固定按窗口增量排前 20。</p>
        </div></section>

        <section v-else class="card studio-section"><div class="card-head"><div><h3>02 · 选择主题</h3><p>已选 {{ selected.length }} / {{ limit }}</p></div><button class="button ghost small" @click="selected = []; q = ''">清空</button></div><div class="card-body">
          <div class="search-field studio-search"><AppIcon name="search" :size="17" /><input v-model="q" class="input" placeholder="搜索主题或分类" /></div>
          <div class="topic-picker"><button v-for="item in filteredTopics" :key="item.name" :class="{ selected: selected.includes(item.name) }" @click="toggle(item.name)"><span><b>{{ item.name }}</b><small>{{ item.cat || item.cats?.join(' / ') || '未分类' }} · {{ item.platforms?.join(' + ') || '监控主题' }}</small></span><AppIcon v-if="selected.includes(item.name)" name="check" :size="16" /></button></div>
          <div class="selected-strip"><span>当前选择</span><b v-for="name in selected" :key="name">{{ name }}<button :aria-label="`移除 ${name}`" @click="toggle(name)">×</button></b><em v-if="!selected.length">尚未选择</em></div>
        </div></section>

        <section v-if="isCategoryMode" class="card studio-section"><div class="card-head"><div><h3>03 · 版式</h3><p>版式固定，时间范围在 02 里选</p></div></div><div class="card-body"><div class="category-meta">
          <div><span>范围</span><b>{{ categoryTarget }}</b></div><div><span>列口径</span><b>总播放/参与人数 · {{ categorySpanShort }}增量 · 总浏览/讨论量（讨论量覆盖不足时退回笔记数）· {{ categorySpanShort }}增量</b></div><div><span>环比</span><b>{{ categorySpanShort === '24小时' ? '与昨天同口径（±%）' : '上一个等长时间段（±%）' }}</b></div><div><span>排序</span><b>抖音 {{ categoryWindowText }} 增量降序</b></div><div><span>输出</span><b>PNG · 宽度自适应 · {{ categoryOutputName }}</b></div>
        </div></div></section>

        <section v-else class="card studio-section"><div class="card-head"><div><h3>03 · 指标与样式</h3><p>分时固定为 d1，曲线固定为总量</p></div></div><div class="card-body">
          <div class="form-grid"><label class="field"><span>指标</span><SelectMenu v-model="form.metric" class="select" aria-label="指标" :disabled="form.mode !== 'compare'" :options="metricSelectOptions" /></label>
            <label class="field"><span>标题</span><input v-model="form.title" class="input" placeholder="留空自动生成" /></label>
            <template v-if="form.mode === 'timeline'"><label class="field"><span>数据日期</span><SelectMenu v-model="form.date" class="select" aria-label="数据日期" :options="dateSelectOptions" /></label><label class="field"><span>步长（小时）</span><SelectMenu v-model="form.step" class="select" aria-label="步长" :options="stepSelectOptions" /></label></template>
            <template v-else><label class="field"><span>开始日期</span><input v-model="form.start_date" type="date" class="input" /></label><label class="field"><span>结束日期</span><input v-model="form.end_date" type="date" class="input" /></label></template>
            <details class="style-advanced"><summary>高级样式与保存路径</summary><div class="form-grid"><label class="field"><span>宽度</span><input v-model.number="form.width" type="number" min="640" max="4096" class="input" /></label><label class="field"><span>高度（0 为自适应）</span><input v-model.number="form.height" type="number" min="0" max="4096" class="input" /></label>
            <label class="field"><span>自定义保存路径（可选）</span><input v-model="form.path" class="input" placeholder="charts/我的图表.png" /></label></div></details>
          </div>
        </div></section>
        <div class="render-bar"><p><AppIcon name="info" :size="16" />{{ isCategoryMode ? categoryHint : (dateError || `宽度 640–4096，高度 0–4096；${dateLimit} 天以内。`) }}</p><button class="button primary" :disabled="!ready || rendering || !app.isLocal" @click="render"><AppIcon name="image" :size="17" />{{ rendering ? '正在渲染…' : isCategoryMode ? '生成合成图' : '生成图表' }}</button></div>
      </div>

      <aside ref="preview" class="studio-preview card">
        <div class="card-head"><div><h3>预览与交付</h3><p>生成后可直接下载或打开原图</p></div><AppIcon name="image" :size="19" /></div>
        <div class="preview-stage"><img v-if="result?.preview" :src="result.preview" alt="生成的趋势图预览" /><EmptyState v-else title="等待生成" description="在左侧完成设置，点击“生成图表”。" /></div>
        <div v-if="result" class="result-meta"><div><span>尺寸</span><b>{{ result.width }} × {{ result.height }}</b></div><div><span>格式</span><b>{{ result.format?.toUpperCase() }}</b></div><div><span>文件大小</span><b>{{ ((result.bytes || 0) / 1024).toFixed(0) }} KB</b></div><div><span>渲染耗时</span><b>{{ result.elapsed_ms }} ms</b></div><p class="mono">{{ result.path }}<button class="button ghost small copy-path" @click="copyPath">复制路径</button></p><div class="preview-actions"><a v-if="outputUrl(result)" class="button primary" :href="outputUrl(result)" target="_blank" rel="noopener">打开原图</a><button class="button primary" @click="download(result.url || result.preview || '', result.filename || `${result.title || 'chart'}.${result.format || 'png'}`)">下载{{ result.url ? '原图' : '预览' }}</button></div></div>
        <div v-else class="preview-tips"><b>发布前检查</b><p>{{ isCategoryMode ? (categoryRange === 'live24' ? `「最新 24 小时」会直接覆盖项目根目录的 ${categoryOutputName}，排版与每天 0 点自动出图一致；换成别的时间范围就另存，不动默认那张。` : `这次是 ${categoryWindowText} 的窗口：图上标题、列名、页脚排序说明都会跟着窗口长度变，另存 ${categoryOutputName}。`) : '确认标题、指标、日期与主题数量。图表仅使用已采集数据，不会临时访问平台。' }}</p></div>
        <div v-if="!isCategoryMode" class="combine-box"><div><b>多图合成</b><small>将当前选择合成一张长图，最多处理前 20 个有数据的主题。</small></div><button class="button soft" :disabled="!selected.length || combining || !app.isLocal" @click="combine">{{ combining ? '合成中…' : '合成图表' }}</button></div>
        <div v-if="combineResult" class="notice success"><AppIcon name="check" :size="16" /><div>已生成 {{ combineResult.file }}<a :href="outputUrl(combineResult)" target="_blank" rel="noopener" style="display: block; margin-top: 4px; font-weight: 700">打开合成图</a></div></div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.studio-grid { display: grid; grid-template-columns: minmax(0, 1fr) 320px; gap: 12px; align-items: start; }
.studio-form { display: flex; flex-direction: column; gap: 10px; }
.studio-section .card-body { padding-top: 0; }
.mode-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; }
.mode-card { display: flex; flex-direction: column; align-items: flex-start; gap: 5px; padding: 10px; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); text-align: left; }
.mode-card.active { border-color: var(--deep); background: #f8faff; box-shadow: none; }
.mode-card .mode-icon { width: 28px; height: 28px; display: grid; place-items: center; border-radius: 6px; background: var(--surface-soft); color: var(--deep); }
.mode-card b { font-size: 12px; }.mode-card small { color: var(--muted); font-size: 9px; line-height: 1.5; }.mode-card em { color: var(--faint); font-size: 8px; font-style: normal; margin-top: auto; }
.studio-search { margin-bottom: 8px; }
.category-quick { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; margin-bottom: 10px; }
.category-quick button { min-height: 44px; display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 7px 9px; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); text-align: left; }
.category-quick button.selected { border-color: #a7c2b4; background: var(--teal-soft); }
.category-quick button.partial { border-color: #e3cfa4; background: #fdf8ee; }
.category-quick button > span { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.category-quick b { font-size: 11px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.category-quick small { color: var(--muted); font-size: 8px; }
.category-quick em { color: #8e652a; font-size: 8px; font-style: normal; }
.category-time { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin-bottom: 10px; }
.category-time > .field:first-child { grid-column: 1 / -1; }
.category-time > .field:nth-child(2):last-child { grid-column: 1 / -1; }
.category-error { margin: 0 0 8px; color: #c2410c; font-size: 10px; }
.topic-picker { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; max-height: 312px; overflow-y: auto; overscroll-behavior: contain; }
.topic-picker button { min-height: 46px; display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 7px 9px; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); text-align: left; }
.topic-picker button.selected { border-color: #a7c2b4; background: var(--teal-soft); }
.topic-picker button > span { display: flex; flex-direction: column; gap: 4px; min-width: 0; }.topic-picker b { font-size: 11px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }.topic-picker small { color: var(--muted); font-size: 8px; }
.selected-strip { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--line); font-size: 9px; color: var(--muted); }
.category-hint { margin-top: 10px; color: var(--muted); font-size: 9px; line-height: 1.7; }
.category-meta { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.category-meta span { display: block; color: var(--muted); font-size: 9px; margin-bottom: 4px; }
.category-meta b { font-size: 11px; line-height: 1.6; }
.selected-strip b { display: inline-flex; align-items: center; gap: 2px; padding: 0 4px 0 7px; border-radius: 7px; background: var(--amber-soft); color: #8e652a; font-weight: 600; }.selected-strip button { display: grid; place-items: center; flex: 0 0 28px; width: 28px; height: 28px; border: 0; padding: 0; background: transparent; color: inherit; font-size: 16px; line-height: 1; }
.selected-strip .selected-more { display: inline-flex; align-items: center; flex: 0 0 auto; width: auto; height: 22px; padding: 0 7px; border: 1px dashed var(--line-strong); border-radius: 11px; background: transparent; color: var(--muted); font-size: 9px; }
.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.style-advanced { grid-column: 1 / -1; margin-top: 3px; }
.style-advanced summary { width: fit-content; cursor: pointer; color: var(--muted); font-size: 10px; padding: 5px 0; }
.style-advanced[open] { padding: 12px; border: 1px solid var(--line); border-radius: 8px; background: #f9fafb; }
.style-advanced[open] summary { margin-bottom: 12px; color: var(--ink); font-weight: 600; }
.render-bar { display: flex; align-items: center; justify-content: space-between; gap: 15px; padding: 5px 3px; }.render-bar p { display: flex; align-items: center; gap: 7px; color: var(--muted); font-size: 10px; }
.studio-preview { position: sticky; top: 64px; overflow: hidden; scroll-margin-top: 62px; }
.preview-stage { min-height: 200px; margin: 0 12px; border: 1px dashed var(--line-strong); border-radius: 6px; background: #f9fafb; display: flex; align-items: center; justify-content: center; overflow: hidden; }.preview-stage img { display: block; width: 100%; height: auto; max-height: 430px; object-fit: contain; }
.result-meta { display: grid; grid-template-columns: 1fr 1fr; gap: 11px; padding: 17px 20px; }.result-meta span { display: block; color: var(--muted); font-size: 9px; margin-bottom: 4px; }.result-meta b { font-size: 11px; }.result-meta p { grid-column: 1 / -1; color: var(--muted); font-size: 8px; word-break: break-all; display: flex; align-items: center; gap: 8px; }.copy-path { flex: none; min-height: 27px; font-size: 9px; }.preview-actions { grid-column: 1 / -1; display: flex; gap: 7px; }.preview-actions .button { flex: 1; }
.preview-tips { padding: 18px 20px; color: var(--muted); font-size: 10px; line-height: 1.8; }.preview-tips b { color: var(--ink); }
.combine-box { padding: 17px 20px; border-top: 1px solid var(--line); background: #f9fafb; }.combine-box b { display: block; font-size: 12px; margin-bottom: 5px; }.combine-box small { display: block; color: var(--muted); font-size: 9px; line-height: 1.7; margin-bottom: 11px; }
.studio-preview > .notice { margin: 14px; }
@media (max-width: 1200px) { .studio-grid { grid-template-columns: 1fr; }.studio-preview { position: static; }.mode-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 620px) { .mode-grid { grid-template-columns: 1fr; }.mode-card { display: grid; grid-template-columns: 38px 1fr; gap: 5px 10px; }.mode-card small { grid-column: 2; }.mode-card em { grid-column: 2; }.topic-picker { grid-template-columns: 1fr; }.category-quick { grid-template-columns: 1fr 1fr; }.category-time { grid-template-columns: 1fr; }.category-meta { grid-template-columns: 1fr; }.form-grid { grid-template-columns: 1fr; }.render-bar { align-items: stretch; flex-direction: column; }.render-bar .button { width: 100%; } }
</style>
