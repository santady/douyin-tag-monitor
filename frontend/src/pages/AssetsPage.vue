<script lang="ts">
export type ReportInline = { type: 'text' | 'strong' | 'emphasis' | 'code'; text: string }
export type ReportBlock =
  | { type: 'heading'; level: number; text: string }
  | { type: 'paragraph'; text: string }
  | { type: 'list'; items: string[] }
  | { type: 'table'; headers: string[]; rows: string[][]; align: ('left' | 'right')[] }
  | { type: 'rule' }
  | { type: 'code'; text: string }

export function parseInlineReport(text: string): ReportInline[] {
  const tokens: ReportInline[] = []
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\n]+\*)/g
  let cursor = 0
  for (const match of text.matchAll(pattern)) {
    const index = match.index ?? 0
    if (index > cursor) tokens.push({ type: 'text', text: text.slice(cursor, index) })
    const value = match[0]
    tokens.push(value.startsWith('**')
      ? { type: 'strong', text: value.slice(2, -2) }
      : value.startsWith('`')
        ? { type: 'code', text: value.slice(1, -1) }
        : { type: 'emphasis', text: value.slice(1, -1) })
    cursor = index + value.length
  }
  if (cursor < text.length) tokens.push({ type: 'text', text: text.slice(cursor) })
  return tokens
}

function tableCells(line: string): string[] {
  return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(cell => cell.trim())
}

function tableSeparator(line: string): boolean {
  return line.includes('|') && tableCells(line).every(cell => /^:?-{3,}:?$/.test(cell))
}

function blockStart(lines: string[], index: number): boolean {
  const line = lines[index] ?? ''
  return /^(#{1,3})\s+/.test(line) || /^```/.test(line) || /^[-*]\s+/.test(line)
    || /^\d+[.)]\s+/.test(line) || /^(?:---+|\*\*\*+)$/.test(line.trim())
    || (line.includes('|') && tableSeparator(lines[index + 1] ?? ''))
}

/** A deliberately small, text-only Markdown reader for the two generated reports. */
export function parseReport(markdown: string): ReportBlock[] {
  const lines = markdown.replace(/\r\n?/g, '\n').split('\n')
  const blocks: ReportBlock[] = []
  const paragraph: string[] = []
  const flushParagraph = () => {
    if (!paragraph.length) return
    blocks.push({ type: 'paragraph', text: paragraph.join(' ').trim() })
    paragraph.length = 0
  }

  for (let index = 0; index < lines.length;) {
    const line = lines[index]
    if (!line.trim()) {
      flushParagraph()
      index++
      continue
    }
    const heading = line.match(/^(#{1,3})\s+(.+)$/)
    if (heading) {
      flushParagraph()
      blocks.push({ type: 'heading', level: heading[1].length, text: heading[2].trim() })
      index++
      continue
    }
    if (/^```/.test(line)) {
      flushParagraph()
      const code: string[] = []
      index++
      while (index < lines.length && !/^```/.test(lines[index])) code.push(lines[index++])
      if (index < lines.length) index++
      blocks.push({ type: 'code', text: code.join('\n') })
      continue
    }
    if (line.includes('|') && tableSeparator(lines[index + 1] ?? '')) {
      flushParagraph()
      const headers = tableCells(line)
      const separators = tableCells(lines[index + 1])
      const align = separators.map(cell => cell.endsWith(':') ? 'right' as const : 'left' as const)
      const rows: string[][] = []
      index += 2
      while (index < lines.length && lines[index].trim() && lines[index].includes('|')) {
        const cells = tableCells(lines[index++])
        rows.push(headers.map((_, cell) => cells[cell] ?? ''))
      }
      blocks.push({ type: 'table', headers, rows, align })
      continue
    }
    if (/^(?:---+|\*\*\*+)$/.test(line.trim())) {
      flushParagraph()
      blocks.push({ type: 'rule' })
      index++
      continue
    }
    if (/^[-*]\s+/.test(line) || /^\d+[.)]\s+/.test(line)) {
      flushParagraph()
      const items: string[] = []
      while (index < lines.length && (/^[-*]\s+/.test(lines[index]) || /^\d+[.)]\s+/.test(lines[index]))) {
        items.push(lines[index++].replace(/^(?:[-*]|\d+[.)])\s+/, ''))
      }
      blocks.push({ type: 'list', items })
      continue
    }
    paragraph.push(line.trim())
    if (index + 1 < lines.length && blockStart(lines, index + 1)) flushParagraph()
    index++
  }
  flushParagraph()
  return blocks
}
</script>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { downloadText, formatDateTime } from '@/domain'
import { normalizeXhsImages } from '@/api/client'
import type { AssetImage, RebuildResult } from '@/api/client'
import type { Platform, PlatformData } from '@/types'
import { useAppStore } from '@/stores/app'
import { useUiStore } from '@/stores/ui'
import AppIcon from '@/components/AppIcon.vue'
import EmptyState from '@/components/EmptyState.vue'
import ModalDialog from '@/components/ModalDialog.vue'
import SelectMenu from '@/components/SelectMenu.vue'

type WorkspaceTab = 'reports' | 'gallery' | 'rebuild'
type GalleryFilter = 'all' | 'combined' | 'xhs'

const app = useAppStore()
const ui = useUiStore()
const activeTab = ref<WorkspaceTab>('gallery')
const reportPlatform = ref<Platform>('dy')
const reportText = ref('')
const reportLoading = ref(false)
const reportError = ref('')
const reportReadAt = ref<number | null>(null)
const combinedImages = ref<AssetImage[]>([])
const xhsImages = ref<AssetImage[]>([])
const xhsData = ref<PlatformData | null>(null)
const galleryLoading = ref(false)
const galleryError = ref('')
const galleryFilter = ref<GalleryFilter>('all')
const staleOnly = ref(false)
const imageQuery = ref('')
const previewImage = ref<AssetImage | null>(null)
const rebuilding = ref<Platform | null>(null)
const xhsCategory = ref('')
const xhsCategoryOptions = computed(() => [
  { value: '', label: '全部分类' },
  ...xhsCategories.value.map(category => ({ value: category, label: category })),
])
const lastGenerated = ref<AssetImage | null>(null)
let reportSequence = 0

const reportBlocks = computed(() => parseReport(reportText.value))
const reportTableRows = computed(() => reportBlocks.value.reduce((sum, block) =>
  sum + (block.type === 'table' ? block.rows.length : 0), 0))
const allImages = computed(() => [...combinedImages.value, ...xhsImages.value])
const staleCount = computed(() => allImages.value.filter(image => image.stale).length)
const visibleImages = computed(() => {
  const query = imageQuery.value.trim().toLowerCase()
  return allImages.value.filter(image => {
    if (galleryFilter.value === 'combined' && image.platform !== 'dy') return false
    if (galleryFilter.value === 'xhs' && image.platform !== 'xhs') return false
    if (staleOnly.value && !image.stale) return false
    return !query || `${image.title} ${image.file}`.toLowerCase().includes(query)
  })
})
const xhsCategories = computed(() => [...new Set((xhsData.value?.rows ?? [])
  .flatMap(row => row.categories.length ? row.categories : [row.category])
  .filter(Boolean))].sort((a, b) => a.localeCompare(b, 'zh-CN')))
const latestXhsTs = computed(() => Math.max(0, ...(xhsData.value?.rows ?? []).map(row => row.ts ?? 0)))
const busy = computed(() => rebuilding.value !== null)

function errorText(reason: unknown): string {
  return reason instanceof Error ? reason.message : '操作失败，请稍后重试'
}

async function loadReport(): Promise<void> {
  if (!app.isLocal) return
  const sequence = ++reportSequence
  reportLoading.value = true
  reportError.value = ''
  try {
    const text = await app.api.loadReport(reportPlatform.value)
    if (sequence !== reportSequence) return
    reportText.value = text
    reportReadAt.value = Date.now() / 1000
  } catch (reason) {
    if (sequence === reportSequence) reportError.value = errorText(reason)
  } finally {
    if (sequence === reportSequence) reportLoading.value = false
  }
}

async function loadGallery(): Promise<void> {
  if (!app.isLocal) return
  galleryLoading.value = true
  galleryError.value = ''
  const [imagesResult, stateResult] = await Promise.allSettled([
    app.api.loadImages(),
    app.api.loadPlatformData('xhs', { force: true }),
  ])
  const errors: string[] = []
  combinedImages.value = imagesResult.status === 'fulfilled' ? imagesResult.value : []
  if (imagesResult.status === 'rejected') errors.push(`合成图：${errorText(imagesResult.reason)}`)
  xhsData.value = stateResult.status === 'fulfilled' ? stateResult.value : null
  if (stateResult.status === 'fulfilled') {
    const meta = stateResult.value.meta
    xhsImages.value = normalizeXhsImages(meta.pngs, latestXhsTs.value)
  } else {
    xhsImages.value = []
    errors.push(`小红书素材：${errorText(stateResult.reason)}`)
  }
  galleryError.value = errors.join('；')
  galleryLoading.value = false
}

async function refreshWorkspace(): Promise<void> {
  await Promise.all([loadReport(), loadGallery()])
}

function downloadReport(): void {
  const filename = `${reportPlatform.value}-report.md`
  if (!downloadText(filename, reportText.value, 'text/markdown;charset=utf-8')) ui.notify('报表下载失败', 'error')
}

async function rebuild(platform: Platform): Promise<void> {
  if (!app.isLocal || busy.value) return
  const category = platform === 'xhs' ? xhsCategory.value : ''
  const scope = platform === 'dy' ? '抖音全部分类的双平台合成图' : category ? `小红书「${category}」分类图` : '小红书全部分类图'
  const accepted = await ui.confirm({
    title: '确认重新出图？',
    message: `将使用本机已有历史数据重新生成${scope}，并覆盖同名 PNG。不会重新采集，也不会发布到外部服务。`,
    confirmText: '确认出图',
  })
  if (!accepted) return
  rebuilding.value = platform
  try {
    const result: RebuildResult = await app.api.rebuildCharts(platform, category || undefined)
    if (!result.ok) throw new Error(result.msg || '没有生成可用的图片')
    ui.notify(result.msg || `已生成 ${result.pngs.length} 张图片`, 'success')
    await loadGallery()
    const first = result.pngs[0]
    lastGenerated.value = first ? allImages.value.find(image => image.file === first) ?? null : null
  } catch (reason) {
    ui.notify(errorText(reason), 'error')
  } finally {
    rebuilding.value = null
  }
}

watch(reportPlatform, () => { void loadReport() })
onMounted(() => {
  if (!app.isLocal) return
  void loadReport()
  void loadGallery()
})
onBeforeUnmount(() => { reportSequence++ })
</script>

<template>
  <section class="assets-page">
    <div class="page-heading">
      <div><div class="eyebrow">内容交付</div><h2>报表与素材</h2></div>
      <div class="heading-actions">
        <span class="status-pill" :class="{ warn: !app.isLocal }"><AppIcon name="database" :size="13" />{{ app.isLocal ? '本机文件就绪' : '只读模式' }}</span>
        <button class="button ghost" :disabled="!app.isLocal || galleryLoading || reportLoading" @click="refreshWorkspace"><AppIcon name="refresh" :size="16" />刷新工作区</button>
      </div>
    </div>

    <div v-if="!app.isLocal" class="notice remote-notice"><AppIcon name="lock" :size="14" /><span>公开镜像仅展示监控数据。</span><RouterLink to="/settings">连接本机读取报表与图片</RouterLink></div>

    <div class="asset-summary">
      <article class="summary-card"><span>可用图片</span><b>{{ allImages.length }}</b></article>
      <article class="summary-card"><span>双平台合成图</span><b>{{ combinedImages.length }}</b></article>
      <article class="summary-card" :class="{ warning: staleCount }"><span>需要重出</span><b>{{ staleCount }}</b></article>
    </div>

    <div class="workspace-tabs segmented" role="tablist" aria-label="报表与素材工作区">
      <button v-for="tab in [
        { id: 'gallery', label: '图片画廊', icon: 'studio' },
        { id: 'reports', label: '监控报表', icon: 'file' },
        { id: 'rebuild', label: '重新出图', icon: 'refresh' },
      ]" :key="tab.id" role="tab" :aria-selected="activeTab === tab.id" :class="{ active: activeTab === tab.id }" @click="activeTab = tab.id"><AppIcon :name="tab.icon" :size="15" />{{ tab.label }}</button>
    </div>

    <section v-if="activeTab === 'reports'" class="workspace-panel" role="tabpanel">
      <div class="report-toolbar card">
        <div class="platform-tabs" aria-label="报表平台">
          <button :class="{ active: reportPlatform === 'dy' }" @click="reportPlatform = 'dy'"><i class="platform-dot dy" />抖音报表</button>
          <button :class="{ active: reportPlatform === 'xhs' }" @click="reportPlatform = 'xhs'"><i class="platform-dot xhs" />小红书报表</button>
        </div>
        <div class="report-tools">
          <span v-if="reportReadAt" class="muted tiny">读取于 {{ formatDateTime(reportReadAt) }}</span>
          <button class="button ghost small" :disabled="!reportText || !app.isLocal" @click="downloadReport"><AppIcon name="download" :size="15" />下载 Markdown</button>
        </div>
      </div>
      <div v-if="reportError" class="notice error"><AppIcon name="info" :size="17" />{{ reportError }}</div>
      <div v-if="reportLoading" class="skeleton report-skeleton" />
      <article v-else-if="reportText" class="report-paper card">
        <header class="report-paper-head"><span>LOCAL REPORT · {{ reportPlatform === 'dy' ? 'DOUYIN' : 'XIAOHONGSHU' }}</span><b>{{ reportTableRows }} 行表格数据</b></header>
        <div class="report-content">
          <template v-for="(block, index) in reportBlocks" :key="index">
            <component :is="`h${Math.min(block.level + 1, 4)}`" v-if="block.type === 'heading'" class="report-heading" :class="`level-${block.level}`"><span v-for="(token, part) in parseInlineReport(block.text)" :key="part"><strong v-if="token.type === 'strong'">{{ token.text }}</strong><em v-else-if="token.type === 'emphasis'">{{ token.text }}</em><code v-else-if="token.type === 'code'">{{ token.text }}</code><template v-else>{{ token.text }}</template></span></component>
            <p v-else-if="block.type === 'paragraph'" class="report-paragraph"><span v-for="(token, part) in parseInlineReport(block.text)" :key="part"><strong v-if="token.type === 'strong'">{{ token.text }}</strong><em v-else-if="token.type === 'emphasis'">{{ token.text }}</em><code v-else-if="token.type === 'code'">{{ token.text }}</code><template v-else>{{ token.text }}</template></span></p>
            <ul v-else-if="block.type === 'list'" class="report-list"><li v-for="(item, itemIndex) in block.items" :key="itemIndex"><span v-for="(token, part) in parseInlineReport(item)" :key="part"><strong v-if="token.type === 'strong'">{{ token.text }}</strong><em v-else-if="token.type === 'emphasis'">{{ token.text }}</em><code v-else-if="token.type === 'code'">{{ token.text }}</code><template v-else>{{ token.text }}</template></span></li></ul>
            <div v-else-if="block.type === 'table'" class="table-wrap report-table-wrap"><table class="report-table"><thead><tr><th v-for="(header, cell) in block.headers" :key="cell" :class="{ num: block.align[cell] === 'right' }">{{ header }}</th></tr></thead><tbody><tr v-for="(row, rowIndex) in block.rows" :key="rowIndex"><td v-for="(value, cell) in row" :key="cell" :class="{ num: block.align[cell] === 'right' }">{{ value }}</td></tr></tbody></table></div>
            <hr v-else-if="block.type === 'rule'" class="report-rule" />
            <pre v-else-if="block.type === 'code'" class="report-code">{{ block.text }}</pre>
          </template>
        </div>
      </article>
      <EmptyState v-else title="暂未读取报表" :description="app.isLocal ? '运行一轮采集后会生成报表，也可以点击刷新重试。' : '连接本机服务后即可查看报表。'" />
    </section>

    <section v-else-if="activeTab === 'gallery'" class="workspace-panel" role="tabpanel">
      <div class="gallery-toolbar card">
        <div class="segmented">
          <button v-for="filter in [{ id: 'all', label: '全部' }, { id: 'combined', label: '合成图' }, { id: 'xhs', label: '小红书' }]" :key="filter.id" :class="{ active: galleryFilter === filter.id }" @click="galleryFilter = filter.id">{{ filter.label }}</button>
        </div>
        <label class="search-field gallery-search"><AppIcon name="search" :size="16" /><input v-model="imageQuery" class="input" placeholder="搜索分类或文件名" aria-label="搜索图片" /></label>
        <button class="toggle-chip" :class="{ active: staleOnly }" @click="staleOnly = !staleOnly">仅看待更新 {{ staleCount }}</button>
      </div>
      <div v-if="galleryError" class="notice error"><AppIcon name="info" :size="17" />{{ galleryError }}</div>
      <div v-if="galleryLoading" class="gallery-grid"><div v-for="index in 6" :key="index" class="skeleton asset-skeleton" /></div>
      <div v-else-if="visibleImages.length" class="gallery-grid">
        <article v-for="image in visibleImages" :key="`${image.platform}:${image.file}`" class="asset-card card">
          <button class="asset-preview" :aria-label="`打开 ${image.title}`" @click="previewImage = image">
            <img :src="image.url" :alt="`${image.platform === 'dy' ? '双平台合成图' : '小红书分类图'}：${image.title}`" loading="lazy" />
            <span v-if="image.stale" class="stale-badge"><AppIcon name="clock" :size="12" />数据已更新</span>
            <span class="preview-hint"><AppIcon name="external" :size="14" />查看原图</span>
          </button>
          <div class="asset-caption">
            <div><span class="tag" :class="image.platform">{{ image.platform === 'dy' ? '双平台' : '小红书' }}</span><h3>{{ image.title }}</h3><p>{{ image.modifiedAt ? `更新于 ${formatDateTime(image.modifiedAt)}` : image.file }}</p></div>
            <div class="asset-actions"><a :href="image.url" target="_blank" rel="noopener" aria-label="打开原图"><AppIcon name="external" :size="16" /></a><a :href="image.url" :download="image.file" aria-label="下载图片"><AppIcon name="download" :size="16" /></a></div>
          </div>
        </article>
      </div>
      <EmptyState v-else title="没有匹配的图片" :description="app.isLocal ? '可切换筛选条件，或在“重新出图”中生成图表。' : '连接本机服务后即可读取生成的图片。'" />
    </section>

    <section v-else class="workspace-panel" role="tabpanel">
      <div class="rebuild-grid">
        <article class="card rebuild-card dy-card">
          <div class="rebuild-number">01</div><span class="tag dy">抖音 / 双平台</span>
          <h3>重出全部分类合成图</h3>
          <button class="button primary" :disabled="!app.isLocal || busy" @click="rebuild('dy')"><AppIcon name="refresh" :size="16" />{{ rebuilding === 'dy' ? '正在生成…' : '重新出图' }}</button>
        </article>
        <article class="card rebuild-card xhs-card">
          <div class="rebuild-number">02</div><span class="tag xhs">小红书</span>
          <h3>按分类重出图表</h3>
          <label class="field"><span>生成范围</span><SelectMenu v-model="xhsCategory" class="select" aria-label="生成范围" :disabled="!app.isLocal || busy" :options="xhsCategoryOptions" /></label>
          <button class="button primary" :disabled="!app.isLocal || busy" @click="rebuild('xhs')"><AppIcon name="refresh" :size="16" />{{ rebuilding === 'xhs' ? '正在生成…' : '按范围出图' }}</button>
        </article>
      </div>
      <div v-if="lastGenerated" class="notice success generated-notice"><AppIcon name="check" :size="17" /><div>最新生成：{{ lastGenerated.file }}<button class="inline-link" @click="previewImage = lastGenerated">打开图片</button></div></div>
    </section>

    <ModalDialog v-if="previewImage" :open="true" :title="previewImage.title" :subtitle="previewImage.file" :width="1080" @close="previewImage = null">
      <div class="image-viewer"><img :src="previewImage.url" :alt="previewImage.title" /></div>
      <div class="viewer-actions"><a class="button ghost" :href="previewImage.url" target="_blank" rel="noopener"><AppIcon name="external" :size="16" />新窗口打开</a><a class="button primary" :href="previewImage.url" :download="previewImage.file"><AppIcon name="download" :size="16" />下载 PNG</a></div>
    </ModalDialog>
  </section>
</template>

<style scoped>
.assets-page { --asset-border: var(--line); }
.remote-notice { align-items: center; gap: 7px; margin-bottom: 10px; padding: 7px 10px; font-size: 9px; line-height: 1.4; }.remote-notice a { margin-left: auto; font-weight: 700; text-decoration: underline; text-underline-offset: 2px; }
.asset-summary { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-bottom: 10px; }
.summary-card { position: relative; min-height: 58px; padding: 9px 12px; overflow: hidden; border: 1px solid var(--asset-border); border-radius: var(--radius); background: var(--surface); }.summary-card span { display: block; color: var(--muted); font-size: 9px; }.summary-card b { display: block; margin-top: 5px; font-family: var(--mono); font-size: 21px; line-height: 1; }.summary-card.warning { background: var(--surface); border-color: #e7d4ae; }.summary-card.warning b { color: #9a6c29; }
.workspace-tabs { margin-bottom: 10px; }.workspace-tabs button { display: inline-flex; align-items: center; gap: 6px; min-height: 30px; }.workspace-panel { display: flex; flex-direction: column; gap: 10px; }
.report-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 9px 12px; }.report-tools { display: flex; align-items: center; gap: 10px; }
.report-skeleton { height: 540px; border-radius: var(--radius); }.report-paper { overflow: hidden; background: var(--surface); }.report-paper-head { display: flex; justify-content: space-between; gap: 12px; padding: 15px 25px; border-bottom: 1px solid var(--line); background: #f9fafb; color: var(--muted); font-family: var(--mono); font-size: 9px; letter-spacing: .04em; }.report-paper-head b { color: var(--deep); font-weight: 600; letter-spacing: 0; }
.report-content { max-width: 1120px; margin: 0 auto; padding: 20px clamp(16px, 3vw, 36px) 30px; font-size: 12px; line-height: 1.75; }.report-heading { margin: 20px 0 10px; line-height: 1.35; letter-spacing: -.02em; }.report-heading:first-child { margin-top: 0; }.report-heading.level-1 { padding-bottom: 11px; border-bottom: 1px solid var(--deep); font-size: clamp(21px, 2.4vw, 27px); }.report-heading.level-2 { font-size: 18px; color: var(--deep-2); }.report-heading.level-3 { font-size: 15px; }.report-paragraph { margin: 8px 0; color: var(--ink-2); }.report-content strong { color: var(--ink); font-weight: 700; }.report-content code { padding: 2px 4px; border-radius: 4px; background: var(--surface-soft); font-family: var(--mono); font-size: .9em; }.report-list { margin: 8px 0 14px; padding-left: 19px; }.report-list li { margin: 3px 0; }.report-list li::marker { color: var(--teal); }.report-table-wrap { margin: 11px 0 18px; border: 1px solid var(--asset-border); border-radius: 6px; }.report-table { width: 100%; border-collapse: collapse; font-size: 10px; line-height: 1.5; }.report-table th { position: sticky; top: 0; z-index: 1; padding: 8px 10px; background: #f9fafb; color: var(--ink-2); font-size: 9px; text-align: left; white-space: nowrap; }.report-table td { padding: 7px 10px; border-top: 1px solid var(--line); color: var(--ink-2); white-space: nowrap; }.report-table tbody tr:nth-child(even) { background: #f9fafb; }.report-table .num { text-align: right; font-variant-numeric: tabular-nums; }.report-rule { margin: 20px 0; border: 0; border-top: 1px solid var(--line-strong); }.report-code { overflow-x: auto; padding: 12px; border-radius: 6px; background: var(--ink); color: #e7eee5; font-size: 10px; }
.gallery-toolbar { display: flex; align-items: center; gap: 10px; padding: 9px 12px; }.gallery-search { max-width: 340px; margin-left: auto; }.toggle-chip { min-height: 32px; padding: 0 10px; border: 1px solid var(--line); border-radius: 6px; background: transparent; color: var(--muted); font-size: 10px; white-space: nowrap; }.toggle-chip.active { border-color: #b8d1c3; background: var(--teal-soft); color: #286e65; }
.gallery-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }.asset-card { min-width: 0; overflow: hidden; }.asset-preview { position: relative; display: block; width: 100%; height: 185px; padding: 10px; overflow: hidden; border: 0; border-bottom: 1px solid var(--line); background: #f9fafb; }.asset-preview img { display: block; width: 100%; height: 100%; object-fit: contain; }.preview-hint { display: none; }.stale-badge { position: absolute; top: 16px; left: 16px; display: inline-flex; align-items: center; gap: 4px; padding: 4px 7px; border: 1px solid #e5c78f; border-radius: 5px; background: #fff0d2; color: #916323; font-size: 8px; font-weight: 700; }.asset-caption { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 12px; }.asset-caption > div:first-child { min-width: 0; }.asset-caption h3 { margin-top: 5px; overflow: hidden; font-size: 12px; text-overflow: ellipsis; white-space: nowrap; }.asset-caption p { margin-top: 3px; overflow: hidden; color: var(--faint); font-family: var(--mono); font-size: 8px; text-overflow: ellipsis; white-space: nowrap; }.asset-actions { display: flex; gap: 4px; flex: 0 0 auto; }.asset-actions a { width: 29px; height: 29px; display: grid; place-items: center; border: 1px solid var(--line); border-radius: 6px; color: var(--muted); }.asset-actions a:hover { background: var(--surface-soft); color: var(--ink); }.asset-skeleton { height: 250px; border-radius: var(--radius); }
.rebuild-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }.rebuild-card { position: relative; display: flex; flex-direction: column; align-items: flex-start; gap: 11px; padding: 14px; overflow: hidden; }.rebuild-number { position: absolute; top: 12px; right: 14px; color: var(--faint); font-family: var(--mono); font-size: 11px; }.rebuild-card h3 { font-size: 14px; letter-spacing: -.02em; }.rebuild-card .field { width: 100%; }.rebuild-card > .button { width: 100%; margin-top: auto; }
.generated-notice { justify-content: space-between; }.generated-notice > div { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }.inline-link { padding: 0; border: 0; border-bottom: 1px solid currentColor; background: transparent; color: inherit; font-weight: 700; }
.image-viewer { display: flex; align-items: center; justify-content: center; min-height: 260px; max-height: 68vh; overflow: auto; border-radius: 8px; background: #f9fafb; }.image-viewer img { display: block; max-width: 100%; max-height: 68vh; object-fit: contain; }.viewer-actions { display: flex; justify-content: flex-end; gap: 9px; margin-top: 16px; }
@media (max-width: 1200px) { .gallery-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 820px) { .asset-summary { gap: 8px; }.summary-card { min-height: 70px; padding: 12px; }.summary-card b { font-size: 22px; }.report-toolbar { align-items: stretch; flex-direction: column; }.report-toolbar .platform-tabs { width: 100%; }.report-toolbar .platform-tabs button { flex: 1; justify-content: center; }.report-tools { justify-content: space-between; }.report-content { padding: 23px 17px 34px; }.report-paper-head { padding: 13px 17px; }.gallery-toolbar { align-items: stretch; flex-wrap: wrap; }.gallery-search { order: 3; max-width: none; width: 100%; margin-left: 0; }.gallery-toolbar .toggle-chip { margin-left: auto; }.rebuild-grid { grid-template-columns: 1fr; } }
@media (max-width: 560px) { .asset-summary { grid-template-columns: repeat(3, minmax(0, 1fr)); }.summary-card { padding: 11px 9px; }.summary-card span { font-size: 9px; }.workspace-tabs { display: grid; grid-template-columns: repeat(3, 1fr); }.workspace-tabs button { justify-content: center; padding: 7px 5px; font-size: 10px; }.gallery-grid { grid-template-columns: 1fr; }.asset-preview { height: 230px; }.report-table { font-size: 10px; }.report-table th, .report-table td { padding: 8px 9px; }.viewer-actions .button { flex: 1; } }
</style>
