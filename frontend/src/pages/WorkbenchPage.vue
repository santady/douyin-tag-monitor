<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useRoute, useRouter } from 'vue-router'
import {
  alignPointsToTimestamps, compactNumber, csvCell, downloadText, formatDateTime, formatNumber,
  hourlyBuckets, hourSlotTs, snapshotDeltas,
} from '@/domain'
import type { ChartSeries, DiscussPoint, Platform, Snapshot } from '@/types'
import { useAppStore } from '@/stores/app'
import { useUiStore } from '@/stores/ui'
import AppIcon from '@/components/AppIcon.vue'
import EmptyState from '@/components/EmptyState.vue'
import MetricDelta from '@/components/MetricDelta.vue'
import PlatformTabs from '@/components/PlatformTabs.vue'
import SelectMenu from '@/components/SelectMenu.vue'
import TrendChart from '@/components/TrendChart.vue'

const app = useAppStore()
const state = storeToRefs(app)
const ui = useUiStore()
const route = useRoute()
const router = useRouter()
// 对照日：可多选，存偏移天数（1 = 昨天 … 7 = 七天前）；空数组表示不叠加。
// 2026-12-11 用户要求「更多对照」和「对比昨天」不互斥，多条线可以共存。
const compareDays = ref<number[]>([])
const crossOverlay = ref(false)
const rangeFrom = ref('')
const rangeTo = ref('')
const chartType = ref<'line' | 'bar'>('bar')
// 小红书三个口径：浏览量 value、笔记数 posts（官方字段 discuss_num）、讨论量 discuss（App 讨论）；
// 另有三类派生指标：人均播放/内容密度/互动强度，以及日增衰减率、平台剪刀差
type TrendMetric = 'value' | 'users' | 'discuss' | 'posts'
  | 'efficiency' | 'density' | 'engagement' | 'decay' | 'scissor'
const trendMetric = ref<TrendMetric>('value')
const chart = ref<InstanceType<typeof TrendChart> | null>(null)
// 多主题同图：当前主题之外最多再叠 3 个同平台主题
const extraTopicIds = ref<string[]>([])
// 指数化：每条线除以自身窗口峰值 ×100，解决量级差太大的对比
const normalize = ref(false)
// 开播日对齐：横轴以开播日为 0 点
const d0Mode = ref(false)
const premiereAt = ref('')
// 叠加当前主题的次指标（抖音参与人数 / 小红书笔记数）到右侧次轴
const secondaryOverlay = ref(false)
// 聚焦某条线（点图例切换），其余线淡出
const focusId = ref<string | null>(null)
const chartHeight = ref(400)
let chartViewport: MediaQueryList | null = null
function syncChartHeight(matches: boolean): void {
  chartHeight.value = matches ? 540 : 400
}
function onChartViewportChange(event: MediaQueryListEvent): void {
  syncChartHeight(event.matches)
}
onMounted(() => {
  if (typeof window.matchMedia !== 'function') return
  chartViewport = window.matchMedia('(max-width: 520px)')
  syncChartHeight(chartViewport.matches)
  chartViewport.addEventListener('change', onChartViewportChange)
})
onBeforeUnmount(() => chartViewport?.removeEventListener('change', onChartViewportChange))
let ensureVersion = 0
const DAY_SECONDS = 86400
const ALL_HISTORY_DAYS = 36500
const SAME_CLOCK_TOLERANCE = 30 * 60
// 主线红；对照主题紫；跨平台虚线琥珀；对照日可多条，按「越近越靠前」分配色板（昨天=蓝，2026-12-11 用户定）
const colors = {
  main: '#d92d20',
  compare: '#7f56d9',
  cross: '#c98628',
  dayLine: ['#2563eb', '#0e9384', '#dd6b20', '#d4449a', '#475467', '#0ba5ec', '#b54708'],
}
const spanOptions = [
  { days: 1 / 24, label: '1 小时' },
  { days: 6 / 24, label: '6 小时' },
  { days: 12 / 24, label: '12 小时' },
  { days: 1, label: '24 小时' },
  { days: 3, label: '3 天' },
  { days: 7, label: '7 天' },
  { days: 14, label: '14 天' },
  { days: 30, label: '30 天' },
]
const barStepOptions = [
  { hours: 1, label: '1 小时' },
  { hours: 3, label: '3 小时' },
  { hours: 6, label: '6 小时' },
  { hours: 12, label: '12 小时' },
  { hours: 24, label: '1 个自然日' },
]
const barStepHours = ref(1)
const spanSelectOptions = computed(() => spanOptions.map(option => ({ value: option.days, label: option.label })))
const barStepSelectOptions = computed(() => barStepOptions.map(option => ({ value: option.hours, label: option.label })))
const topicJumpOptions = computed(() => app.currentRows.map(row => ({ value: row.id, label: row.name })))
const compareSelectOptions = computed(() => [
  { value: '', label: '不选择' },
  ...app.currentRows.filter(row => row.id !== topic.value?.id).map(row => ({ value: row.id, label: row.name })),
])
const barAggregate = computed<'sum' | 'last'>(() => state.trendMode.value === 'delta' ? 'sum' : 'last')
const mainDeltaLabel = computed(() => chartType.value === 'bar' && barStepHours.value > 1
  ? (barStepHours.value === 24 ? '自然日增量' : `每${barStepHours.value}小时增量`)
  : '小时增量')

const rangeBounds = computed(() => {
  if (!rangeFrom.value || !rangeTo.value) return null
  const from = new Date(`${rangeFrom.value}T00:00:00`).getTime() / 1000
  const to = new Date(`${rangeTo.value}T00:00:00`).getTime() / 1000 + 86400 - 1
  return Number.isFinite(from) && Number.isFinite(to) && to >= from && to - from <= 92 * 86400
    ? { from, to }
    : null
})
const rangeError = computed(() => rangeFrom.value || rangeTo.value
  ? !rangeBounds.value ? '请选择有效日期，结束不早于开始，最多 92 天' : ''
  : '')
// 选 7 天及以上（含自定义日期跨度 ≥7 天）时，每柱默认按一个自然日聚合；改时间跨度会重新套用默认值
function defaultBarStepHours(): number {
  const days = rangeBounds.value ? (rangeBounds.value.to - rangeBounds.value.from + 1) / DAY_SECONDS : state.rangeDays.value
  return days >= 7 ? 24 : 1
}
watch([() => state.rangeDays.value, () => rangeBounds.value?.from, () => rangeBounds.value?.to], () => {
  barStepHours.value = defaultBarStepHours()
}, { immediate: true })
const historyOptions = computed(() => {
  const maxOffset = compareDays.value.length ? Math.max(...compareDays.value) : 0
  const extraDay = maxOffset * DAY_SECONDS
  if (rangeBounds.value) {
    return {
      from: rangeBounds.value.from - extraDay - (maxOffset ? 3600 : 0),
      to: rangeBounds.value.to,
    }
  }
  const latest = latestMainTs.value
  if (maxOffset && latest != null) {
    // 对照日：横轴从今天 0 点起，对照组曲线也要覆盖同一段钟点（多留一小时给增量首点）
    return { from: startOfDayTs(latest) - extraDay - 3600, to: latest }
  }
  return { days: Math.max(state.rangeDays.value + maxOffset, 1 / 24) }
})
const spanHours = computed(() => Math.max(state.rangeDays.value, 1 / 24) * 24)
type TimedValue = { ts: number; value: number }
function nearestTimed(points: readonly TimedValue[], target: number, tolerance = SAME_CLOCK_TOLERANCE): TimedValue | null {
  if (!points.length || !Number.isFinite(target)) return null
  let low = 0
  let high = points.length - 1
  while (low <= high) {
    const middle = Math.floor((low + high) / 2)
    if (points[middle].ts < target) low = middle + 1
    else high = middle - 1
  }
  const candidates = [points[low], points[low - 1]].filter((point): point is TimedValue => !!point)
  let nearest: TimedValue | null = null
  let distance = Infinity
  for (const point of candidates) {
    const nextDistance = Math.abs(point.ts - target)
    if (nextDistance < distance) {
      nearest = point
      distance = nextDistance
    }
  }
  return nearest && distance <= tolerance ? nearest : null
}
function alignToTimeline(
  points: readonly TimedValue[],
  reference: readonly { ts: number }[],
  offset = 0,
  tolerance = SAME_CLOCK_TOLERANCE,
): TimedValue[] {
  if (!points.length || !reference.length) return []
  const sorted = [...points].sort((a, b) => a.ts - b.ts)
  return reference.flatMap(point => {
    const candidate = nearestTimed(sorted, point.ts + offset, tolerance)
    return candidate ? [{ ts: point.ts, value: candidate.value }] : []
  })
}

const topic = computed(() => {
  if (route.params.id) return state.currentRows.value.find(row => row.id === String(route.params.id)) ?? null
  return state.selectedTopic.value ?? state.currentRows.value[0] ?? null
})
const compareTopic = computed(() => state.currentRows.value.find(row => row.id === state.compareId.value) ?? null)
const trendMetricOptions = computed<{ value: TrendMetric; label: string }[]>(() => {
  const current = topic.value
  if (!current) return []
  const base: { value: TrendMetric; label: string }[] = current.platform === 'dy'
    ? [{ value: 'value', label: '播放量' }, { value: 'users', label: '参与人数' }]
    : [{ value: 'value', label: '浏览量' }, { value: 'posts', label: '笔记数' }, { value: 'discuss', label: '讨论量' }]
  const derived: { value: TrendMetric; label: string }[] = current.platform === 'dy'
    ? [{ value: 'efficiency', label: '人均播放' }]
    : [{ value: 'density', label: '内容密度' }, { value: 'engagement', label: '互动强度' }]
  const extra: { value: TrendMetric; label: string }[] = [{ value: 'decay', label: '日增衰减率' }]
  if (sameNameCross.value) extra.push({ value: 'scissor', label: '平台剪刀差' })
  return [...base, ...derived, ...extra]
})
const derivedMetrics: TrendMetric[] = ['efficiency', 'density', 'engagement', 'decay', 'scissor']
function isDerivedMetric(metric: TrendMetric): boolean {
  return derivedMetrics.includes(metric)
}
/** 派生指标是比值/比率，只按总量口径算；切过去时把对照日清掉，避免口径混着看 */
watch(trendMetric, (metric) => {
  if (!isDerivedMetric(metric)) return
  compareDays.value = []
  crossOverlay.value = false
  if (state.trendMode.value !== 'total') state.trendMode.value = 'total'
})
/** 窗口内的总量序列（不走增量口径），比值指标用 */
function totalTimeline(field: 'value' | 'secondary'): TimedValue[] {
  return windowPoints(raw.value).flatMap((point) => {
    const value = field === 'value' ? point.value : point.secondary
    return value == null || !Number.isFinite(value) ? [] : [{ ts: point.ts, value }]
  })
}
function ratioOf(numerator: TimedValue[], denominator: TimedValue[], factor = 1): TimedValue[] {
  const map = new Map(denominator.map((point) => [point.ts, point.value]))
  return numerator.flatMap((point) => {
    const base = map.get(point.ts)
    return base && base !== 0 ? [{ ts: point.ts, value: point.value / base * factor }] : []
  })
}
/** 每自然日的净增，再算环比；横轴落在当天 0 点 */
const decayPoints = computed<TimedValue[]>(() => {
  const points = [...raw.value].sort((a, b) => a.ts - b.ts)
  if (points.length < 3) return []
  const byDay = new Map<number, { first: number; last: number }>()
  for (const point of points) {
    const day = startOfDayTs(point.ts)
    const entry = byDay.get(day)
    if (entry) entry.last = point.value
    else byDay.set(day, { first: point.value, last: point.value })
  }
  const days = [...byDay.entries()].sort((a, b) => a[0] - b[0])
  const deltas = days.map(([day, entry]) => ({ day, delta: entry.last - entry.first }))
  const out: TimedValue[] = []
  for (let index = 1; index < deltas.length; index += 1) {
    const previous = deltas[index - 1].delta
    if (previous > 0) out.push({ ts: deltas[index].day, value: (deltas[index].delta / previous - 1) * 100 })
  }
  return out
})
/** 平台剪刀差：同一主题在两个平台的小时增量之比 */
const scissorPoints = computed<TimedValue[]>(() => {
  const cross = sameNameCross.value
  if (!cross) return []
  const otherHistory = state.data.value[cross.platform]?.history[cross.id]
  if (!otherHistory?.length) return []
  const mainDelta = snapshotDeltas(windowPoints(hourlyBuckets<Snapshot>(raw.value), true))
  const otherDelta = snapshotDeltas(windowPoints(hourlyBuckets<Snapshot>(otherHistory), true))
  return mainDelta.flatMap((point) => {
    const other = nearestTimed(otherDelta, point.ts)
    return other && other.value > 0 ? [{ ts: point.ts, value: point.value / other.value }] : []
  })
})
const trendMetricLabel = computed(() => trendMetricOptions.value.find(option => option.value === trendMetric.value)?.label ?? (state.platform.value === 'dy' ? '播放量' : '浏览量'))
// 平台只在标题里标一次（用户 2026-12-12 定），图例只留「主题 · 日期」
const platformLabel = computed(() => ((topic.value?.platform ?? state.platform.value) === 'xhs' ? '小红书' : '抖音'))
// 图上的口径说明：默认按小时看，直接标明「分时趋势」；柱状按自然日聚合时就不是分时了
// 平台和指标连写（「抖音播放量」），中间不加点（用户 2026-12-12 定）
const axisLabelText = computed(() => {
  const base = chartType.value === 'bar' && barStepHours.value === 24
    ? `${platformLabel.value}${trendMetricLabel.value}`
    : `${platformLabel.value}${trendMetricLabel.value} · 分时趋势`
  return normalize.value ? `${base} · 指数(100%)` : base
})
watch(() => topic.value?.platform, () => {
  if (!trendMetricOptions.value.some(option => option.value === trendMetric.value)) trendMetric.value = 'value'
})
const mainSeriesName = computed(() => {
  if (isDerivedMetric(trendMetric.value)) return trendMetricLabel.value
  if (trendMetric.value === 'value') {
    return state.trendMode.value === 'delta' ? mainDeltaLabel.value : topic.value?.name ?? ''
  }
  return state.trendMode.value === 'delta' ? `${trendMetricLabel.value} · ${mainDeltaLabel.value}` : trendMetricLabel.value
})
const sameNameCross = computed(() => {
  const current = topic.value
  if (!current) return null
  const side: Platform = current.platform === 'dy' ? 'xhs' : 'dy'
  return state.data.value[side]?.rows.find(row => row.name.trim() === current.name.trim()) ?? null
})
const raw = computed<Snapshot[]>(() => topic.value ? state.currentData.value?.history[topic.value.id] ?? [] : [])
const latestMainTs = computed(() => raw.value.length ? raw.value[raw.value.length - 1].ts : null)
// 本地自然日 0 点（秒）。「对比昨天」要按钟点对齐，横轴就得从 0 点起，
// 不然 24 小时滚动窗口会跨两天，今天的曲线一半是昨天、昨日同期又成了前天。
function startOfDayTs(ts: number): number {
  const date = new Date(ts * 1000)
  date.setHours(0, 0, 0, 0)
  return Math.floor(date.getTime() / 1000)
}
const chartWindow = computed(() => {
  if (rangeBounds.value) return rangeBounds.value
  const latest = latestMainTs.value
  if (latest == null) return null
  if (compareDays.value.length) {
    // 对照日：横轴固定为当天 0 点 → 24 点整轴，今天画到当前、对照日画满一天
    const from = startOfDayTs(latest)
    return { from, to: from + DAY_SECONDS }
  }
  return { from: latest - spanHours.value * 3600, to: latest }
})
// 「更多对照」里的快捷日期：最近 7 天（昨天 → 七天前），可多选叠加
const compareDayOptions = computed(() => {
  const latest = latestMainTs.value ?? Math.floor(Date.now() / 1000)
  const today = startOfDayTs(latest)
  return Array.from({ length: 7 }, (_, index) => {
    const offset = index + 1
    const ts = today - offset * DAY_SECONDS
    return { offset, label: formatDateTime(ts).slice(5, 10) }
  })
})
// 点一次加一条线，再点取消；和「对比昨天」共用同一份多选状态
function toggleCompareDay(offset: number): void {
  compareDays.value = compareDays.value.includes(offset)
    ? compareDays.value.filter(item => item !== offset)
    : [...compareDays.value, offset]
}
function windowPoints<T extends { ts: number }>(points: readonly T[] | undefined, includePrecursor = false): T[] {
  const bounds = chartWindow.value
  if (!bounds || !points?.length) return []
  const sorted = [...points].sort((a, b) => a.ts - b.ts)
  const within = sorted.filter(point => point.ts >= bounds.from && point.ts <= bounds.to)
  if (!includePrecursor || !within.length || within[0].ts === bounds.from) return within
  const previous = sorted.filter(point => point.ts < bounds.from)
  return previous.length ? [previous[previous.length - 1], ...within] : within
}
// 对比整天轴时，0 点档的增量是「昨天 23 点→24 点」，不属于当天：
// 曲线从 1 点起画（增量点统一记在时段右端，1 点档才是当天 0→1 点的增量，用户 2026-12-12 定）
const deltaFloorTs = computed<number | null>(() => {
  if (state.trendMode.value !== 'delta' || !compareDays.value.length || rangeBounds.value) return null
  const latest = latestMainTs.value
  return latest == null ? null : startOfDayTs(latest) + 3600
})
function clipDeltaFloor(points: TimedValue[]): TimedValue[] {
  const floor = deltaFloorTs.value
  return floor == null ? points : points.filter(point => point.ts >= floor)
}
// 增量统一记在较晚时刻：ts=H 的点 = (上一样本 → H] 的增量，和柱状/自然日分桶同一套口径；
// 端点缺值（如参与人数为空）的样本对整对跳过，不跨缺值硬算
function deltaTimeline(points: readonly { ts: number; value: number | null }[]): TimedValue[] {
  return points.slice(1).flatMap((point, index) => {
    const previous = points[index]
    if (point.value == null || previous.value == null || !Number.isFinite(point.value) || !Number.isFinite(previous.value)) return []
    return [{ ts: point.ts, value: point.value - previous.value }]
  })
}
function trendTimeline(history: readonly Snapshot[] | undefined): TimedValue[] {
  const mode = state.trendMode.value
  const chain = mode === 'delta' ? hourlyBuckets<Snapshot>(history) : history ?? []
  const filtered = windowPoints(chain, mode === 'delta')
  return mode === 'delta'
    ? snapshotDeltas(filtered)
    : filtered.map(point => ({ ts: point.ts, value: point.value }))
}
const selectedHistory = computed(() => {
  const chain = state.trendMode.value === 'delta' ? hourlyBuckets<Snapshot>(raw.value) : raw.value
  return windowPoints(chain, state.trendMode.value === 'delta')
})
function snapshotMetricTimeline(
  history: readonly Snapshot[] | undefined,
  field: 'value' | 'secondary',
  windowed = true,
): TimedValue[] {
  const mode = state.trendMode.value
  const chain = mode === 'delta' ? hourlyBuckets<Snapshot>(history) : history ?? []
  const filtered = windowed ? windowPoints(chain, mode === 'delta') : chain
  const read = (point: Snapshot): number | null => field === 'value' ? point.value : point.secondary ?? null
  if (mode !== 'delta') {
    return filtered.flatMap(point => {
      const value = read(point)
      return value == null || !Number.isFinite(value) ? [] : [{ ts: point.ts, value }]
    })
  }
  return deltaTimeline(filtered.map(point => ({ ts: point.ts, value: read(point) })))
}
function discussMetricTimeline(points: readonly DiscussPoint[] | undefined, windowed = true): TimedValue[] {
  const mode = state.trendMode.value
  const raw = windowed ? windowPoints(points, mode === 'delta') : [...(points ?? [])].sort((a, b) => a.ts - b.ts)
  if (mode !== 'delta') return raw.map(point => ({ ts: point.ts, value: point.value }))
  return deltaTimeline(raw)
}
const mainPoints = computed<TimedValue[]>(() => {
  switch (trendMetric.value) {
    case 'discuss':
      return appDiscussTrend.value
    case 'efficiency':
      return ratioOf(totalTimeline('value'), totalTimeline('secondary'))
    case 'density':
      // 每千次浏览带来多少篇笔记，数值放大 1000 便于读
      return ratioOf(totalTimeline('secondary'), totalTimeline('value'), 1000)
    case 'engagement':
      return ratioOf(appDiscussSeries.value.map((point) => ({ ts: point.ts, value: point.value })), totalTimeline('secondary'))
    case 'decay':
      return decayPoints.value
    case 'scissor':
      return scissorPoints.value
    default:
      return snapshotMetricTimeline(raw.value, trendMetric.value === 'value' ? 'value' : 'secondary')
  }
})
const priorTimeline = computed<TimedValue[]>(() => {
  if (isDerivedMetric(trendMetric.value)) return []
  if (trendMetric.value === 'discuss') {
    return discussMetricTimeline(topic.value ? state.currentData.value?.discuss?.[topic.value.id] : [], false)
  }
  return snapshotMetricTimeline(raw.value, trendMetric.value === 'value' ? 'value' : 'secondary', false)
})
// 每个选中的对照日各生成一条曲线；offset 升序（越近的日期排前面，颜色从蓝开始）
const compareDayPoints = computed<{ offset: number; points: TimedValue[] }[]>(() => {
  if (!compareDays.value.length) return []
  const start = latestMainTs.value == null ? null : startOfDayTs(latestMainTs.value)
  return [...compareDays.value].sort((a, b) => a - b).map((offset) => {
    const shift = offset * DAY_SECONDS
    // 自定义日期时仍是「对照日同期前移 N 天」贴到所选区间上
    if (rangeBounds.value) {
      return { offset, points: alignToTimeline(priorTimeline.value, mainPoints.value, -shift) }
    }
    if (start == null) return { offset, points: [] as TimedValue[] }
    // 对照日曲线按「那天 0 点→24 点」整段回填到今天同钟点的位置，今天还没走到的时段也能看到那天怎么走。
    // 日界按归档钟点判断（采集器 HH:01 采样即 HH 点档）：0 点档样本（截至 24:00 的增量或收盘读数）
    // 归那天并顶到 24:00，曲线才真正画到第二天 0 点，而不是停在 23 点档。
    const mapped = priorTimeline.value
      .filter(point => {
        const slot = hourSlotTs(point.ts)
        // 只取对照那一天：从那天 0 点到 24 点，别把中间几天的数据也卷进来
        return slot >= start - shift && slot <= start - shift + DAY_SECONDS
      })
      .map(point => ({ ts: Math.min(point.ts + shift, start + DAY_SECONDS), value: point.value }))
    // 尾部 0 点档与 24:00 会被顶到同一个横坐标，只保留最晚的那个点，
    // 否则同一 x 上两个不同 y 会连出一条竖线（2026-12-11 修）
    const dedup = new Map<number, TimedValue>()
    for (const point of mapped) dedup.set(point.ts, point)
    return { offset, points: [...dedup.values()].sort((a, b) => a.ts - b.ts) }
  })
})
// 横轴永远锁定当前主线的时间窗口：叠加对照主题/昨日/跨平台曲线时只多一条线，
// 不因为对照数据的时间跨度去拉伸或平移坐标轴（2026-12-09 用户定）。
const chartDomain = computed(() => {
  // 开播日对齐：横轴换成相对开播的小时偏移（负数是预热期）
  if (!d0Mode.value || currentPremiere.value == null) return chartWindow.value
  const values = chartSeries.value.flatMap(item => item.points).map(point => point.ts)
  if (!values.length) return { from: -12 * 3600, to: 72 * 3600 }
  return { from: Math.min(...values), to: Math.max(...values) + 3600 }
})
// 线名用的真实日期：对比昨天时主线=今天、对照线=昨天（自定义日期则为主线区间整体前移）
const dayLabel = (ts: number): string => formatDateTime(ts).slice(5, 10)
const mainDayLabel = computed(() => {
  if (rangeBounds.value) {
    const { from, to } = rangeBounds.value
    return to - from < DAY_SECONDS ? dayLabel(from) : `${dayLabel(from)}~${dayLabel(to)}`
  }
  const anchor = latestMainTs.value == null ? null : startOfDayTs(latestMainTs.value)
  return anchor == null ? '' : dayLabel(anchor)
})
function seriesLabelFor(offset: number): string {
  const shift = offset * DAY_SECONDS
  if (rangeBounds.value) {
    const { from, to } = rangeBounds.value
    const a = from - shift
    const b = to - shift
    return b - a < DAY_SECONDS ? dayLabel(a) : `${dayLabel(a)}~${dayLabel(b)}`
  }
  const anchor = latestMainTs.value == null ? null : startOfDayTs(latestMainTs.value)
  return anchor == null ? '' : dayLabel(anchor - shift)
}
/** 对照日对应的 0 点时刻；区间跨多天时返回 null（不标周末） */
function seriesDayTs(offset: number): number | null {
  const shift = offset * DAY_SECONDS
  if (rangeBounds.value) {
    const { from, to } = rangeBounds.value
    return to - from < DAY_SECONDS ? from - shift : null
  }
  const anchor = latestMainTs.value == null ? null : startOfDayTs(latestMainTs.value)
  return anchor == null ? null : anchor - shift
}
/** 导出图图例的周末后缀：周六 / 周日，工作日为空串 */
function weekendSuffix(ts: number | null): string {
  if (ts == null) return ''
  const day = new Date(ts * 1000).getDay()
  return day === 6 ? ' · 周六' : day === 0 ? ' · 周日' : ''
}
const crossPoints = computed<TimedValue[]>(() => {
  const cross = sameNameCross.value
  if (!crossOverlay.value || trendMetric.value !== 'value' || !cross) return []
  return alignToTimeline(trendTimeline(state.data.value[cross.platform]?.history[cross.id]), mainPoints.value)
})
const appDiscussRaw = computed<DiscussPoint[]>(() => topic.value?.platform === 'xhs'
  ? windowPoints<DiscussPoint>(state.currentData.value?.discuss?.[topic.value.id], state.trendMode.value === 'delta')
  : [])
const appDiscussSeries = computed<DiscussPoint[]>(() => {
  const aligned = alignPointsToTimestamps<DiscussPoint>(selectedHistory.value, appDiscussRaw.value)
  return aligned.length ? aligned : appDiscussRaw.value
})
const appDiscussTrend = computed<TimedValue[]>(() => {
  const points = appDiscussSeries.value
  if (!points.length) return []
  if (state.trendMode.value !== 'delta') {
    return points.map(point => ({ ts: point.ts, value: point.value }))
  }
  return deltaTimeline(points)
})
const appDiscussDisplay = computed(() => {
  const current = topic.value
  if (!current) return '—'
  if (current.discussAppCapped) return current.discussAppText || '已封顶'
  return compactNumber(current.discussApp, 1, 'wan')
})
// —— 额外对照主题 / 开播日对齐 / 指数化 ——
const extraTopics = computed(() => extraTopicIds.value
  .map(id => app.currentRows.find(row => row.id === id))
  .filter((row): row is NonNullable<typeof row> => Boolean(row)))
const PREMIERE_PREFIX = 'premiere:'
function premiereTsOf(platform: Platform, id: string): number | null {
  if (typeof localStorage === 'undefined') return null
  const stored = localStorage.getItem(`${PREMIERE_PREFIX}${platform}:${id}`)
  const ts = stored ? Number(stored) : NaN
  return Number.isFinite(ts) && ts > 0 ? ts : null
}
const currentPremiere = computed<number | null>(() => {
  const current = topic.value
  if (!current) return null
  if (premiereAt.value) {
    const ts = new Date(`${premiereAt.value}T00:00:00`).getTime() / 1000
    if (Number.isFinite(ts)) return ts
  }
  return premiereTsOf(current.platform, current.id)
})
function shiftSeries(points: TimedValue[], base: number | null): TimedValue[] {
  if (!d0Mode.value || base == null) return points
  return points.map(point => ({ ts: point.ts - base, value: point.value }))
}
function scaleSeries(points: TimedValue[]): TimedValue[] {
  if (!normalize.value || !points.length) return points
  const max = Math.max(...points.map(point => point.value))
  return max > 0 ? points.map(point => ({ ts: point.ts, value: point.value / max * 100 })) : points
}
/** 任一主题按当前指标口径取数（多主题同图复用） */
function metricPointsFor(id: string, history: Snapshot[] | undefined): TimedValue[] {
  if (trendMetric.value === 'discuss') {
    return discussMetricTimeline(state.data.value.xhs?.discuss?.[id])
  }
  return snapshotMetricTimeline(history, trendMetric.value === 'value' ? 'value' : 'secondary')
}
watch(extraTopicIds, (ids) => {
  if (!ids.length) return
  // 多主题与对照日语义重叠，同时开会挤成七八条线，选多主题就清掉对照日
  compareDays.value = []
  focusId.value = focusId.value && ids.includes(focusId.value) ? focusId.value : null
})
const chartSeries = computed<ChartSeries[]>(() => {
  const current = topic.value
  if (!current) return []
  const out: ChartSeries[] = []
  const points = scaleSeries(shiftSeries(clipDeltaFloor(mainPoints.value), currentPremiere.value))
  const compare = compareTopic.value
  const cross = sameNameCross.value
  const derived = isDerivedMetric(trendMetric.value)
  const extras = derived ? [] : extraTopics.value
  const dayLines = compareDayPoints.value
    .map(item => ({ ...item, points: clipDeltaFloor(item.points) }))
    .filter(item => item.points.length)
  const crossPointsClipped = clipDeltaFloor(crossPoints.value)
  const multiLine = Boolean(compare && compare.id !== current.id)
    || dayLines.length > 0
    || extras.length > 0
    || secondaryOverlay.value
    || Boolean(cross && crossOverlay.value && crossPointsClipped.length > 0)
  // 单线时保留口径名（如「小时增量」）；多线对比时线名直接回答「哪条线是谁」——
  // 对照日写真实日期（11-30 / 11-29），对照主题写主题名，不再用「昨日同期」这类看不懂的口径词
  const mainDay = compareDays.value.length && mainDayLabel.value ? mainDayLabel.value : ''
  out.push({
    id: 'main',
    name: mainDay || (multiLine ? current.name : mainSeriesName.value),
    // 线尾标签带上主题名：多条线叠在一起时，只写日期分不清这条曲线属于哪个主题
    tagLabel: multiLine ? (mainDay ? `${current.name} · ${mainDay}` : current.name) : undefined,
    exportLabel: multiLine && mainDay ? `${current.name} · ${mainDay}${weekendSuffix(seriesDayTs(0))}` : undefined,
    platform: current.platform, points, color: colors.main,
  })
  extras.forEach((extra, index) => {
    const history = state.data.value[extra.platform]?.history[extra.id]
    const base = d0Mode.value ? (premiereTsOf(extra.platform, extra.id) ?? currentPremiere.value) : null
    const series = scaleSeries(shiftSeries(metricPointsFor(extra.id, history), base))
    if (!series.length) return
    out.push({
      id: `extra:${extra.id}`, name: extra.name, tagLabel: extra.name,
      platform: extra.platform, points: series, color: colors.dayLine[(index + 1) % colors.dayLine.length],
    })
  })
  if (compare && compare.id !== current.id) {
    const comparePoints = trendMetric.value === 'discuss'
      ? discussMetricTimeline(state.currentData.value?.discuss?.[compare.id])
      : snapshotMetricTimeline(
          state.currentData.value?.history[compare.id],
          trendMetric.value === 'value' ? 'value' : 'secondary',
        )
    out.push({
      id: `compare:${compare.id}`, name: compare.name, platform: current.platform, color: colors.compare,
      points: clipDeltaFloor(comparePoints),
    })
  }
  // 多个对照日各一条线：越近的日期颜色越靠前（昨天=蓝），彼此用不同色相区分
  dayLines.forEach((item, index) => {
    const dayLabel = seriesLabelFor(item.offset) || `前${item.offset}天`
    out.push({
      id: `day:${item.offset}`, name: dayLabel, tagLabel: `${current.name} · ${dayLabel}`,
      exportLabel: `${current.name} · ${dayLabel}${weekendSuffix(seriesDayTs(item.offset))}`,
      platform: current.platform,
      points: item.points, color: colors.dayLine[index % colors.dayLine.length],
    })
  })
  // 同一主题的次指标叠到右侧次轴（抖音参与人数 / 小红书笔记数）
  if (secondaryOverlay.value && !derived) {
    const overlay = clipDeltaFloor(snapshotMetricTimeline(raw.value, 'secondary'))
    if (overlay.length) {
      out.push({
        id: 'secondary', name: secondaryLabel.value, tagLabel: `${current.name} · ${secondaryLabel.value}`,
        platform: current.platform, secondary: true, dashed: true, color: '#7f56d9', points: overlay,
      })
    }
  }
  if (cross && crossOverlay.value && crossPointsClipped.length) {
    out.push({
      id: `cross:${cross.platform}`, name: cross.name,
      tagLabel: `${cross.name} · ${cross.platform === 'dy' ? '抖音' : '小红书'}`,
      platform: cross.platform, secondary: true, dashed: true, color: colors.cross,
      points: crossPointsClipped,
    })
  }
  // 只有一档数据的系列（刚过 0 点、当天还没采到第二个点）整条不画：
  // 图例、线尾标签都不该出现「当天」（用户 2026-12-13）
  const kept = out.filter((item) => item.points.length > 1)
  return kept.length ? kept : out
})
// 缺采时段：相邻样本间隔超过 1.5 小时就认为那段没采到，图上画灰带而不是让它静默断开
const gapBands = computed<{ from: number; to: number }[]>(() => {
  const points = [...raw.value].sort((a, b) => a.ts - b.ts)
  const bands: { from: number; to: number }[] = []
  for (let index = 1; index < points.length; index += 1) {
    if (points[index].ts - points[index - 1].ts > 1.5 * 3600) {
      bands.push({ from: points[index - 1].ts, to: points[index].ts })
    }
  }
  const base = d0Mode.value ? currentPremiere.value : null
  return bands.slice(-24).map(band => base == null ? band : { from: band.from - base, to: band.to - base })
})
/** 峰值标注：只在小时增量口径下有意义，标出窗口内最高的那一档 */
const annotations = computed<{ ts: number; value: number; text: string }[]>(() => {
  if (isDerivedMetric(trendMetric.value) || state.trendMode.value !== 'delta') return []
  const main = chartSeries.value.find(item => item.id === 'main')
  if (!main || main.points.length < 3) return []
  const peak = main.points.reduce((best, point) => point.value > best.value ? point : best, main.points[0])
  if (peak.value <= 0) return []
  const text = normalize.value ? `峰值 ${peak.value.toFixed(0)}%` : `峰值 ${compactNumber(peak.value, 1, 'wan')}`
  return [{ ts: peak.ts, value: peak.value, text }]
})
function onLegendSelect(id: string): void {
  focusId.value = focusId.value === id ? null : id
}
const extraTopicCandidates = computed(() => app.currentRows.filter(row => row.id !== topic.value?.id))
function toggleExtraTopic(id: string): void {
  if (extraTopicIds.value.includes(id)) {
    extraTopicIds.value = extraTopicIds.value.filter(item => item !== id)
    return
  }
  if (extraTopicIds.value.length >= 3) return
  extraTopicIds.value = [...extraTopicIds.value, id]
}
function onRangeSelect(range: { from: number; to: number }): void {
  // 开播日对齐时横轴是相对时间，没法直接换算成日期，忽略拖选
  if (d0Mode.value) return
  const dateOf = (ts: number): string => {
    const date = new Date(ts * 1000)
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
  }
  rangeFrom.value = dateOf(range.from)
  rangeTo.value = dateOf(Math.max(range.from, range.to - 1))
}
function savePremiere(): void {
  const current = topic.value
  if (!current || !premiereAt.value) return
  const ts = new Date(`${premiereAt.value}T00:00:00`).getTime() / 1000
  if (!Number.isFinite(ts)) return
  try {
    localStorage.setItem(`${PREMIERE_PREFIX}${current.platform}:${current.id}`, String(ts))
    ui.notify('开播日已保存到本机', 'success')
  } catch {
    ui.notify('浏览器不允许写入本地存储', 'error')
  }
}
const currentExportTarget = computed(() => chart.value)
async function exportAll(): Promise<void> {
  const current = topic.value
  if (!current) return
  const metrics = trendMetricOptions.value
  let saved = 0
  for (const metric of metrics) {
    trendMetric.value = metric.value
    await nextTick()
    await new Promise(resolve => setTimeout(resolve, 150))
    const ok = await chart.value?.exportPng(`${current.name}-${metric.label}-trend`,
      `${current.name} · ${platformLabel.value}${metric.label} · 分时趋势`)
    if (ok) saved += 1
  }
  ui.notify(`已导出 ${saved}/${metrics.length} 张 PNG`, saved ? 'success' : 'error')
}
function shareLink(): string {
  const params = new URLSearchParams()
  if (trendMetric.value !== 'value') params.set('m', trendMetric.value)
  if (state.trendMode.value === 'delta') params.set('t', 'delta')
  if (chartType.value !== 'bar') params.set('c', chartType.value)
  if (compareDays.value.length) params.set('d', [...compareDays.value].sort((a, b) => a - b).join(','))
  if (extraTopicIds.value.length) params.set('x', extraTopicIds.value.join(','))
  if (normalize.value) params.set('n', '1')
  if (d0Mode.value) params.set('d0', '1')
  if (premiereAt.value) params.set('p', premiereAt.value)
  if (secondaryOverlay.value) params.set('s', '1')
  if (rangeFrom.value) params.set('from', rangeFrom.value)
  if (rangeTo.value) params.set('to', rangeTo.value)
  const search = params.toString()
  return `${location.origin}${location.pathname}#${route.path}${search ? `?${search}` : ''}`
}
async function copyShareLink(): Promise<void> {
  const link = shareLink()
  try {
    await navigator.clipboard.writeText(link)
    ui.notify('当前视图链接已复制', 'success')
  } catch {
    ui.notify(link, 'info')
  }
}
let queryApplied = false
function applyQuery(): void {
  if (queryApplied || !topic.value) return
  queryApplied = true
  const q = route.query
  const str = (value: unknown): string => typeof value === 'string' ? value : ''
  const metric = str(q.m) as TrendMetric
  if (metric && trendMetricOptions.value.some(option => option.value === metric)) trendMetric.value = metric
  if (str(q.t) === 'delta') state.trendMode.value = 'delta'
  const chartKind = str(q.c)
  if (chartKind === 'line' || chartKind === 'bar') chartType.value = chartKind
  const days = str(q.d).split(',').map(Number).filter(value => Number.isInteger(value) && value > 0)
  if (days.length) compareDays.value = days
  const extras = str(q.x).split(',').filter(id => app.currentRows.some(row => row.id === id))
  if (extras.length) extraTopicIds.value = extras.slice(0, 3)
  if (str(q.n) === '1') normalize.value = true
  if (str(q.d0) === '1') d0Mode.value = true
  if (/^\d{4}-\d{2}-\d{2}$/.test(str(q.p))) premiereAt.value = str(q.p)
  if (str(q.s) === '1') secondaryOverlay.value = true
  if (/^\d{4}-\d{2}-\d{2}$/.test(str(q.from))) rangeFrom.value = str(q.from)
  if (/^\d{4}-\d{2}-\d{2}$/.test(str(q.to))) rangeTo.value = str(q.to)
}
type SampleRow = {  ts: number
  value: number
  secondary: number | null
  discuss: number | null
  discussText?: string
  discussCapped?: boolean
  valueDelta: number | null
  secondaryDelta: number | null
  discussDelta: number | null
  source?: number
  sourceLabel: string
}
function sampleDelta(current: number | null | undefined, previous: number | null | undefined): number | null {
  return current == null || previous == null || !Number.isFinite(current) || !Number.isFinite(previous)
    ? null
    : current - previous
}
function sampleNumber(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? '—' : formatNumber(value)
}
function sampleDiscuss(row: SampleRow): string {
  return row.discussCapped ? row.discussText || '已封顶' : sampleNumber(row.discuss)
}
const hourlyRows = computed<SampleRow[]>(() => {
  const chain = [...raw.value].sort((a, b) => a.ts - b.ts)
  const discussPoints = topic.value?.platform === 'xhs'
    ? alignPointsToTimestamps<DiscussPoint>(chain, state.currentData.value?.discuss?.[topic.value.id])
    : []
  const discussByTs = new Map(discussPoints.map(point => [point.ts, point]))
  return chain.map((point, index) => {
    const previous = index ? chain[index - 1] : null
    const discuss = discussByTs.get(point.ts)
    const previousDiscuss = previous ? discussByTs.get(previous.ts) : undefined
    return {
      ts: point.ts,
      value: point.value,
      secondary: point.secondary ?? null,
      discuss: discuss?.value ?? null,
      discussText: discuss?.displayText,
      discussCapped: discuss?.capped,
      valueDelta: sampleDelta(point.value, previous?.value),
      secondaryDelta: sampleDelta(point.secondary, previous?.secondary),
      discussDelta: sampleDelta(discuss?.value, previousDiscuss?.value),
      source: point.source,
      sourceLabel: point.source === 1 ? '云端' : point.source === 0 ? '手动' : '历史',
    }
  }).reverse()
})
const rangeStats = computed(() => {
  const points = mainPoints.value
  const history = selectedHistory.value
  if (!points.length || history.length < 2) return { delta: null, peak: null, average: null, points: history.length }
  const spanHours = (history[history.length - 1].ts - history[0].ts) / 3600
  if (state.trendMode.value === 'delta') {
    const delta = points.reduce((sum, point) => sum + point.value, 0)
    return {
      delta,
      peak: Math.max(...points.map(point => point.value)),
      average: spanHours > 0 ? delta / spanHours : null,
      points: history.length,
    }
  }
  const delta = points[points.length - 1].value - points[0].value
  const hourly = points.slice(1).map((point, index) => point.value - points[index].value)
  return {
    delta,
    peak: hourly.length ? Math.max(...hourly) : null,
    average: spanHours > 0 ? delta / spanHours : null,
    points: history.length,
  }
})
const primaryLabel = computed(() => state.platform.value === 'dy' ? '播放量' : '浏览量')
const secondaryLabel = computed(() => state.platform.value === 'dy' ? '参与人数' : '笔记数')
const crossLabel = computed(() => state.platform.value === 'dy' ? '小红书曲线' : '抖音曲线')

async function ensureTopic(force = false): Promise<void> {
  const version = ++ensureVersion
  const routeSide = route.params.platform
  const routeId = route.params.id ? String(route.params.id) : ''
  if (routeSide === 'dy' || routeSide === 'xhs') state.platform.value = routeSide
  if (routeId) state.selectedId.value = routeId
  if (!state.currentData.value) await app.refresh()
  if (version !== ensureVersion) return
  if (!topic.value && state.currentRows.value.length) {
    const first = state.currentRows.value[0]
    state.selectedId.value = first.id
    router.replace({ name: 'topic', params: { platform: first.platform, id: first.id } })
  }
  const current = topic.value
  if (!current) return
  const other: Platform = current.platform === 'dy' ? 'xhs' : 'dy'
  if (!state.data.value[other]) await app.load(other, true)
  if (version !== ensureVersion) return
  const compare = compareTopic.value
  const cross = sameNameCross.value
  await Promise.all([
    app.ensureHistory(current.platform, current.id, { days: ALL_HISTORY_DAYS, force }),
    compare ? app.ensureHistory(compare.platform, compare.id, { ...historyOptions.value, force }) : Promise.resolve(),
    ...extraTopics.value.map(extra => app.ensureHistory(extra.platform, extra.id, { ...historyOptions.value, force })),
    cross && crossOverlay.value && trendMetric.value === 'value' ? app.ensureHistory(cross.platform, cross.id, { ...historyOptions.value, force }) : Promise.resolve(),
  ])
  applyQuery()
}
// 数据工作台直接切换平台：同名主题优先跳过去，没有同名就落到该平台的第一条，
// 免得为了看另一个平台要退回总览再找一遍。
async function switchPlatform(side: Platform): Promise<void> {
  const current = topic.value
  if (!current || current.platform === side) return
  const name = current.name.trim()
  try {
    if (!state.data.value[side]) await app.load(side, true)
  } catch {
    // 拉取失败也先切过去：页面会照常显示该平台的错误/空状态，用户可再刷新
  }
  const match = name
    ? state.data.value[side]?.rows.find(row => row.name.trim() === name) ?? null
    : null
  app.setPlatform(side)
  if (!match) {
    await router.replace({ name: 'workbench' })
    return
  }
  state.selectedId.value = match.id
  await router.replace({ name: 'topic', params: { platform: side, id: match.id } })
}

async function openTopic(id: string): Promise<void> {
  const row = app.currentRows.find(item => item.id === id)
  if (!row || row.id === topic.value?.id) return
  state.selectedId.value = row.id
  await router.replace({ name: 'topic', params: { platform: row.platform, id: row.id } })
}

async function collect(): Promise<void> {
  const current = topic.value
  if (!current) return
  try { await app.collect(current); await ensureTopic(true); ui.notify('已重新采集并刷新趋势', 'success') }
  catch (reason) { ui.notify(reason instanceof Error ? reason.message : '采集失败', 'error') }
}
async function remove(): Promise<void> {
  const current = topic.value
  if (!current) return
  const accepted = await ui.confirm({ title: '删除监控主题？', message: `将按同名删除「${current.name}」在抖音和小红书的监控。历史快照会保留。`, danger: true, confirmText: '确认删除' })
  if (!accepted) return
  try { await app.removeTopic(current, true); router.replace({ name: 'overview' }); ui.notify('主题已移出监控，历史数据保留', 'success') }
  catch (reason) { ui.notify(reason instanceof Error ? reason.message : '删除失败', 'error') }
}
function exportCsv(): void {
  const points = selectedHistory.value
  const csv = '\ufeff' + ['采样时间', primaryLabel.value, secondaryLabel.value, '来源', ...(state.platform.value === 'xhs' ? ['讨论量'] : [])].map(csvCell).join(',') + '\r\n' +
    points.map(point => {
      const discuss = state.platform.value === 'xhs'
        ? appDiscussSeries.value.find(item => item.ts === point.ts)
        : undefined
      return [formatDateTime(point.ts), point.value, point.secondary, point.source === 1 ? '云端' : point.source === 0 ? '手动' : '',
        ...(state.platform.value === 'xhs' ? [discuss?.capped ? discuss.displayText ?? discuss.value : discuss?.value ?? ''] : [])].map(csvCell).join(',')
    }).join('\r\n')
  if (!downloadText(`${topic.value?.name || state.platform.value}-trend.csv`, csv, 'text/csv;charset=utf-8')) ui.notify('导出失败', 'error')
}
async function exportPng(): Promise<void> {
  if (!topic.value) return
  const daily = chartType.value === 'bar' && barStepHours.value === 24
  const suffix = ' · 分时趋势'
  const title = daily
    ? `${topic.value.name} · ${platformLabel.value}${trendMetricLabel.value}趋势`
    : `${topic.value.name} · ${platformLabel.value}${trendMetricLabel.value}${suffix}`
  const target = currentExportTarget.value
  const saved = await target?.exportPng(`${topic.value.name}-trend`, title)
  ui.notify(saved ? '趋势图 PNG 已导出' : '当前浏览器无法导出 PNG，请使用 CSV', saved ? 'success' : 'error')
}
watch(() => [route.params.platform, route.params.id], () => ensureTopic(), { immediate: true })
watch(() => [
  state.rangeDays.value,
  state.trendMode.value,
  trendMetric.value,
  state.compareId.value,
  sameNameCross.value?.platform,
  sameNameCross.value?.id,
  crossOverlay.value,
  compareDays.value.slice().sort((a, b) => a - b).join(','),
  rangeFrom.value,
  rangeTo.value,
  extraTopicIds.value.join(','),
  d0Mode.value,
], () => ensureTopic())
</script>

<template>
  <section v-if="topic">
    <div class="detail-head">
      <div class="detail-top">
        <button class="back-link" @click="router.push({ name: 'overview' })"><AppIcon name="arrow-left" :size="15" />返回监控列表</button>
        <div class="detail-switch">
          <PlatformTabs :model-value="topic.platform" @update:model-value="switchPlatform" />
          <label class="compact-select topic-jump">主题<SelectMenu class="select" :model-value="topic.id" aria-label="切换当前平台的主题" :options="topicJumpOptions" @update:model-value="openTopic(String($event))" /></label>
        </div>
      </div>
      <div class="detail-title"><span class="topic-avatar" :class="topic.platform">{{ topic.name.slice(0, 1) }}</span><div><div class="eyebrow">{{ topic.platform === 'dy' ? '抖音' : '小红书' }} · 主题详情</div><h2>{{ topic.name }}</h2><p>{{ topic.categories.join(' · ') }} · 数据截至 {{ topic.ts ? formatDateTime(topic.ts) : '暂无' }}</p></div></div>
      <div class="heading-actions"><button class="button ghost" :disabled="!app.isLocal" @click="collect"><AppIcon name="refresh" :size="16" />重新采集</button><button class="button ghost danger-text" :disabled="!app.isLocal" @click="remove"><AppIcon name="trash" :size="16" />删除</button></div>
    </div>

    <div v-if="app.historyLoading" class="history-status" role="status">正在加载所选主题与对照的历史趋势…</div>
    <div v-else-if="app.historyError" class="history-status error" role="alert">历史趋势加载失败：{{ app.historyError }}</div>

    <div class="detail-kpis card">
      <article class="kpi detail-kpi accent"><div class="kpi-label">当前{{ primaryLabel }}</div><div class="kpi-value mono">{{ compactNumber(topic.value) }}</div><div class="kpi-foot">{{ topic.value == null ? '—' : topic.value.toLocaleString('en-US') }}</div></article>
      <article class="kpi detail-kpi"><div class="kpi-label">24h 增量</div><div class="kpi-value"><MetricDelta :value="topic.d1" compact /></div><div class="kpi-foot">有效跨度 {{ topic.span1 == null ? '—' : `${topic.span1.toFixed(1)}h` }}</div></article>
      <article class="kpi detail-kpi"><div class="kpi-label">24h 环比</div><div class="kpi-value"><MetricDelta :value="topic.qoq" kind="percent" /></div><div class="kpi-foot">昨日增量 {{ compactNumber(topic.d1Prev, 1, 'wan') }}</div></article>
      <article class="kpi detail-kpi"><div class="kpi-label">{{ secondaryLabel }}</div><div class="kpi-value mono">{{ compactNumber(topic.secondary, 1, 'wan') }}</div><div class="kpi-foot">24h 增量 <MetricDelta :value="topic.du1" compact /></div></article>
    </div>

    <div class="detail-grid">
      <div class="card trend-card">
        <div class="card-head"><h3>趋势与对照</h3><div class="button-row"><button class="button ghost" :disabled="!selectedHistory.length" @click="exportCsv"><AppIcon name="download" :size="15" />CSV</button><button class="button ghost" :disabled="!chartSeries.some(item => item.points.length)" @click="exportPng"><AppIcon name="image" :size="15" />PNG</button><button class="button ghost" :disabled="!chartSeries.some(item => item.points.length)" title="把当前主题的全部指标各导一张" @click="exportAll"><AppIcon name="image" :size="15" />批量</button><button class="button ghost" @click="copyShareLink"><AppIcon name="link" :size="15" />链接</button></div></div>
        <div class="chart-controls">
          <label class="compact-select">指标<SelectMenu v-model="trendMetric" class="select" aria-label="趋势指标" :options="trendMetricOptions" /></label>
          <div class="segmented" aria-label="趋势模式"><button :aria-pressed="app.trendMode === 'total'" :class="{ active: app.trendMode === 'total' }" @click="app.trendMode = 'total'">总量</button><button :aria-pressed="app.trendMode === 'delta'" :class="{ active: app.trendMode === 'delta' }" :disabled="isDerivedMetric(trendMetric)" :title="isDerivedMetric(trendMetric) ? '比值/比率指标只按总量口径计算' : ''" @click="app.trendMode = 'delta'">小时增量</button></div>
          <div class="segmented" aria-label="图表类型"><button :aria-pressed="chartType === 'line'" :class="{ active: chartType === 'line' }" @click="chartType = 'line'">折线</button><button :aria-pressed="chartType === 'bar'" :class="{ active: chartType === 'bar' }" @click="chartType = 'bar'">柱状</button></div>
          <label class="compact-select">时间<SelectMenu v-model="app.rangeDays" class="select" :disabled="!!rangeFrom || !!rangeTo || compareDays.length > 0" :title="compareDays.length ? '对照日时横轴固定显示当天 0 点–24 点' : ''" :options="spanSelectOptions" /></label>
          <label v-if="chartType === 'bar'" class="compact-select">每柱<SelectMenu v-model="barStepHours" class="select" aria-label="每根柱显示的小时数" :options="barStepSelectOptions" /></label>
          <div class="compare-controls" role="group" aria-label="趋势对照">
            <span>对照</span>
            <button class="toggle-chip" :class="{ active: compareDays.includes(1) }" :aria-pressed="compareDays.includes(1)" title="横轴固定 0 点–24 点，叠加昨天整天的曲线（今天只画到当前时刻）；可与其他对照日同时开启" @click="toggleCompareDay(1)">对比昨天</button>
            <button class="toggle-chip" :class="{ active: !!sameNameCross && crossOverlay && trendMetric === 'value' }" :aria-pressed="!!sameNameCross && crossOverlay && trendMetric === 'value'" :disabled="!sameNameCross || trendMetric !== 'value'" :title="trendMetric !== 'value' ? '跨平台对照仅在播放量/浏览量模式可用' : sameNameCross ? `同名主题「${sameNameCross.name}」叠加为${crossLabel}，使用右侧次坐标轴` : `当前没有同名的${crossLabel.replace('曲线', '')}主题`" @click="crossOverlay = !crossOverlay">{{ crossLabel }}</button>
          </div>
          <details class="advanced-controls"><summary>更多对照</summary><div class="advanced-grid">
            <div class="compare-days"><span>最近 7 天</span><button v-for="day in compareDayOptions" :key="day.offset" class="toggle-chip" :class="{ active: compareDays.includes(day.offset) }" :aria-pressed="compareDays.includes(day.offset)" :title="`叠加 ${day.label} 整天的曲线（今天只画到当前时刻），可多选`" @click="toggleCompareDay(day.offset)">{{ day.label }}</button></div>
            <div class="compare-days"><span>同图主题</span><button v-for="extra in extraTopicCandidates.slice(0, 10)" :key="extra.id" class="toggle-chip" :class="{ active: extraTopicIds.includes(extra.id) }" :aria-pressed="extraTopicIds.includes(extra.id)" :disabled="!extraTopicIds.includes(extra.id) && extraTopicIds.length >= 3" :title="`把「${extra.name}」叠成一条线，最多 3 个`" @click="toggleExtraTopic(extra.id)">{{ extra.name }}</button><span v-if="extraTopicCandidates.length > 10" class="hint-muted">共 {{ extraTopicCandidates.length }} 个，其余用上方主题下拉切换</span></div>
            <div class="compare-days"><span>口径</span>
              <button class="toggle-chip" :class="{ active: normalize }" :aria-pressed="normalize" title="每条线除以自身窗口峰值 ×100，量级差很大时也能同图看形态" @click="normalize = !normalize">指数化</button>
              <button class="toggle-chip" :class="{ active: secondaryOverlay }" :aria-pressed="secondaryOverlay" :disabled="isDerivedMetric(trendMetric)" :title="`叠加${secondaryLabel}到右侧次轴`" @click="secondaryOverlay = !secondaryOverlay">{{ secondaryLabel }}</button>
              <button class="toggle-chip" :class="{ active: d0Mode }" :aria-pressed="d0Mode" :title="'横轴换成相对开播日的小时偏移，不同开播日的剧也能直接比'" @click="d0Mode = !d0Mode">开播日对齐</button>
            </div>
            <div v-if="d0Mode" class="compare-days"><span>开播日</span>
              <input v-model="premiereAt" class="date-input" type="date" aria-label="当前主题的开播日期">
              <button class="toggle-chip" @click="savePremiere">保存</button>
              <span v-if="currentPremiere == null" class="hint-warn">未设置，按日历日显示</span>
            </div>
            <label class="compact-select">从<input v-model="rangeFrom" class="date-input" type="date" aria-label="趋势开始日期"></label>
            <label class="compact-select">到<input v-model="rangeTo" class="date-input" type="date" aria-label="趋势结束日期"></label>
            <button v-if="rangeFrom || rangeTo" class="toggle-chip" @click="rangeFrom = ''; rangeTo = ''">清除日期</button>
            <label class="compact-select">对照<SelectMenu class="select" :model-value="app.compareId" :options="compareSelectOptions" @update:model-value="app.compareId = String($event)" /></label>
          </div></details>
        </div>
        <p v-if="rangeError" class="range-error" role="alert">{{ rangeError }}</p>
        <div class="range-summary"><span v-if="compareDays.length && !rangeBounds">横轴 0–24 点</span><span v-if="d0Mode && currentPremiere">横轴 相对开播</span><span>截至 {{ latestMainTs ? formatDateTime(latestMainTs) : '—' }}</span><template v-if="!isDerivedMetric(trendMetric)"><span>区间净增 <MetricDelta :value="rangeStats.delta" compact /></span><span>最高小时 <MetricDelta :value="rangeStats.peak" compact /></span><span>小时均值 <b class="mono">{{ rangeStats.average == null ? '—' : compactNumber(rangeStats.average, 1, 'wan') }}</b></span></template><span v-if="chartType === 'bar'">每柱 {{ barStepHours === 24 ? '1 个自然日' : `${barStepHours}h` }}</span><span>{{ rangeStats.points }} {{ chartType === 'bar' && barStepHours === 24 ? '个自然日' : chartType === 'bar' && barStepHours > 1 ? `个 ${barStepHours}h 档` : '个小时档' }}</span><span v-if="gapBands.length" class="tag warn">缺采 {{ gapBands.length }} 段</span><span v-if="compareDayPoints.length">对照日 {{ compareDayPoints.map(item => seriesLabelFor(item.offset)).join('、') }}</span><span v-if="extraTopicIds.length">同图 {{ extraTopics.length }} 个主题</span><span v-if="sameNameCross && crossOverlay && trendMetric === 'value'">{{ crossLabel }} {{ crossPoints.length ? `${crossPoints.length} 点 · 次轴` : '暂无历史' }}</span></div>
        <div class="chart-area">
          <TrendChart
            v-if="chartType === 'line' || chartType === 'bar'"
            ref="chart"
            :series="chartSeries"
            :mode="chartType"
            :bar-step-hours="chartType === 'bar' ? barStepHours : 0"
            :bar-aggregate="barAggregate"
            :height="chartHeight"
            :y-zero="app.trendMode === 'delta'"
            :value-unit="normalize ? 'auto' : (app.trendMode === 'delta' ? 'wan' : 'auto')"
            :value-suffix="normalize ? '%' : ''"
            :axis-label="axisLabelText"
            :domain-from="chartDomain?.from ?? null"
            :domain-to="chartDomain?.to ?? null"
            :gap-bands="gapBands"
            :annotations="annotations"
            :focus-id="focusId"
            :selectable="!d0Mode"
            :x-axis-mode="d0Mode && currentPremiere ? 'relative' : 'time'"
            @legend-select="onLegendSelect"
            @range-select="onRangeSelect"
          />
          <EmptyState v-if="!chartSeries.some(item => item.points.length)" compact title="所选时间范围暂无数据" description="扩大时间范围或先执行一次采集。" />
        </div>
      </div>

      <aside class="detail-side">
        <div class="card metric-card"><div class="card-head"><h3>更多指标</h3><span class="tag">分窗口</span></div><div class="metric-list">
          <div><span>12h 增量</span><MetricDelta :value="topic.d12" compact /></div><div><span>7d 增量</span><MetricDelta :value="topic.d7" compact /></div><div><span>1h 增量</span><MetricDelta :value="topic.h1" compact /></div><div><span>12h 环比</span><MetricDelta :value="topic.d12qoq" kind="percent" /></div><div><span>1h 环比</span><MetricDelta :value="topic.h1qoq" kind="percent" /></div>
        </div></div>
        <div v-if="topic.platform === 'xhs'" class="card metric-card"><div class="card-head"><h3>讨论量</h3><span v-if="topic.discussAppCapped" class="tag warn">封顶值</span></div><div class="app-discuss"><b>{{ appDiscussDisplay }}</b><p v-if="topic.discussAppAt">更新于 {{ formatDateTime(topic.discussAppAt) }}</p></div></div>
      </aside>
    </div>

    <div class="card samples-card"><div class="card-head"><h3>小时采样明细</h3><span class="tag">{{ hourlyRows.length }} 条</span></div>
      <div v-if="hourlyRows.length" class="table-wrap"><table class="data-table"><thead><tr><th>采样时间</th><th class="num">{{ primaryLabel }}</th><th class="num">{{ primaryLabel }}较前次</th><th class="num">{{ secondaryLabel }}</th><th class="num">{{ secondaryLabel }}较前次</th><th v-if="topic.platform === 'xhs'" class="num">讨论量</th><th v-if="topic.platform === 'xhs'" class="num">讨论较前次</th><th>来源</th></tr></thead><tbody><tr v-for="(row, index) in hourlyRows" :key="`${row.ts}:${index}`"><td class="mono">{{ formatDateTime(row.ts) }}</td><td class="num mono">{{ sampleNumber(row.value) }}</td><td class="num"><MetricDelta :value="row.valueDelta" /></td><td class="num mono">{{ sampleNumber(row.secondary) }}</td><td class="num"><MetricDelta :value="row.secondaryDelta" /></td><template v-if="topic.platform === 'xhs'"><td class="num mono">{{ sampleDiscuss(row) }}</td><td class="num"><MetricDelta :value="row.discussDelta" /></td></template><td><span class="tag" :class="row.source === 0 ? 'warn' : ''">{{ row.sourceLabel }}</span></td></tr></tbody></table></div>
      <div class="mobile-list sample-list"><article v-for="(row, index) in hourlyRows" :key="`${row.ts}:${index}`" class="sample-mobile"><div><b class="mono">{{ formatDateTime(row.ts) }}</b><span class="tag">{{ row.sourceLabel }}</span></div><div class="sample-metrics"><span>{{ primaryLabel }} <b class="mono">{{ sampleNumber(row.value) }}</b><MetricDelta :value="row.valueDelta" compact /></span><span>{{ secondaryLabel }} <b class="mono">{{ sampleNumber(row.secondary) }}</b><MetricDelta :value="row.secondaryDelta" compact /></span><span v-if="topic.platform === 'xhs'">讨论量 <b class="mono">{{ sampleDiscuss(row) }}</b><MetricDelta :value="row.discussDelta" compact /></span></div></article></div>
      <EmptyState v-if="!hourlyRows.length" compact title="暂无采样明细" description="执行采集后会在这里看到小时快照。" />
    </div>
  </section>
  <section v-else><EmptyState title="请选择一个监控主题" description="从监控总览进入，或先加载数据。" /><button class="button primary" style="margin: 20px auto; display: flex" @click="router.push({ name: 'overview' })">返回监控总览</button></section>
</template>

<style scoped>
.back-link { grid-column: 1 / -1; display: inline-flex; align-items: center; gap: 5px; width: fit-content; min-height: 30px; padding: 0; margin-bottom: 0; border: 0; background: transparent; color: var(--muted); font-size: 10px; }
.detail-head { display: grid; grid-template-columns: 1fr auto; align-items: end; gap: 8px 12px; margin-bottom: 8px; }
.detail-top { grid-column: 1 / -1; display: flex; align-items: center; justify-content: space-between; gap: 6px 10px; flex-wrap: wrap; }
.detail-switch { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; justify-content: flex-end; }
.topic-jump { white-space: nowrap; }
.topic-jump .select { max-width: 180px; }
.detail-title { display: flex; gap: 10px; align-items: center; }
.detail-title .topic-avatar { width: 36px; height: 36px; border-radius: 8px; font-size: 14px; }
.detail-title h2 { font-size: 21px; letter-spacing: -.03em; }
.detail-title p { color: var(--muted); font-size: 11px; margin-top: 4px; }
.detail-kpis { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 0; margin-bottom: 8px; overflow: hidden; }
.detail-kpi { min-height: 64px; padding: 8px 13px; display: grid; grid-template-columns: minmax(0, 1fr) auto; grid-template-rows: auto auto; align-items: center; column-gap: 12px; border: 0; border-right: 1px solid var(--line); border-radius: 0; }
.detail-kpi:last-child { border-right: 0; }
.detail-kpi.accent { box-shadow: inset 2px 0 0 var(--deep); }
.detail-kpi .kpi-label { grid-column: 1; grid-row: 1; font-size: 11px; }
.detail-kpi .kpi-value { grid-column: 2; grid-row: 1; margin-top: 0; font-size: clamp(26px, 2.2vw, 34px); line-height: 1.05; text-align: right; white-space: nowrap; }
.detail-kpi .kpi-value .delta { font-size: inherit; font-weight: 700; }
.detail-kpi .kpi-foot { grid-column: 1 / -1; grid-row: 2; justify-content: flex-end; margin-top: 3px; font-size: 12px; white-space: nowrap; }
.detail-kpi .kpi-foot .delta { font-size: 12px; }
.history-status { margin-bottom: 10px; padding: 7px 10px; border: 1px solid #b8d1c3; border-radius: 6px; background: var(--teal-soft); color: #286e65; font-size: 10px; }
.history-status.error { border-color: #e6c1b7; background: #fff0eb; color: var(--up); }
.samples-card { margin-top: 8px; }
.detail-grid { display: grid; grid-template-columns: minmax(0, 1fr) 248px; gap: 10px; align-items: start; }
.detail-side { display: flex; flex-direction: column; gap: 10px; }
.chart-controls { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; padding: 0 12px 6px; }
.compact-select { display: flex; align-items: center; gap: 6px; color: var(--muted); font-size: 10px; }
.compact-select .select { min-height: 30px; width: auto; max-width: 150px; padding: 0 8px; font-size: 11px; }
.compare-controls { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; color: var(--muted); font-size: 10px; }
.compare-controls > span { margin-right: 2px; }
.compare-controls .toggle-chip { min-height: 28px; font-size: 10px; }
.toggle-chip { min-height: 30px; border: 1px solid var(--line); border-radius: 6px; background: transparent; color: var(--muted); padding: 0 8px; font-size: 11px; }
.toggle-chip.active { background: var(--teal-soft); border-color: #b8d1c3; color: #286e65; }
.toggle-chip:disabled { opacity: .45; cursor: not-allowed; }
.advanced-controls { position: relative; color: var(--muted); font-size: 11px; }
.advanced-controls summary { cursor: pointer; padding: 7px 9px; border: 1px solid var(--line); border-radius: 6px; list-style: none; }
.advanced-controls summary::-webkit-details-marker { display: none; }
.advanced-controls[open] summary { color: var(--deep); border-color: #b2ccff; background: #eff4ff; }
.advanced-grid { position: absolute; z-index: 5; top: 36px; right: 0; display: flex; flex-wrap: wrap; gap: 8px; width: min(560px, calc(100vw - 48px)); max-height: min(62vh, 520px); overflow: auto; padding: 10px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); box-shadow: 0 4px 16px rgba(16,24,40,.12); }
.hint-muted { color: var(--muted); font-size: 10px; }
.hint-warn { color: var(--up); font-size: 10px; }
.compare-days { display: flex; flex-basis: 100%; align-items: center; gap: 4px; flex-wrap: wrap; color: var(--muted); font-size: 10px; }
.compare-days > span { margin-right: 2px; }
.compare-days .toggle-chip { min-height: 26px; padding: 0 7px; font-size: 10px; }
.chart-area { position: relative; padding: 0 8px 4px; min-height: 285px; }
.chart-area.compact { min-height: 0; padding-bottom: 10px; }
.button-row { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; }
.date-input { min-height: 30px; width: 132px; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--ink); padding: 0 7px; font: inherit; font-size: 10px; }
.range-summary { display: flex; flex-wrap: wrap; gap: 6px 14px; margin: 0 12px 5px; padding: 5px 9px; border-radius: 6px; background: var(--surface-soft); color: var(--muted); font-size: 11px; }
.range-summary span { display: inline-flex; align-items: center; gap: 5px; }
.range-error { margin: 0 14px 6px; color: var(--down); font-size: 10px; }
.chart-area .empty-state { position: absolute; inset: 35px 0 5px; background: rgba(255,255,255,.92); }
.metric-list { padding: 0 12px 7px; }
.metric-list > div { min-height: 31px; display: flex; align-items: center; justify-content: space-between; border-bottom: 1px solid var(--line); font-size: 12px; }
.metric-list > div:last-child { border: 0; }
.metric-list span { color: var(--muted); }
.app-discuss { padding: 0 14px 12px; }
.app-discuss b { display: block; font-family: var(--mono); font-size: 22px; margin-bottom: 4px; }
.app-discuss small, .app-discuss p { color: var(--muted); font-size: 10px; line-height: 1.6; }
.app-discuss p { margin-top: 4px; }
.sample-list { max-height: 560px; overflow: auto; }
.sample-mobile { padding: 10px 12px; border-bottom: 1px solid var(--line); }
.sample-mobile > div { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.sample-mobile > div + div { margin-top: 6px; color: var(--muted); font-size: 11px; }
.sample-mobile .sample-metrics { display: grid; gap: 4px; }
.sample-mobile .sample-metrics > span { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.sample-mobile .sample-metrics b { color: var(--ink); font-weight: 600; }
.samples-card .table-wrap { max-height: 640px; overflow: auto; }
.samples-card thead { position: sticky; top: 0; z-index: 2; }
.num { text-align: right !important; }
.danger-text { color: var(--up); }
@media (max-width: 1440px) { .detail-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); } .detail-kpi:nth-child(2n) { border-right: 0; } .detail-kpi:nth-child(-n+2) { border-bottom: 1px solid var(--line); } }
@media (max-width: 1200px) { .detail-grid { grid-template-columns: 1fr; } .detail-side { display: grid; grid-template-columns: 1fr 1fr; } }
@media (max-width: 820px) { .detail-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); } .detail-kpi { display: flex; flex-direction: column; align-items: flex-start; gap: 2px; min-height: 82px; padding: 10px 12px; } .detail-kpi .kpi-value { text-align: left; font-size: 26px; } .detail-kpi .kpi-foot { justify-content: flex-start; font-size: 11px; white-space: normal; } .detail-head { grid-template-columns: 1fr; } .detail-switch { width: 100%; justify-content: space-between; } .topic-jump { flex: 1; min-width: 0; } .topic-jump .select { max-width: none; width: 100%; } .detail-title { align-items: flex-start; } .detail-title .eyebrow { font-size: 8px; } .detail-title p { font-size: 9px; line-height: 1.6; } .heading-actions .button { flex: initial; } .detail-side { display: flex; } .chart-controls { padding: 0 14px 10px; } .compare-controls { width: 100%; } .compare-controls .toggle-chip { flex: 1; } .advanced-grid { left: 0; right: auto; } .chart-area { min-height: 0; padding-bottom: 8px; } }
@media (max-width: 520px) { .chart-area :deep(.axis-labels) { font-size: 20px; } }
</style>



