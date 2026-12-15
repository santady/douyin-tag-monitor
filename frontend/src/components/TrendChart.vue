<script lang="ts">
import type { ChartSeries as ChartSeriesInput } from '@/types'
import { hourSlotTs } from '@/domain/timeseries'

export interface ChartDomain {
  min: number
  max: number
  ticks: number[]
}
export interface PointSelection {
  seriesId: string
  ts: number
  value: number
}
export function niceTicks(min: number, max: number, count = 5): number[] {
  if (!Number.isFinite(min) || !Number.isFinite(max)) return [0, 1]
  let low = Math.min(min, max)
  let high = Math.max(min, max)
  if (low === high) {
    const padding = Math.abs(low) * 0.1 || 1
    low -= padding
    high += padding
  }
  const rough = (high - low) / Math.max(1, count - 1)
  const magnitude = 10 ** Math.floor(Math.log10(rough))
  const normalized = rough / magnitude
  const step = (normalized <= 1 ? 1 : normalized <= 2 ? 2 : normalized <= 2.5 ? 2.5 : normalized <= 5 ? 5 : 10) * magnitude
  if (!Number.isFinite(step) || step <= 0) return [low, high]
  const start = Math.floor(low / step) * step
  const end = Math.ceil(high / step) * step
  const ticks: number[] = []
  for (let value = start; value <= end + step * 0.001; value += step) {
    ticks.push(Number(value.toPrecision(12)))
    if (ticks.length > 20) break
  }
  return ticks.length ? ticks : [0, 1]
}
export function buildDomains(series: readonly ChartSeriesInput[], yZero = false): {
  primary: ChartDomain
  secondary: ChartDomain
  hasSecondary: boolean
} {
  const populated = series.filter((item) => item.points.length > 0)
  const allSecondary = series.length > 0 && series.every((item) => item.secondary)
  const hasSecondary = !allSecondary && series.some((item) => item.secondary)
  const makeDomain = (items: readonly ChartSeries[]): ChartDomain => {
    const values = items.flatMap((item) => item.points.map((point) => point.value)).filter(Number.isFinite)
    if (!values.length) return { min: 0, max: 1, ticks: [0, 1] }
    let min = Math.min(...values)
    let max = Math.max(...values)
    if (yZero) {
      min = Math.min(0, min)
      max = Math.max(0, max)
    }
    const ticks = niceTicks(min, max)
    return { min: ticks[0], max: ticks[ticks.length - 1], ticks }
  }
  return {
    primary: makeDomain(hasSecondary ? populated.filter((item) => !item.secondary) : populated),
    secondary: hasSecondary ? makeDomain(populated.filter((item) => item.secondary)) : { min: 0, max: 1, ticks: [0, 1] },
    hasSecondary,
  }
}
export function nearestPoint(series: readonly ChartSeries[], ts: number): PointSelection | null {
  if (!Number.isFinite(ts)) return null
  let nearest: PointSelection | null = null
  let distance = Infinity
  for (const item of series) {
    for (const point of item.points) {
      if (!Number.isFinite(point.ts) || !Number.isFinite(point.value)) continue
      const nextDistance = Math.abs(point.ts - ts)
      if (nextDistance < distance) {
        distance = nextDistance
        nearest = { seriesId: item.id, ts: point.ts, value: point.value }
      }
    }
  }
  return nearest
}

const BAR_STEPS = [60, 300, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800]

// 自然日分桶：键 = 样本所在自然日的 24 点（次日 0 点）。归档到整点后恰好 0 点的样本
// （0 点档，含 :01 采集）算前一天收盘，键就是这个 0 点
function naturalDayBucket(ts: number): number {
  const slot = hourSlotTs(ts)
  const date = new Date(slot * 1000)
  date.setHours(0, 0, 0, 0)
  const dayStart = date.getTime() / 1000
  return slot === dayStart ? dayStart : dayStart + 86400
}

const NICE_TIME_STEPS = [3600, 2 * 3600, 3 * 3600, 6 * 3600, 12 * 3600, 86400, 2 * 86400, 3 * 86400, 7 * 86400, 14 * 86400]

// 横轴刻度取整点/午夜对齐的「漂亮时间」，不用数据采样时刻（HH:01）当刻度
export function niceTimeTicks(from: number, to: number, target = 5): number[] {
  const span = to - from
  if (!(span > 0) || !Number.isFinite(from) || !Number.isFinite(to)) return []
  const step = NICE_TIME_STEPS.find(candidate => span / candidate <= target) ?? NICE_TIME_STEPS[NICE_TIME_STEPS.length - 1]
  const origin = new Date(from * 1000)
  origin.setMinutes(0, 0, 0)
  if (step >= 86400) origin.setHours(0, 0, 0, 0)
  let cursor = origin.getTime() / 1000
  while (cursor < from) cursor += step
  const ticks: number[] = []
  for (let ts = cursor; ts <= to + 1; ts += step) ticks.push(ts)
  return ticks
}

// 文本宽度估算（0.62em 西文 / 1em 全角），线尾直标与轴刻度边距共用一个口径
export function estTextWidth(text: string, font: number): number {
  let width = 0
  for (const char of text) width += char.charCodeAt(0) > 255 ? font : font * 0.62
  return width
}

// 轴边距下限：刻度文本要完整留在画布内。520px 以下轴字号升到 20px 后，
// 固定 62/78 的左边距装不下「1,000 万」这类标签，数字会被左边裁掉（2026-12-02）。
export function fitAxisMargin(texts: readonly string[], font: number, base: number): number {
  let width = 0
  for (const text of texts) width = Math.max(width, estTextWidth(text, font))
  return Math.max(base, Math.ceil(width) + 20)
}

type BucketPoint = { ts: number; value: number; sourceTs?: number }
type BucketedSeries<T extends { points: readonly BucketPoint[] }> = Omit<T, 'points'> & {
  points: (T['points'][number] & BucketPoint)[]
}

export function bucketBarSeries<T extends { points: readonly BucketPoint[] }>(
  input: readonly T[],
  maxPoints = 56,
  stepSeconds = 0,
  aggregate: 'sum' | 'last' = 'last',
): BucketedSeries<T>[] {
  const limit = Number.isFinite(maxPoints) ? Math.max(8, Math.min(120, Math.floor(maxPoints))) : 56
  const clean = input.map(item => ({
    ...item,
    points: item.points
      .filter(point => Number.isFinite(point.ts) && Number.isFinite(point.value))
      .slice()
      .sort((a, b) => a.ts - b.ts),
  }))
  const timestamps = [...new Set(clean.flatMap(item => item.points.map(point => point.ts)))]
  if (!timestamps.length) return clean as BucketedSeries<T>[]
  const addBucket = (
    buckets: Map<number, { ts: number; value: number; sourceTs: number }>,
    ts: number,
    value: number,
    sourceTs: number,
  ): void => {
    const previous = buckets.get(ts)
    buckets.set(ts, {
      ts,
      value: aggregate === 'sum' ? (previous?.value ?? 0) + value : value,
      sourceTs,
    })
  }
  const explicitStep = Number.isFinite(stepSeconds) && stepSeconds > 0 ? stepSeconds : 0
  if (explicitStep) {
    const anchor = timestamps[timestamps.length - 1]
    // 24 小时柱按自然日 0–24 点分桶（不从锚点滚动）：键记在当天 24 点，
    // 恰好落在 0 点的样本（截至 24:00 的增量、0 点收盘读数）归给前一天
    const dayAligned = explicitStep === 86400
    return clean.map(item => {
      const buckets = new Map<number, { ts: number; value: number; sourceTs: number }>()
      for (const point of item.points) {
        const bucketTs = dayAligned ? naturalDayBucket(point.ts) : anchor - Math.floor((anchor - point.ts) / explicitStep) * explicitStep
        addBucket(buckets, bucketTs, point.value, point.ts)
      }
      return { ...item, points: [...buckets.values()].sort((a, b) => a.ts - b.ts) } as BucketedSeries<T>
    })
  }
  if (timestamps.length <= limit) return clean as BucketedSeries<T>[]
  const span = timestamps[timestamps.length - 1] - timestamps[0]
  const autoStep = BAR_STEPS.find(candidate => candidate >= span / limit) ?? Math.max(60, Math.ceil(span / limit))
  return clean.map(item => {
    const buckets = new Map<number, { ts: number; value: number; sourceTs: number }>()
    for (const point of item.points) {
      // 桶成员关系仍是 [start, start+step)，但键记在右端 start+step（与显式分桶一致），
      // 这样柱体统一按 [ts-step, ts) 对齐真实时段；分桶归属与原来完全一致，跨系列仍共享桶
      const ts = Math.floor(point.ts / autoStep) * autoStep + autoStep
      addBucket(buckets, ts, point.value, point.ts)
    }
    return { ...item, points: [...buckets.values()].sort((a, b) => a.ts - b.ts) } as BucketedSeries<T>
  })
}
</script>

<script setup lang="ts">
import { computed, nextTick, ref, useId } from 'vue'
import { compactNumber, formatDateTime, formatNumber, type NumberUnit } from '@/domain'
import { downloadSvgAsPng } from '@/domain/chartExport'
import type { ChartSeries, Platform } from '@/types'

const props = withDefaults(defineProps<{
  series: ChartSeries[]
  mode?: 'line' | 'bar'
  height?: number
  valueSuffix?: string
  valueUnit?: NumberUnit
  showLegend?: boolean
  yZero?: boolean
  barStepHours?: number
  barAggregate?: 'sum' | 'last'
  domainFrom?: number | null
  domainTo?: number | null
  axisLabel?: string
  /** 缺采时段（秒区间），画成灰底斜纹带，避免把断档误读成增量为 0 */
  gapBands?: { from: number; to: number }[]
  /** 峰值/里程碑标注 */
  annotations?: { ts: number; value: number; text: string }[]
  /** 聚焦某条线时其余线淡出 */
  focusId?: string | null
  /** 允许在图上拖选时间段 */
  selectable?: boolean
  /** 横轴按相对开播时间显示（domain 为相对秒） */
  xAxisMode?: 'time' | 'relative'
}>(), {
  mode: 'line',
  height: 300,
  valueSuffix: '',
  valueUnit: 'auto',
  showLegend: true,
  yZero: false,
  barStepHours: 0,
  barAggregate: 'last',
  domainFrom: null,
  domainTo: null,
  axisLabel: '',
  gapBands: () => [],
  annotations: () => [],
  focusId: null,
  selectable: false,
  xAxisMode: 'time',
})

const emit = defineEmits<{
  (event: 'point-select', payload: PointSelection): void
  (event: 'range-select', payload: { from: number; to: number }): void
  (event: 'legend-select', id: string): void
}>()

// 导出图不显示峰值标注（用户 2026-12-12：导出图片上不用显示峰值）
const exporting = ref(false)
async function exportPng(filename: string, title = ''): Promise<boolean> {
  if (!svgRef.value) return false
  exporting.value = true
  try {
    await nextTick()
    return await downloadSvgAsPng(svgRef.value, filename, {
      title,
      hideAnnotations: true,
      legend: series.value.map(item => ({ name: item.exportLabel || item.tagLabel || item.name, color: item.color, dashed: item.dashed })),
    })
  } finally {
    exporting.value = false
  }
}
defineExpose({ exportPng })

interface DisplayPoint { ts: number; value: number; sourceTs?: number }
interface DisplaySeries {
  id: string
  name: string
  platform: Platform
  points: DisplayPoint[]
  color: string
  dashed: boolean
  secondary: boolean
  tagLabel?: string
  exportLabel?: string
}
const WIDTH = 800
const HALF_DAY = 12 * 60 * 60
const palette = ['var(--trend-amber, #c98628)', 'var(--trend-coral, #d66b57)', 'var(--trend-teal, #247c73)', 'var(--trend-gold, #aa7430)']
const instructionId = useId()
const svgRef = ref<SVGSVGElement | null>(null)
const active = ref<PointSelection | null>(null)
const pinned = ref(false)
/** 指针在图表里的 viewBox x，用于把提示框放到指针的另一侧，避免盖住正在看的那半边 */
const pointerX = ref<number | null>(null)
// 拖选时间段：按下记起点、拖动出选框、松手才发事件，避免和单击取点互相打架
const brushStartX = ref<number | null>(null)
const brushEndX = ref<number | null>(null)
const brushMoved = ref(false)
const suppressClick = ref(false)
const brushRect = computed(() => {
  if (brushStartX.value == null || brushEndX.value == null || !brushMoved.value) return null
  const from = Math.min(brushStartX.value, brushEndX.value)
  const to = Math.max(brushStartX.value, brushEndX.value)
  return { x: from, width: Math.max(1, to - from) }
})
function chartXOf(clientX: number): number {
  const rect = svgRef.value?.getBoundingClientRect()
  if (!rect?.width) return margin.value.left
  return Math.max(margin.value.left, Math.min(WIDTH - margin.value.right, (clientX - rect.left) / rect.width * WIDTH))
}
function onPointerDown(event: PointerEvent): void {
  if (!props.selectable || event.button !== 0) return
  brushStartX.value = chartXOf(event.clientX)
  brushEndX.value = brushStartX.value
  brushMoved.value = false
}
function onPointerUp(): void {
  if (brushStartX.value == null) return
  const from = Math.min(brushStartX.value, brushEndX.value ?? brushStartX.value)
  const to = Math.max(brushStartX.value, brushEndX.value ?? brushStartX.value)
  const moved = brushMoved.value
  brushStartX.value = null
  brushEndX.value = null
  brushMoved.value = false
  if (!moved) return
  suppressClick.value = true
  const [start, end] = timeExtent.value
  const seconds = (x: number): number => start + (x - margin.value.left) / plotWidth.value * (end - start)
  emit('range-select', { from: seconds(from), to: seconds(to) })
}
/** 聚焦模式：非聚焦的曲线淡出，不参与视觉竞争 */
function seriesOpacity(id: string): number | undefined {
  return props.focusId ? (props.focusId === id ? 1 : 0.2) : undefined
}
const chartHeight = computed(() => Number.isFinite(props.height) ? Math.max(160, Math.min(600, props.height)) : 300)
const isShort = computed(() => timestamps.value.length === 1)
// 轴字号跟 CSS 里的 @media (max-width: 520px) 保持一致（20px / 12px），
// 边距按实际刻度文本宽度算，避免窄屏下数字被裁出画布
const axisFont = computed(() => (typeof window !== 'undefined' && window.innerWidth <= 520 ? 20 : 12))
const axisTickTexts = computed(() => {
  const fmt = (tick: number) => `${compactNumber(tick, 1, props.valueUnit)}${props.valueSuffix}`
  return {
    primary: domains.value.primary.ticks.map(fmt),
    secondary: domains.value.secondary.ticks.map(fmt),
  }
})
// 线尾标签带宽度按最长的一条估算：中文按整字宽、ASCII 按 0.58 字宽。
// 固定 64px 只够写「12-11」，标签带上主题名后会被画布裁掉。
function approxLabelWidth(text: string, font: number): number {
  let w = 0
  for (const ch of text) w += ch.charCodeAt(0) > 255 ? font : font * 0.58
  return w
}
function tagFontSize(): number {
  // 用户 2026-12-12：标签偏大，缩小一档
  return typeof window !== 'undefined' && window.innerWidth <= 520 ? 13 : 11
}
function lineTagBand(): number {
  if (!hasLineTags.value) return 0
  const font = tagFontSize()
  const longest = series.value
    .filter((item) => item.points.length > 0)
    .reduce((max, item) => Math.max(
      max,
      // 线尾标签实际只写 tagLabel（不带「· 周六」），留白按它算，右侧不至于空太多
      approxLabelWidth(item.tagLabel || item.name, font),
    ), 0)
  return Math.max(64, Math.min(280, Math.ceil(longest + 18)))
}
const margin = computed(() => ({
  left: fitAxisMargin(axisTickTexts.value.primary, axisFont.value, props.valueUnit === 'wan' ? 78 : 62),
  // 多线折线图在右侧留一条标签带：线尾直标写在终点右侧，永远不压在曲线上
  right: domains.value.hasSecondary ? fitAxisMargin(axisTickTexts.value.secondary, axisFont.value, 66) : (hasLineTags.value ? lineTagBand() : 24),
  top: isShort.value ? 42 : 24,
  bottom: 44,
}))
const marginLeft = computed(() => margin.value.left)
const marginRight = computed(() => margin.value.right)
const marginTop = computed(() => margin.value.top)
const plotWidth = computed(() => WIDTH - margin.value.left - margin.value.right)
const plotHeight = computed(() => chartHeight.value - margin.value.top - margin.value.bottom)
const plotBottom = computed(() => margin.value.top + plotHeight.value)

const sourceSeries = computed<DisplaySeries[]>(() => props.series.map((item, index) => ({
  id: item.id,
  name: item.name,
  platform: item.platform,
  points: item.points
    .filter((point) => Number.isFinite(point.ts) && Number.isFinite(point.value))
    .slice()
    .sort((a, b) => a.ts - b.ts),
  color: item.color || palette[index % palette.length],
  dashed: Boolean(item.dashed),
  secondary: Boolean(item.secondary),
  tagLabel: item.tagLabel,
  exportLabel: item.exportLabel,
})))
const bucketStepSeconds = computed(() => {
  const hours = Number.isFinite(props.barStepHours) ? props.barStepHours : 0
  return hours > 1 ? hours * 3600 : 0
})
const barStepText = computed(() => bucketStepSeconds.value === 86400 ? '自然日（0–24 点）' : `每根柱 ${props.barStepHours} 小时`)
const series = computed<DisplaySeries[]>(() => props.mode === 'bar'
  ? bucketBarSeries(sourceSeries.value, 56, bucketStepSeconds.value, props.barAggregate)
  : sourceSeries.value)
const domains = computed(() => buildDomains(props.mode === 'bar' ? series.value : props.series, props.yZero || props.mode === 'bar'))
// 多线折线对比时才需要线尾直标（同时也是右侧留白带开启的条件）
const hasLineTags = computed(() => props.mode === 'line' && series.value.filter((item) => item.points.length > 0).length > 1)
const hasData = computed(() => series.value.some((item) => item.points.length > 0))
// 时间轴刻度与柱宽按主线算：叠加对照主题/跨平台曲线时，别的线的起止时间不参与横轴
const timestamps = computed(() => {
  const main = series.value.find((item) => item.id === 'main')
  const scope = main && main.points.length ? main.points : series.value.flatMap((item) => item.points)
  return [...new Set(scope.map((point) => point.ts))].sort((a, b) => a - b)
})
// 显式指定横轴范围（例如「对比昨天」固定为当天 0 点→24 点），避免轴的右端缩到最新采样时刻
const fixedDomain = computed<[number, number] | null>(() => {
  const from = props.domainFrom
  const to = props.domainTo
  if (!Number.isFinite(from) || !Number.isFinite(to)) return null
  return (to as number) > (from as number) ? [from as number, to as number] : null
})
const timeExtent = computed<[number, number]>(() => {
  if (fixedDomain.value) return fixedDomain.value
  if (!timestamps.value.length) return [0, 1]
  if (timestamps.value.length === 1) return [timestamps.value[0] - HALF_DAY, timestamps.value[0] + HALF_DAY]
  return [timestamps.value[0], timestamps.value[timestamps.value.length - 1]]
})
const xTicks = computed(() => {
  // 刻度密度：24 小时轴取 9 档（正好每 3 小时一个整点）；带日期的刻度更宽，只取 7 档免得挤
  // 对照日整段 24 小时轴也走这条，保证两边刻度一致
  const tickTarget = (from: number, to: number): number => (to - from <= 86400 + 60 ? 9 : 7)
  if (fixedDomain.value) return niceTimeTicks(fixedDomain.value[0], fixedDomain.value[1], tickTarget(fixedDomain.value[0], fixedDomain.value[1]))
  // 折线取整点/午夜对齐的漂亮刻度；柱状按分桶键出刻度（柱心位置），保证和柱位对齐
  if (props.mode !== 'bar') return niceTimeTicks(timeExtent.value[0], timeExtent.value[1], tickTarget(timeExtent.value[0], timeExtent.value[1]))
  const count = timestamps.value.length
  const candidates = count <= 5
    ? timestamps.value
    : Array.from({ length: 5 }, (_, index) => timestamps.value[Math.round(index * (count - 1) / 4)])
  const minGap = timeExtent.value[1] - timeExtent.value[0] <= 2 * 24 * 60 * 60 ? 58 : 104
  const picked: number[] = []
  for (const ts of candidates) {
    if (!picked.length || xForTs(ts) - xForTs(picked[picked.length - 1]) >= minGap) picked.push(ts)
  }
  const last = candidates[candidates.length - 1]
  if (last != null && last !== picked[picked.length - 1]) {
    if (picked.length > 1 && xForTs(last) - xForTs(picked[picked.length - 1]) < minGap) picked[picked.length - 1] = last
    else picked.push(last)
  }
  return picked
})
const tickFormat = computed(() => {
  const [start, end] = timeExtent.value
  const shortSpan = end - start <= 2 * 24 * 60 * 60
  return (ts: number) => {
    // 开播日对齐时，横轴是相对开播的小时偏移（0 = 开播，负数是预热）
    if (props.xAxisMode === 'relative') {
      const totalHours = Math.round(ts / 3600)
      if (totalHours === 0) return '开播'
      if (totalHours < 0) return `前${Math.abs(totalHours)}h`
      const day = Math.floor(totalHours / 24) + 1
      const hour = totalHours % 24
      return hour === 0 ? `第${day}天` : `${day}天${hour}时`
    }
    // 24 小时整轴时右端点显示 24，而不是回到 0（用户 2026-12-12：只写整点，不写分钟）
    if (shortSpan && Math.abs(end - start - 24 * 60 * 60) < 60 && ts === end) return '24'
    // 刻度文案按归档钟点显示整点小时数，不暴露采样时刻的 HH:01 碎片
    const slot = hourSlotTs(ts)
    const hours = new Date(slot * 1000).getHours()
    if (shortSpan) return String(hours)
    const dateLabel = formatDateTime(slot).slice(5, 10)
    return hours === 0 ? dateLabel : `${dateLabel} ${hours}`
  }
})
const bandWidth = computed(() => {
  if (!timestamps.value.length) return plotWidth.value
  // 固定横轴时柱宽按时间算（每小时一格），柱位按「时段右端 - 一格」落到轴上（见 barGeometry），
  // 0 点/24 点刻度才不会挤在一起，24 点档也落在最后一格内
  if (props.mode === 'bar' && fixedDomain.value) {
    const [start, end] = fixedDomain.value
    const step = bucketStepSeconds.value || 3600
    return plotWidth.value * step / (end - start)
  }
  return plotWidth.value / timestamps.value.length
})
const activeIsSecondary = computed(() => {
  const item = series.value.find((entry) => entry.id === active.value?.seriesId)
  return domains.value.hasSecondary && Boolean(item?.secondary)
})
const tooltipRows = computed(() => {
  if (!active.value) return []
  return series.value.flatMap((item) => {
    // 各条线的采样分钟不完全一致（对照日按钟点回填、采集器也会漂几分钟），
    // 必须按就近匹配取值，否则同一时刻只认得出主线一条
    const point = pointNear(item, active.value!.ts)
    return point ? [{ series: item, point }] : []
  })
})
const activeSourceTs = computed(() => tooltipRows.value[0]?.point.sourceTs ?? active.value?.ts)
const pointerChartX = computed(() => pointerX.value ?? (active.value ? xForTs(active.value.ts) : WIDTH / 2))
const tooltipStyle = computed<{ left?: string; right?: string }>(() => {
  const pct = Math.max(0, Math.min(100, pointerChartX.value / WIDTH * 100))
  const gap = 12
  // 右半屏以指针为右边界、把面板翻到左侧；左半屏反过来。面板宽度由 --tip-width 控制。
  if (pct > 50) return { right: `min(calc(${(100 - pct).toFixed(2)}% + ${gap}px), calc(100% - var(--tip-width) - 0.5rem))` }
  return { left: `min(calc(${pct.toFixed(2)}% + ${gap}px), calc(100% - var(--tip-width) - 0.5rem))` }
})
const activeSummary = computed(() => {
  if (!active.value) return ''
  const values = tooltipRows.value.map(({ series: item, point }) => `${item.tagLabel || item.name} ${formatNumber(point.value, 0, props.valueUnit)}${props.valueSuffix}`).join('，')
  return `${formatDateTime(activeSourceTs.value)}，${values}`
})
// 同刻对比：提示框里除了各自的值，再给出与主轴第一条线的差，省得自己心算
const tooltipBase = computed(() => tooltipRows.value.find((row) => !row.series.secondary) ?? tooltipRows.value[0] ?? null)
function tooltipDelta(item: DisplaySeries, point: DisplayPoint): string {
  const base = tooltipBase.value
  if (!base || base.series.id === item.id || item.secondary !== base.series.secondary) return ''
  const diff = point.value - base.point.value
  if (!Number.isFinite(diff) || Math.abs(diff) < 1e-9) return ''
  return `${diff > 0 ? '+' : '−'}${formatNumber(Math.abs(diff), 0, props.valueUnit)}${props.valueSuffix}`
}

function xForTs(ts: number): number {
  if (props.mode === 'bar') {
    if (fixedDomain.value) {
      const [start, end] = fixedDomain.value
      return margin.value.left + (ts - start) / (end - start) * plotWidth.value
    }
    const index = timestamps.value.indexOf(ts)
    return margin.value.left + (Math.max(0, index) + 0.5) * bandWidth.value
  }
  const [start, end] = timeExtent.value
  return margin.value.left + (ts - start) / (end - start) * plotWidth.value
}
function yForValue(value: number, secondary: boolean): number {
  const domain = secondary && domains.value.hasSecondary ? domains.value.secondary : domains.value.primary
  return margin.value.top + (domain.max - value) / (domain.max - domain.min) * plotHeight.value
}
/** 单调三次 Hermite（Fritsch–Carlson）：曲线过每个数据点且不会在两点之间过冲，
 *  尖峰/谷底保持原值，不会像 Catmull-Rom 那样把峰值抬高出实际数据。 */
function smoothPath(points: Array<{ x: number; y: number }>): string {
  const n = points.length
  if (!n) return ''
  if (n === 1) return `M${points[0].x.toFixed(2)},${points[0].y.toFixed(2)}`
  const dx: number[] = []
  const slope: number[] = []
  for (let i = 0; i < n - 1; i++) {
    dx[i] = points[i + 1].x - points[i].x || 1e-6
    slope[i] = (points[i + 1].y - points[i].y) / dx[i]
  }
  const tangent: number[] = new Array(n)
  tangent[0] = slope[0]
  tangent[n - 1] = slope[n - 2]
  for (let i = 1; i < n - 1; i++) {
    if (slope[i - 1] * slope[i] <= 0) {
      tangent[i] = 0
    } else {
      const w1 = 2 * dx[i] + dx[i - 1]
      const w2 = dx[i] + 2 * dx[i - 1]
      tangent[i] = (w1 + w2) / (w1 / slope[i - 1] + w2 / slope[i])
    }
  }
  let d = `M${points[0].x.toFixed(2)},${points[0].y.toFixed(2)}`
  for (let i = 0; i < n - 1; i++) {
    const x0 = points[i].x
    const y0 = points[i].y
    const x1 = points[i + 1].x
    const y1 = points[i + 1].y
    const h = (x1 - x0) / 3
    d += ` C${(x0 + h).toFixed(2)},${(y0 + tangent[i] * h).toFixed(2)}`
      + ` ${(x1 - h).toFixed(2)},${(y1 - tangent[i + 1] * h).toFixed(2)}`
      + ` ${x1.toFixed(2)},${y1.toFixed(2)}`
  }
  return d
}
function linePath(item: DisplaySeries): string {
  return smoothPath(item.points.map((point) => ({
    x: xForTs(point.ts),
    y: yForValue(point.value, item.secondary),
  })))
}
// 同一横坐标上的取值：允许半档偏差。折线最常见差几分钟（对照日按钟点回填），
// 柱状差一整个桶就说明那天缺数据，不该拿隔壁桶顶替
const toleranceMs = computed(() => Math.min(bucketStepSeconds.value || 3600, 3600) * 500)
function pointNear(item: DisplaySeries, ts: number): DisplayPoint | null {
  let best: DisplayPoint | null = null
  let bestDiff = Infinity
  for (const point of item.points) {
    const diff = Math.abs(point.ts - ts)
    if (diff < bestDiff) { bestDiff = diff; best = point }
  }
  return best && bestDiff <= toleranceMs.value ? best : null
}
function barGeometry(item: DisplaySeries, ts: number): { x: number; y: number; width: number; height: number } | null {
  const index = series.value.findIndex((entry) => entry.id === item.id)
  const point = pointNear(item, ts)
  if (!point) return null
  const groupWidth = Math.min(54, bandWidth.value * 0.72)
  const slotWidth = groupWidth / Math.max(1, series.value.length)
  const width = Math.max(0.75, slotWidth - Math.min(2, slotWidth * 0.25))
  const value = point.value
  const domain = item.secondary && domains.value.hasSecondary ? domains.value.secondary : domains.value.primary
  const zero = Math.max(domain.min, Math.min(domain.max, 0))
  const valueY = yForValue(value, item.secondary)
  const zeroY = yForValue(zero, item.secondary)
  const offset = fixedDomain.value ? (bandWidth.value - groupWidth) / 2 : -groupWidth / 2
  // 固定横轴时桶记在时段右端（增量 = 截至 ts 的那一小时）：柱体要向左占满 [ts-step, ts) 这一格，
  // 才和折线该点代表的真实时段一致；否则整排柱右移一格，24 点档还会溢出轴外被裁掉。
  const shift = fixedDomain.value ? bandWidth.value : 0
  return {
    x: xForTs(ts) - shift + offset + index * (groupWidth / Math.max(1, series.value.length)),
    y: Math.min(valueY, zeroY),
    width,
    height: Math.max(1, Math.abs(zeroY - valueY)),
  }
}
function xAnchor(ts: number): 'start' | 'middle' | 'end' {
  const x = xForTs(ts)
  return x < margin.value.left + 32 ? 'start' : x > WIDTH - margin.value.right - 32 ? 'end' : 'middle'
}
const barLabelFont = computed(() => (typeof window !== 'undefined' && window.innerWidth <= 520 ? 18 : 11))
// 柱形图数据标注：柱顶上方显示数值，但只在「空间足够」时出现——
// 横向要塞得进本柱配宽（估文字宽度），纵向柱顶上方要留得下一行字。
function barLabel(item: DisplaySeries, ts: number): { x: number; y: number; text: string } | null {
  const point = pointNear(item, ts)
  if (!point || !Number.isFinite(point.value)) return null
  const geo = barGeometry(item, ts)
  if (!geo) return null
  const text = `${compactNumber(point.value, 1, props.valueUnit)}${props.valueSuffix}`
  const font = barLabelFont.value
  if (text.length * font * 0.56 > geo.width) return null
  if (geo.y - 4 - font * 0.85 < margin.value.top + 1) return null
  return { x: geo.x + geo.width / 2, y: geo.y - 4, text }
}

// 每条线的形状标识：圆/方/三角/菱形轮换，多线重叠、交叉时也能分清谁是谁
const MARKER_SHAPES = ['circle', 'square', 'triangle', 'diamond'] as const
type MarkerShape = (typeof MARKER_SHAPES)[number]
function markerShape(index: number): MarkerShape {
  return MARKER_SHAPES[index % MARKER_SHAPES.length]
}
function markerPath(shape: MarkerShape, x: number, y: number, r: number): string {
  if (shape === 'square') return `M${x - r},${y - r} h${2 * r} v${2 * r} h${-2 * r} Z`
  if (shape === 'triangle') return `M${x},${y - r * 1.25} L${x + r * 1.15},${y + r * 0.85} L${x - r * 1.15},${y + r * 0.85} Z`
  if (shape === 'diamond') return `M${x},${y - r * 1.3} L${x + r * 1.3},${y} L${x},${y + r * 1.3} L${x - r * 1.3},${y} Z`
  return ''
}
function visiblePoints(item: DisplaySeries): DisplayPoint[] {
  return item.points.filter((point) => item.points.length <= 16 || point.ts === active.value?.ts)
}

// 线尾直标：多条线对比时，在每条线末端直接写系列名，不用来回对照图例
const tagFont = computed(() => tagFontSize())
interface LineTag { id: string; x: number; y: number; anchor: 'start' | 'end'; text: string; color: string }
const lineTags = computed<LineTag[]>(() => {
  if (!hasLineTags.value) return []
  const font = tagFont.value
  const top = margin.value.top + font * 0.9
  const bottom = plotBottom.value - 3
  // 只有一档数据（例如刚过 0 点、当天还没采到第二个点）的线不标线尾：
  // 还没有走势，标签只会孤零零挂在 0 点位置（用户 2026-12-13）
  const items = series.value.filter((item) => item.points.length > 1)
  // 基准位置紧贴各自的线尾：水平只留 5px，垂直与终点同高
  const tags: LineTag[] = items.map((item) => {
    const last = item.points[item.points.length - 1]
    const endX = xForTs(last.ts)
    const endY = yForValue(last.value, item.secondary)
    return {
      id: item.id,
      x: endX + 5,
      y: endY,
      anchor: 'start' as const,
      text: item.tagLabel || item.name,
      color: item.color,
    }
  })
  // 全部标签统一「直标在各自线尾右侧」，与终点同一水平线，不做上下避让（用户 2026-12-13）
  tags.sort((a, b) => a.y - b.y)
  // 2) 只让「横向位置相近」的标签互相错开，其余各贴各的线
  const gap = font + 4
  for (let i = 0; i < tags.length; i += 1) {
    for (let j = i + 1; j < tags.length; j += 1) {
      if (Math.abs(tags[i].x - tags[j].x) > 80) continue
      if (Math.abs(tags[i].y - tags[j].y) >= gap) continue
      const [upper, lower] = tags[i].y <= tags[j].y ? [tags[i], tags[j]] : [tags[j], tags[i]]
      lower.y = upper.y + gap
    }
  }
  for (const tag of tags) tag.y = Math.max(top, Math.min(bottom, tag.y))
  // 2) 底部回拉，避免最后一个标签被挤出绘图区
  if (tags.length && tags[tags.length - 1].y > bottom) {
    for (let index = tags.length - 1; index >= 0; index -= 1) {
      const ceil = index === tags.length - 1 ? bottom : tags[index + 1].y - gap
      tags[index].y = Math.min(tags[index].y, ceil)
    }
  }
  for (const tag of tags) tag.y = Math.max(top, Math.min(bottom, tag.y))
  return tags
})
function pickPointer(clientX: number): PointSelection | null {
  const rect = svgRef.value?.getBoundingClientRect()
  if (!rect || !rect.width || !hasData.value) return null
  const x = Math.max(margin.value.left, Math.min(WIDTH - margin.value.right, (clientX - rect.left) / rect.width * WIDTH))
  if (props.mode === 'bar') {
    const index = Math.max(0, Math.min(timestamps.value.length - 1, Math.floor((x - margin.value.left) / bandWidth.value)))
    return nearestPoint(series.value, timestamps.value[index])
  }
  const [start, end] = timeExtent.value
  return nearestPoint(series.value, start + (x - margin.value.left) / plotWidth.value * (end - start))
}
function trackPointer(clientX: number): void {
  const rect = svgRef.value?.getBoundingClientRect()
  if (rect?.width) pointerX.value = Math.max(0, Math.min(WIDTH, (clientX - rect.left) / rect.width * WIDTH))
}
function onPointerMove(event: PointerEvent): void {
  trackPointer(event.clientX)
  if (brushStartX.value != null) {
    brushEndX.value = chartXOf(event.clientX)
    if (Math.abs(brushEndX.value - brushStartX.value) >= 6) brushMoved.value = true
    return
  }
  active.value = pickPointer(event.clientX)
}
function onClick(event: MouseEvent): void {
  if (suppressClick.value) {
    suppressClick.value = false
    return
  }
  const selection = pickPointer(event.clientX)
  if (!selection) return
  trackPointer(event.clientX)
  active.value = selection
  pinned.value = true
  svgRef.value?.focus({ preventScroll: true })
  emit('point-select', selection)
}
function clearSelection(): void {
  active.value = null
  pinned.value = false
  pointerX.value = null
}
function onKeydown(event: KeyboardEvent): void {
  if (!timestamps.value.length) return
  if (event.key === 'Escape') {
    clearSelection()
    return
  }
  if ((event.key === 'Enter' || event.key === ' ') && active.value) {
    event.preventDefault()
    emit('point-select', active.value)
    return
  }
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const current = active.value ? timestamps.value.indexOf(active.value.ts) : -1
  let index = current
  if (event.key === 'Home') index = 0
  else if (event.key === 'End') index = timestamps.value.length - 1
  else if (event.key === 'ArrowRight') index = current < 0 ? 0 : Math.min(timestamps.value.length - 1, current + 1)
  else index = current < 0 ? timestamps.value.length - 1 : Math.max(0, current - 1)
  active.value = nearestPoint(series.value, timestamps.value[index])
  if (active.value) pointerX.value = xForTs(active.value.ts)
}
</script>

<template>
  <section class="trend-chart" aria-label="趋势图">
    <div v-if="(showLegend && series.length) || axisLabel" class="legend-head">
      <ul v-if="showLegend && series.length" class="trend-legend" aria-label="图例">
        <li v-for="item in series" :key="item.id" :style="{ color: item.color }" :title="item.name" :class="{ dimmed: focusId && focusId !== item.id }" @click="emit('legend-select', item.id)">
          <span class="legend-sample" :class="{ dashed: item.dashed, bar: mode === 'bar' }" aria-hidden="true" />
          <span class="legend-name">{{ item.tagLabel || item.name }}</span>
          <span v-if="domains.hasSecondary && item.secondary" class="axis-badge">次轴</span>
        </li>
      </ul>
      <!-- 右上角标明纵轴口径：播放量 / 参与人数 / 浏览量… -->
      <span v-if="axisLabel" class="axis-unit">{{ axisLabel }}</span>
    </div>

    <div class="chart-stage">
      <svg
        ref="svgRef"
        class="trend-svg"
        :viewBox="`0 0 ${WIDTH} ${chartHeight}`"
        width="100%"
        role="group"
        aria-label="交互式趋势图"
        :aria-describedby="active ? `${instructionId} ${instructionId}-tooltip` : instructionId"
        tabindex="0"
        :class="{ selectable }"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="onPointerUp"
        @pointerleave="!pinned && brushStartX == null && clearSelection()"
        @pointercancel="brushStartX = null; clearSelection()"
        @click="onClick"
        @focus="active = active || (timestamps.length ? nearestPoint(series, timestamps[timestamps.length - 1]) : null)"
        @blur="clearSelection"
        @keydown="onKeydown"
      >
        <desc :id="instructionId">{{ mode === 'bar' ? (bucketStepSeconds ? `柱状模式按${barStepText}合并连续数据，${props.barAggregate === 'sum' ? '增量求和' : '总量取最后值'}。` : '柱状模式在数据过密时按时间分桶，显示每桶最后一次采样；切换折线可查看全部数据。') : '' }}悬停或轻触查看数值。聚焦后使用左右方向键浏览，Home 和 End 跳到两端，Escape 清除，回车选择数据点。</desc>
        <defs>
          <clipPath :id="`${instructionId}-plot`">
            <rect :x="marginLeft" :y="marginTop" :width="plotWidth" :height="plotHeight" rx="6" />
          </clipPath>
        </defs>

        <g v-if="!hasData" class="empty-state" role="status">
          <circle cx="400" :cy="chartHeight / 2 - 28" r="17" />
          <path :d="`M390 ${chartHeight / 2 - 20} L400 ${chartHeight / 2 - 28} L410 ${chartHeight / 2 - 20}`" />
          <text x="400" :y="chartHeight / 2 + 14" text-anchor="middle">暂无趋势数据</text>
          <text x="400" :y="chartHeight / 2 + 36" text-anchor="middle" class="empty-hint">选择主题或时间范围后，这里会显示变化</text>
        </g>

        <template v-else>
          <g class="grid" aria-hidden="true">
            <line v-for="tick in domains.primary.ticks" :key="`p-${tick}`" :x1="marginLeft" :x2="WIDTH - marginRight" :y1="yForValue(tick, false)" :y2="yForValue(tick, false)" />
            <line v-for="ts in xTicks" :key="`x-${ts}`" :y1="marginTop" :y2="plotBottom" :x1="xForTs(ts)" :x2="xForTs(ts)" />
          </g>
          <!-- 缺采时段：灰底斜纹带，明确告诉读者这里没有采到，而不是增量为 0 -->
          <g v-if="gapBands.length" class="gap-bands" aria-hidden="true">
            <rect
              v-for="(band, index) in gapBands"
              :key="`gap-${index}`"
              :x="xForTs(band.from)"
              :y="marginTop"
              :width="Math.max(2, xForTs(band.to) - xForTs(band.from))"
              :height="plotHeight"
              class="gap-band"
            />
          </g>
          <g class="axis-labels" aria-hidden="true">
            <text v-for="tick in domains.primary.ticks" :key="`pl-${tick}`" :x="marginLeft - 10" :y="yForValue(tick, false)" text-anchor="end" dominant-baseline="middle">
              {{ compactNumber(tick, 1, valueUnit) }}{{ valueSuffix }}<title>{{ formatNumber(tick, 0, valueUnit) }}{{ valueSuffix }}</title>
            </text>
            <template v-if="domains.hasSecondary">
              <text v-for="tick in domains.secondary.ticks" :key="`sl-${tick}`" :x="WIDTH - marginRight + 10" :y="yForValue(tick, true)" dominant-baseline="middle">
                {{ compactNumber(tick, 1, valueUnit) }}{{ valueSuffix }}<title>{{ formatNumber(tick, 0, valueUnit) }}{{ valueSuffix }}</title>
              </text>
              <text class="axis-name" :x="marginLeft" y="14">主轴</text>
              <text class="axis-name" :x="WIDTH - marginRight" y="14" text-anchor="end">次轴</text>
            </template>
            <text v-for="ts in xTicks" :key="`xl-${ts}`" :x="xForTs(ts)" :y="chartHeight - 17" :text-anchor="xAnchor(ts)">
              {{ tickFormat(ts) }}<title>{{ formatDateTime(ts) }}</title>
            </text>
          </g>

          <g v-if="isShort" class="short-state" role="status">
            <rect x="278" y="4" width="244" height="25" rx="12.5" />
            <text x="400" y="20" text-anchor="middle">单时间点 · 仅展示记录，不推断趋势</text>
          </g>

          <g :clip-path="`url(#${instructionId}-plot)`" aria-hidden="true">
            <g v-for="(item, index) in series" :key="item.id" :style="{ color: item.color, opacity: seriesOpacity(item.id) }" :class="['series', { active: active?.seriesId === item.id }]">
              <!-- 平时不画线上的数据点，只保留悬停时的高亮点（2026-12-11 用户要求去掉白点） -->
              <template v-if="mode === 'line'">
                <path v-if="item.points.length > 1" class="series-line" :d="linePath(item)" :stroke-dasharray="item.dashed ? '7 6' : undefined" fill="none" stroke="currentColor" />
                <template v-for="point in visiblePoints(item)" :key="point.ts">
                  <circle v-if="point.ts === active?.ts && markerShape(index) === 'circle'" class="series-point" :cx="xForTs(point.ts)" :cy="yForValue(point.value, item.secondary)" :r="5" fill="currentColor" />
                  <path v-else-if="point.ts === active?.ts" class="series-point" :d="markerPath(markerShape(index), xForTs(point.ts), yForValue(point.value, item.secondary), 5)" fill="currentColor" />
                </template>
              </template>
              <template v-else v-for="ts in timestamps" :key="`${item.id}-${ts}`">
                <rect v-if="barGeometry(item, ts)" class="series-bar" v-bind="barGeometry(item, ts)!" :rx="Math.min(3, barGeometry(item, ts)!.width / 3)" fill="currentColor" />
                <text v-if="barLabel(item, ts)" class="bar-label" :x="barLabel(item, ts)!.x" :y="barLabel(item, ts)!.y" text-anchor="middle">{{ barLabel(item, ts)!.text }}</text>
              </template>
            </g>

            <g v-if="active" class="crosshair" aria-hidden="true">
              <line class="crosshair-line" :x1="xForTs(active.ts)" :x2="xForTs(active.ts)" :y1="marginTop" :y2="plotBottom" />
              <line v-if="mode === 'line'" class="crosshair-line horizontal" :x1="marginLeft" :x2="WIDTH - marginRight" :y1="yForValue(active.value, activeIsSecondary)" :y2="yForValue(active.value, activeIsSecondary)" />
              <!-- 悬停时每一层都打点，别只标被选中的那条线 -->
              <template v-if="mode === 'line'">
                <circle
                  v-for="row in tooltipRows"
                  :key="row.series.id"
                  :cx="xForTs(row.point.ts)"
                  :cy="yForValue(row.point.value, row.series.secondary)"
                  r="4"
                  :style="{ color: row.series.color }"
                  fill="currentColor"
                />
              </template>
            </g>
            <!-- 拖选时间段：松手后把区间抛给页面，页面转成日期范围 -->
            <rect v-if="brushRect" class="brush-rect" :x="brushRect.x" :y="marginTop" :width="brushRect.width" :height="plotHeight" rx="4" />
            <!-- 峰值 / 里程碑：竖线拉到曲线，点上打点、上方写文案 -->
            <g v-if="annotations.length && !exporting" class="annotations" aria-hidden="true">
              <g v-for="(item, index) in annotations" :key="`anno-${index}`">
                <line :x1="xForTs(item.ts)" :x2="xForTs(item.ts)" :y1="yForValue(item.value, false)" :y2="marginTop" class="annotation-line" />
                <circle :cx="xForTs(item.ts)" :cy="yForValue(item.value, false)" r="3.2" class="annotation-dot" />
                <text :x="xForTs(item.ts)" :y="Math.max(marginTop + 11, yForValue(item.value, false) - 9)" text-anchor="middle" class="annotation-text">{{ item.text }}</text>
              </g>
            </g>
          </g>

          <!-- 线尾直标（多线对比时每条线末端直接写名字），画在裁剪区之上、带底色描边防压线 -->
          <g v-if="lineTags.length" class="line-tags" aria-hidden="true">
            <text v-for="tag in lineTags" :key="tag.id" class="series-tag" :x="tag.x" :y="tag.y" :text-anchor="tag.anchor" dominant-baseline="middle" :style="{ color: tag.color, opacity: seriesOpacity(tag.id) }">{{ tag.text }}</text>
          </g>
        </template>
      </svg>

      <div
        v-if="active && tooltipRows.length"
        class="chart-tooltip"
        :style="tooltipStyle"
        :id="`${instructionId}-tooltip`"
        role="tooltip"
      >
        <div class="tooltip-time">{{ formatDateTime(activeSourceTs) }}</div>
        <div v-for="{ series: item, point } in tooltipRows" :key="item.id" class="tooltip-row">
          <span class="tooltip-name" :title="item.name"><i :style="{ backgroundColor: item.color }" aria-hidden="true" />{{ item.name }}</span>
          <strong>{{ formatNumber(point.value, 0, valueUnit) }}{{ valueSuffix }}</strong>
          <span v-if="tooltipDelta(item, point)" class="tooltip-diff">{{ tooltipDelta(item, point) }}</span>
          <span v-if="domains.hasSecondary && item.secondary" class="axis-badge">次轴</span>
        </div>
      </div>
      <p class="sr-only" aria-live="polite">{{ activeSummary }}</p>
    </div>
  </section>
</template>

<style scoped>
.trend-chart {
  --trend-surface: var(--surface, #ffffff);
  --trend-ink: var(--ink, #101828);
  --trend-muted: var(--muted, #667085);
  --trend-grid: var(--line, #e4e7ec);
  --trend-amber: var(--chart-amber, #c98628);
  --trend-coral: var(--chart-coral, #d66b57);
  --trend-teal: var(--chart-teal, #247c73);
  --trend-gold: var(--chart-gold, #aa7430);
  width: 100%;
  color: var(--trend-ink);
  font: inherit;
}
.legend-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; margin: 0 0 8px; }
.legend-head .trend-legend { margin: 0; flex: 1 1 auto; min-width: 0; }
.axis-unit { flex: none; margin-left: auto; padding: 2px 8px; border-radius: 5px; background: var(--surface-soft, #f2f4f7); color: var(--trend-ink); font-size: 11px; font-weight: 600; white-space: nowrap; }
.trend-legend { display: flex; flex-wrap: wrap; gap: 8px 26px; margin: 0 0 8px; padding: 0; list-style: none; }
.trend-legend li { display: flex; align-items: center; gap: 6px; flex: 0 0 auto; font-size: 12px; }
.legend-sample { flex: 0 0 18px; height: 0; border-top: 2px solid currentColor; border-radius: 2px; }
.legend-sample.dashed { border-top-style: dashed; }
.legend-sample.bar { width: 10px; height: 8px; border: 0; border-radius: 2px; background: currentColor; }
.legend-name { white-space: nowrap; color: var(--trend-ink); }
.legend-platform, .axis-badge { flex: none; padding: 2px 7px; border-radius: 5px; background: var(--surface-soft, #f2f4f7); color: var(--trend-muted); font-size: 10px; line-height: 1.4; }
/* 平台角标自带灰底，要和下一项系列名的横线色块拉开，否则看起来像连在一起 */
.legend-platform { margin: 0 5px 0 2px; }
.axis-badge { background: #eff4ff; color: #175cd3; }
.chart-stage { position: relative; width: 100%; overflow: hidden; border: 0; border-radius: 8px; background: var(--trend-surface); }
.trend-svg { display: block; width: 100%; height: auto; overflow: visible; outline: none; touch-action: pan-y; }
.trend-svg:focus-visible { box-shadow: inset 0 0 0 2px var(--trend-teal); border-radius: 13px; }
.grid line { stroke: var(--trend-grid); stroke-width: 1; opacity: .8; }
.axis-labels { fill: var(--trend-muted); font-size: 12px; }
.axis-labels .axis-name { fill: var(--trend-ink); font-size: 12px; font-weight: 600; }
.series { transition: opacity 160ms ease; }
.series:not(.active) { opacity: 0.9; }
.series-line { stroke-width: 2.5; stroke-linecap: round; stroke-linejoin: round; vector-effect: non-scaling-stroke; }
.series-point { stroke: var(--trend-surface); stroke-width: 1.5; vector-effect: non-scaling-stroke; }
.series-bar { opacity: 0.88; }
.bar-label { fill: var(--trend-ink); font-size: 11px; font-weight: 600; opacity: 0.85; pointer-events: none; }
.series-tag { fill: currentColor; font-size: 11px; font-weight: 700; pointer-events: none; }
.gap-band { fill: rgba(148, 163, 184, .16); }
.brush-rect { fill: rgba(37, 99, 235, .10); stroke: #2563eb; stroke-width: 1; stroke-dasharray: 4 3; pointer-events: none; }
.annotation-line { stroke: var(--trend-muted); stroke-width: 1; stroke-dasharray: 3 3; opacity: .5; }
.annotation-dot { fill: var(--trend-ink); }
.annotation-text { fill: var(--trend-ink); font-size: 10px; font-weight: 600; }
.trend-svg.selectable { cursor: crosshair; }
.trend-legend li { cursor: pointer; transition: opacity .15s ease; }
.trend-legend li.dimmed { opacity: .32; }
.tooltip-diff { margin-left: 6px; font-size: 10px; color: var(--trend-muted); font-variant-numeric: tabular-nums; }
.series.active .series-bar { opacity: 1; }
.crosshair { pointer-events: none; }
.crosshair-line { stroke: var(--trend-ink); stroke-width: 1; stroke-dasharray: 4 4; opacity: 0.55; vector-effect: non-scaling-stroke; }
.crosshair-line.horizontal { opacity: 0.25; }
.crosshair circle { stroke: var(--trend-surface); stroke-width: 2; vector-effect: non-scaling-stroke; }
.short-state rect { fill: #f7ead2; }
.short-state text { fill: #89591d; font-size: 11px; }
.empty-state circle { fill: none; stroke: var(--trend-teal); stroke-width: 1.5; stroke-dasharray: 3 4; }
.empty-state path { fill: none; stroke: var(--trend-teal); stroke-width: 1.5; stroke-linecap: round; }
.empty-state text { fill: var(--trend-ink); font-size: 15px; font-weight: 600; }
.empty-state .empty-hint { fill: var(--trend-muted); font-size: 12px; font-weight: 400; }
.chart-tooltip {
  --tip-width: min(15rem, calc(100% - 1rem));
  position: absolute;
  top: 50%;
  z-index: 2;
  width: var(--tip-width);
  max-height: calc(100% - 1rem);
  overflow: auto;
  padding: 9px 10px;
  border: 1px solid var(--trend-grid);
  border-radius: 7px;
  background: var(--trend-surface);
  background: color-mix(in srgb, var(--trend-surface) 96%, transparent);
  box-shadow: 0 4px 16px rgb(23 63 59 / 10%);
  pointer-events: none;
  transform: translateY(-50%);
}
.tooltip-time { margin-bottom: 6px; color: var(--trend-muted); font-size: 12px; line-height: 1.4; }
.tooltip-row { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; align-items: center; gap: 6px; margin-top: 4px; font-size: 13px; }
.tooltip-name { display: flex; align-items: center; gap: 6px; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tooltip-name i { flex: none; width: 7px; height: 7px; border-radius: 50%; }
.tooltip-row strong { color: var(--trend-ink); font-variant-numeric: tabular-nums; white-space: nowrap; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0; }
@media (max-width: 520px) {
  .trend-legend { gap: 8px 16px; }
  .axis-labels, .axis-labels .axis-name { font-size: 20px; }
  .bar-label { font-size: 18px; }
  .series-tag { font-size: 13px; }
  .chart-tooltip { --tip-width: min(12rem, calc(100% - 1rem)); padding: 9px 10px; }
  .tooltip-row { font-size: 11px; }
}
@media (prefers-reduced-motion: reduce) {
  .series { transition: none; }
}
</style>
