<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useAppStore } from '@/stores/app'
import { useUiStore } from '@/stores/ui'
import type { Platform, SearchResult } from '@/types'
import AppIcon from './AppIcon.vue'
import ModalDialog from './ModalDialog.vue'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ close: [] }>()
const app = useAppStore()
const ui = useUiStore()
const query = ref('')
const manual = ref(false)
const searching = ref(false)
const adding = ref(false)
const error = ref('')
const results = ref<Record<Platform, SearchResult[]>>({ dy: [], xhs: [] })
const selected = ref<Record<Platform, SearchResult | null>>({ dy: null, xhs: null })
const manualName = ref('')
const manualIds = ref({ dy: '', xhs: '' })
const category = ref('')
const platforms = ref({ dy: true, xhs: true })

const categoryOptions = computed(() => [...new Set(['未分类', ...app.categories])].sort((a, b) => a.localeCompare(b, 'zh-CN')))

const nameMismatch = computed(() => {
  const dy = selected.value.dy?.name || manualName.value.trim()
  const xhs = selected.value.xhs?.name || manualName.value.trim()
  return !!dy && !!xhs && dy !== xhs
})
const canAdd = computed(() => !nameMismatch.value && (
  (platforms.value.dy && !!(selected.value.dy || manualIds.value.dy.trim())) ||
  (platforms.value.xhs && !!(selected.value.xhs || manualIds.value.xhs.trim()))
))

function reset(): void {
  query.value = ''
  manual.value = false
  searching.value = false
  adding.value = false
  error.value = ''
  results.value = { dy: [], xhs: [] }
  selected.value = { dy: null, xhs: null }
  manualName.value = ''
  manualIds.value = { dy: '', xhs: '' }
  category.value = ''
  platforms.value = { dy: true, xhs: true }
}
watch(() => props.open, value => { if (value) reset() })

async function search(): Promise<void> {
  const q = query.value.trim()
  if (!q) return
  searching.value = true
  error.value = ''
  selected.value = { dy: null, xhs: null }
  try {
    const settled = await Promise.allSettled([
      app.api.search('dy', q),
      app.api.search('xhs', q),
    ])
    results.value.dy = settled[0].status === 'fulfilled' ? settled[0].value.slice(0, 12) : []
    results.value.xhs = settled[1].status === 'fulfilled' ? settled[1].value.slice(0, 12) : []
    const failures = settled.filter(item => item.status === 'rejected') as PromiseRejectedResult[]
    if (failures.length === 2) throw failures[0].reason
    if (failures.length === 1) error.value = '其中一个平台搜索失败，另一个平台的结果仍可选择。'
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '搜索失败'
  } finally {
    searching.value = false
  }
}
function choose(side: Platform, item: SearchResult): void {
  selected.value[side] = selected.value[side]?.id === item.id ? null : item
}
async function submit(): Promise<void> {
  if (!canAdd.value || adding.value) return
  adding.value = true
  error.value = ''
  try {
    const result = await app.api.addTopic({
      name: selected.value.dy?.name || selected.value.xhs?.name || manualName.value.trim(),
      dyName: selected.value.dy?.name,
      xhsName: selected.value.xhs?.name,
      dy: platforms.value.dy ? selected.value.dy?.id || manualIds.value.dy.trim() : '',
      xhs: platforms.value.xhs ? selected.value.xhs?.id || manualIds.value.xhs.trim() : '',
      category: category.value.trim() || '未分类',
      force: false,
    })
    ui.notify(String(result.msg || '主题已加入监控'), 'success')
    emit('close')
    await app.ensureBoth(true)
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '添加失败'
  } finally {
    adding.value = false
  }
}
</script>

<template>
  <ModalDialog :open="open" title="新增监控主题" subtitle="默认同时加入抖音和小红书；服务端会校验官方名称，失败时自动回滚。" :width="760" @close="emit('close')">
    <div class="topic-manager">
      <div class="manager-top">
        <div class="segmented">
          <button :class="{ active: !manual }" @click="manual = false">搜索添加</button>
          <button :class="{ active: manual }" @click="manual = true">手动填写 ID</button>
        </div>
        <span class="muted small">{{ app.isLocal ? '连接本机服务' : '公开镜像为只读模式' }}</span>
      </div>

      <template v-if="!manual">
        <form class="manager-search" @submit.prevent="search">
          <div class="search-field">
            <AppIcon name="search" :size="17" />
            <input v-model="query" class="input" placeholder="输入人物、作品或主题名称" autocomplete="off" />
          </div>
          <button class="button primary" :disabled="searching || !query.trim() || !app.isLocal">{{ searching ? '搜索中…' : '搜索双平台' }}</button>
        </form>
        <div v-if="!query" class="search-hint"><AppIcon name="info" :size="17" />先搜索，再分别选择两边同名主题。没有搜索结果时可切换“手动填写 ID”。</div>
        <div class="search-results">
          <section v-for="side in (['dy', 'xhs'] as const)" :key="side" class="result-column">
            <header><span class="platform-dot" :class="side" /><b>{{ side === 'dy' ? '抖音' : '小红书' }}</b><small>{{ results[side].length }} 个结果</small></header>
            <button v-for="item in results[side]" :key="item.id" class="result-item" :class="{ selected: selected[side]?.id === item.id }" @click="choose(side, item)">
              <span><b>{{ item.name }}</b><small>{{ item.category || '未分类' }} · {{ item.id }}</small></span>
              <AppIcon v-if="selected[side]?.id === item.id" name="check" :size="17" />
            </button>
            <p v-if="query && !searching && !results[side].length" class="result-empty">没有找到可选结果</p>
          </section>
        </div>
      </template>

      <template v-else>
        <div class="manual-grid">
          <label class="field"><span>统一主题名称</span><input v-model="manualName" class="input" placeholder="两个平台使用同一个官方名称" /></label>
          <label class="field"><span>分类</span><input v-model="category" class="input" list="topic-categories" placeholder="未分类，可输入或选择" /></label>
          <label class="field"><span>抖音主题 ID 或链接</span><input v-model="manualIds.dy" class="input" placeholder="粘贴主题链接" :disabled="!platforms.dy" /></label>
          <label class="field"><span>小红书主题 ID 或链接</span><input v-model="manualIds.xhs" class="input" placeholder="https://www.xiaohongshu.com/explore/..." :disabled="!platforms.xhs" /></label>
        </div>
      </template>

      <div class="manager-footer">
        <div class="platform-checks">
          <label><input v-model="platforms.dy" type="checkbox" /><span class="platform-dot dy" />加入抖音</label>
          <label><input v-model="platforms.xhs" type="checkbox" /><span class="platform-dot xhs" />加入小红书</label>
        </div>
        <datalist id="topic-categories"><option v-for="cat in categoryOptions" :key="cat" :value="cat" /></datalist>
        <div v-if="!manual" class="manager-category"><label class="field"><span>分类</span><input v-model="category" class="input" list="topic-categories" placeholder="未分类，可输入或选择" /></label></div>
      </div>
      <div v-if="nameMismatch" class="notice error"><AppIcon name="info" :size="17" />两个平台选中的名称不一致：{{ selected.dy?.name }} / {{ selected.xhs?.name }}。请重新选择同名主题。</div>
      <div v-if="error" class="notice error"><AppIcon name="info" :size="17" />{{ error }}</div>
      <div class="manager-actions">
        <button class="button ghost" @click="emit('close')">取消</button>
        <button class="button primary" :disabled="!canAdd || adding || !app.isLocal" @click="submit"><AppIcon name="plus" :size="17" />{{ adding ? '正在添加…' : '确认加入监控' }}</button>
      </div>
    </div>
  </ModalDialog>
</template>

<style scoped>
.topic-manager { display: flex; flex-direction: column; gap: 17px; }
.manager-top, .manager-search, .manager-footer, .manager-actions { display: flex; align-items: center; gap: 10px; }
.manager-top, .manager-footer, .manager-actions { justify-content: space-between; }
.manager-search .search-field { min-width: 0; }
.search-hint { display: flex; gap: 9px; align-items: center; padding: 14px; border-radius: 11px; background: var(--surface-soft); color: var(--muted); font-size: 11px; line-height: 1.6; }
.search-results { display: grid; grid-template-columns: 1fr 1fr; gap: 13px; min-height: 160px; }
.result-column { border: 1px solid var(--line); border-radius: 13px; overflow: hidden; }
.result-column header { display: flex; align-items: center; gap: 8px; padding: 12px; background: #f6f4ec; border-bottom: 1px solid var(--line); }
.result-column header b { font-size: 12px; }
.result-column header small { margin-left: auto; color: var(--muted); font-size: 9px; }
.result-item { width: 100%; min-height: 54px; display: flex; align-items: center; justify-content: space-between; gap: 9px; padding: 9px 12px; border: 0; border-bottom: 1px solid #ecece2; background: transparent; text-align: left; }
.result-item:last-child { border-bottom: 0; }
.result-item:hover { background: #faf8f1; }
.result-item.selected { background: var(--teal-soft); color: #245f57; }
.result-item span { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.result-item b { font-size: 11px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.result-item small { color: var(--muted); font-size: 8px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.result-empty { padding: 20px 12px; color: var(--muted); font-size: 11px; text-align: center; }
.manual-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
.platform-checks { display: flex; gap: 17px; flex-wrap: wrap; }
.platform-checks label { display: inline-flex; align-items: center; gap: 6px; font-size: 11px; }
.platform-checks input { accent-color: var(--deep); }
.manager-category { width: 170px; }
@media (max-width: 620px) {
  .manager-search, .manager-footer { align-items: stretch; flex-direction: column; }
  .manager-search .button { width: 100%; }
  .search-results, .manual-grid { grid-template-columns: 1fr; }
  .search-results { max-height: 46vh; overflow-y: auto; }
  .manager-category { width: 100%; }
  .manager-actions .button { flex: 1; }
}
</style>
