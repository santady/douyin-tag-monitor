<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { RouterLink } from 'vue-router'
import type { Platform, RunStatus } from '@/types'
import { useAppStore } from '@/stores/app'
import { useUiStore } from '@/stores/ui'
import AppIcon from '@/components/AppIcon.vue'
import SelectMenu from '@/components/SelectMenu.vue'

interface GitInfo { branch?: string; changed?: string; dirty?: boolean; ahead?: number; behind?: number; last_commit?: string; git_ok?: boolean }
interface LogEntry { time: string; kind: 'ok' | 'error' | 'info'; message: string }
const app = useAppStore()
const ui = useUiStore()
const busy = ref('')
const logs = ref<LogEntry[]>([])
const run = ref<RunStatus | null>(null)
const git = ref<GitInfo | null>(null)
const doubanState = ref<Record<string, unknown>>({})
const doubanResult = ref<Record<string, unknown> | null>(null)
const douban = reactive({ mode: 'post', title: '', charts: '', group: '' })
const doubanModeOptions = [
  { value: 'post', label: '正常发布' },
  { value: 'probe', label: '仅检查' },
  { value: 'edit', label: '编辑已有帖子' },
  { value: 'force', label: '强制发布' },
]
let pollTimer: ReturnType<typeof setInterval> | null = null
const running = computed(() => ['queued', 'in_progress', 'waiting', 'pending'].includes(String(run.value?.status || '')))
const statusLabel = computed(() => {
  const value = String(run.value?.status || '')
  if (running.value) return value === 'queued' ? '排队中' : '运行中'
  if (value === 'completed') return run.value?.conclusion === 'success' ? '执行成功' : '执行失败'
  return value || '暂无任务'
})
function log(message: string, kind: LogEntry['kind'] = 'info'): void {
  logs.value.unshift({ time: new Date().toLocaleTimeString('zh-CN', { hour12: false }), kind, message })
  logs.value = logs.value.slice(0, 30)
}
function stopPolling(): void { if (pollTimer) clearInterval(pollTimer); pollTimer = null }
async function action(key: string, task: () => Promise<unknown>, success?: (value: any) => string): Promise<void> {
  if (busy.value) return
  busy.value = key
  try {
    const result = await task() as Record<string, unknown>
    if (result && result.ok === false) throw new Error(String(result.error || result.msg || '操作失败'))
    log(success ? success(result) : String(result?.msg || '操作完成'), 'ok')
  } catch (reason) {
    const message = reason instanceof Error ? reason.message : '操作失败'
    log(message, 'error')
    ui.notify(message, 'error')
  } finally { busy.value = '' }
}
async function refreshRun(): Promise<void> {
  if (!app.isLocal) return
  try {
    run.value = await app.api.runStatus()
    if (!running.value) stopPolling()
  } catch (reason) { log(reason instanceof Error ? reason.message : '任务状态读取失败', 'error'); stopPolling() }
}
async function dispatch(): Promise<void> {
  const accepted = await ui.confirm({ title: '派发云端任务？', message: '服务端会先尝试推送本地数据，再派发 GitHub Actions。此操作可能更新远端数据。', confirmText: '派发任务' })
  if (!accepted) return
  stopPolling()
  await action('dispatch', () => app.api.run('dispatch'), result => String(result.msg || '云端任务已派发'))
  if (app.isLocal) {
    await refreshRun()
    if (running.value && !pollTimer) pollTimer = setInterval(refreshRun, 10000)
  }
}
async function sync(actionName: 'status' | 'pull' | 'push'): Promise<void> {
  if (actionName === 'pull') {
    const accepted = await ui.confirm({ title: '拉取云端数据？', message: '本地被云端覆盖的数据文件改动会丢失，历史缓存将失效。请先确认没有需要保留的未同步修改。', danger: true, confirmText: '确认拉取' })
    if (!accepted) return
  }
  if (actionName === 'push') {
    const accepted = await ui.confirm({ title: '推送本地提交？', message: '将把当前分支已有的本地提交推送到远端，不会自动提交未保存的文件。', confirmText: '确认推送' })
    if (!accepted) return
  }
  await action(actionName, async () => {
    const result = await app.api.git(actionName)
    if (result.git && typeof result.git === 'object') git.value = result.git as GitInfo
    if (actionName === 'pull') await app.ensureBoth(true)
    return result
  }, result => {
    const info = result.git as GitInfo | undefined
    return String(result.msg || (actionName === 'status' ? '状态已刷新' : actionName === 'pull' ? '云端数据已拉取' : '本地数据已推送'))
      + (info ? ` · ${info.branch || '分支未知'}${info.dirty ? ' · 有未提交改动' : ' · 工作区干净'}` : '')
  })
}
async function collectAll(side: Platform): Promise<void> {
  if (side === 'dy') {
    const accepted = await ui.confirm({ title: '派发抖音全量采集？', message: '将先推送本地提交，再由 GitHub Actions 采集全部抖音主题。采集完成后请拉取云端结果。', confirmText: '派发采集' })
    if (!accepted) return
    await action('collect:dy', () => app.api.run('dispatch'), result => `抖音云端采集已派发 · ${String(result.msg || '请查看 Actions 状态')}`)
    await refreshRun()
    return
  }
  await action(`collect:${side}`, async () => {
    const result = await app.api.collect(side)
    await app.load(side, true)
    return result
  }, result => `小红书全量采集完成${result.value != null ? ` · 返回值 ${result.value}` : ''}`)
}
async function loadDouban(): Promise<void> {
  if (!app.isLocal) return
  try { doubanState.value = await app.api.doubanStatus() } catch { doubanState.value = {} }
}
async function publishDouban(): Promise<void> {
  const accepted = await ui.confirm({ title: '发布豆瓣内容？', message: '将使用本机已配置的登录状态和小组。服务端会检查数据时效与重复标题，实际发布结果以 posted_gids 为准。', confirmText: '确认发布' })
  if (!accepted) return
  await action('douban', async () => {
    doubanResult.value = await app.api.douban({ mode: douban.mode, title: douban.title.trim(), charts: douban.charts.trim(), group: douban.group.trim() })
    await loadDouban()
    return doubanResult.value
  }, result => {
    const posted = Array.isArray(result.posted_gids) ? result.posted_gids : []
    return posted.length ? `已发布到 ${posted.length} 个小组` : String(result.msg || result.error || '未发布新帖子，请检查状态与重复记录')
  })
}
onMounted(() => { void refreshRun(); void loadDouban(); if (app.isLocal) void sync('status') })
onBeforeUnmount(stopPolling)
</script>

<template>
  <section>
    <div class="page-heading"><div><div class="eyebrow">运行管理</div><h2>任务与发布</h2></div><span class="status-pill" :class="{ warn: !app.isLocal }"><AppIcon :name="app.isLocal ? 'check' : 'lock'" :size="13" />{{ app.isLocal ? '本机服务可用' : '只读模式' }}</span></div>
    <div v-if="!app.isLocal" class="notice remote-notice"><AppIcon name="lock" :size="14" /><span>公开镜像仅可查看数据。</span><RouterLink to="/settings">连接本机服务</RouterLink></div>

    <div class="ops-grid">
      <section class="card op-card"><div class="card-head"><h3>采集</h3><AppIcon name="refresh" :size="18" /></div><div class="card-body">
        <div class="collect-item"><span><i class="platform-dot dy" /><b>抖音云端全量采集</b></span><button class="button soft" :disabled="!app.isLocal || !!busy" @click="collectAll('dy')">{{ busy === 'collect:dy' ? '派发中…' : '派发采集' }}</button></div>
        <div class="collect-item"><span><i class="platform-dot xhs" /><b>小红书全量采集</b></span><button class="button soft" :disabled="!app.isLocal || !!busy" @click="collectAll('xhs')">{{ busy === 'collect:xhs' ? '采集中…' : '开始采集' }}</button></div>
      </div></section>

      <section class="card op-card"><div class="card-head"><h3>云端任务</h3><span class="status-pill" :class="running ? 'warn' : run?.conclusion === 'success' ? '' : run ? 'bad' : ''">{{ statusLabel }}</span></div><div class="card-body">
        <div class="run-facts"><div><small>Run ID</small><b>{{ run?.run_id || '—' }}</b></div><div><small>创建时间</small><b>{{ run?.created_at ? new Date(String(run.created_at)).toLocaleString('zh-CN') : '—' }}</b></div><div><small>结论</small><b>{{ run?.conclusion || '—' }}</b></div></div>
        <div class="op-actions"><button class="button ghost" :disabled="!app.isLocal || !!busy" @click="refreshRun"><AppIcon name="refresh" :size="15" />刷新状态</button><a v-if="run?.run_url" class="button ghost" :href="run.run_url" target="_blank" rel="noopener">查看 Actions</a><button class="button primary" :disabled="!app.isLocal || !!busy" @click="dispatch"><AppIcon name="cloud" :size="16" />{{ busy === 'dispatch' ? '派发中…' : '派发任务' }}</button></div>
      </div></section>

      <section class="card op-card"><div class="card-head"><h3>Git 数据同步</h3><AppIcon name="sync" :size="18" /></div><div class="card-body">
        <div v-if="git" class="git-facts"><div><small>分支</small><b>{{ git.branch || '—' }}</b></div><div><small>工作区</small><b :class="{ 'danger-text': git.dirty }">{{ git.dirty ? '有未提交改动' : '干净' }}</b></div><div><small>领先 / 落后</small><b>{{ git.ahead || 0 }} / {{ git.behind || 0 }}</b></div><p>最近提交：{{ git.last_commit || '—' }}</p></div>
        <p v-else class="git-empty">仓库状态未读取，点「状态」刷新分支与工作区信息。</p>
        <div class="op-actions"><button class="button ghost" :disabled="!app.isLocal || !!busy" @click="sync('status')">状态</button><button class="button ghost danger-text" :disabled="!app.isLocal || !!busy" @click="sync('pull')">拉取</button><button class="button primary" :disabled="!app.isLocal || !!busy" @click="sync('push')">{{ busy === 'push' ? '推送中…' : '推送' }}</button></div>
      </div></section>

      <section class="card op-card douban-card"><div class="card-head"><h3>豆瓣发布</h3><AppIcon name="send" :size="18" /></div><div class="card-body">
        <div v-if="doubanState.default_title" class="douban-default"><small>默认标题</small><b>{{ doubanState.default_title }}</b></div>
        <div class="douban-form"><label class="field"><span>标题</span><input v-model="douban.title" class="input" :placeholder="String(doubanState.default_title || '留空使用默认标题')" /></label><label class="field"><span>图表文件名</span><input v-model="douban.charts" class="input" placeholder="逗号分隔，留空自动选择" /></label><label class="field"><span>小组链接或 ID</span><input v-model="douban.group" class="input" placeholder="留空使用已配置小组" /></label><label class="field"><span>模式</span><SelectMenu v-model="douban.mode" class="select" aria-label="模式" :options="doubanModeOptions" /></label></div>
        <div class="op-actions single"><button class="button primary" :disabled="!app.isLocal || !!busy" @click="publishDouban"><AppIcon name="send" :size="16" />{{ busy === 'douban' ? '处理中…' : douban.mode === 'probe' ? '检查发布条件' : '确认发布' }}</button></div>
        <div v-if="doubanResult" class="douban-result"><span>实际发布：{{ Array.isArray(doubanResult.posted_gids) ? doubanResult.posted_gids.length : 0 }} 个小组</span><small>{{ doubanResult.error || doubanResult.out || '服务端未返回附加说明' }}</small></div>
      </div></section>
    </div>

    <section class="card log-card"><div class="card-head"><h3>操作记录</h3><button class="button ghost small" @click="logs = []">清空</button></div><div class="log-list"><div v-if="!logs.length" class="empty-state compact"><b>尚无操作</b></div><div v-for="(entry, index) in logs" :key="index" class="log-row" :class="entry.kind"><time>{{ entry.time }}</time><i /><span>{{ entry.message }}</span></div></div></section>
  </section>
</template>

<style scoped>
.ops-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.page-heading + .ops-grid { margin-top: 0; }
.remote-notice { align-items: center; gap: 7px; margin-bottom: 10px; padding: 7px 10px; font-size: 9px; line-height: 1.4; }
.remote-notice a { margin-left: auto; font-weight: 700; text-decoration: underline; text-underline-offset: 2px; }
.douban-card { grid-column: 1 / -1; }
.douban-form { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 11px; }.douban-form .field:first-child { grid-column: auto; }
.op-card { min-width: 0; }.op-card .card-body { display: flex; flex-direction: column; gap: 11px; }
.collect-item { display: flex; align-items: center; justify-content: space-between; gap: 12px; min-height: 44px; padding: 6px 0; border-bottom: 1px solid var(--line); }.collect-item:last-child { border: 0; }.collect-item > span { display: flex; align-items: center; gap: 8px; }.collect-item b { font-size: 11px; }
.run-facts, .git-facts { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }.run-facts small, .git-facts small { display: block; color: var(--muted); font-size: 9px; margin-bottom: 5px; }.run-facts b, .git-facts b { font-family: var(--mono); font-size: 11px; word-break: break-all; }.git-facts p { grid-column: 1 / -1; color: var(--muted); font-size: 9px; }
.op-actions { display: flex; gap: 8px; flex-wrap: wrap; }.op-actions .button { flex: 1; }
.op-actions .button.ghost { border: 1px solid var(--line); background: var(--surface); }
.op-actions.single { justify-content: flex-end; }.op-actions.single .button { flex: 0 0 auto; min-width: 132px; }
.git-empty { margin: 0; color: var(--muted); font-size: 10px; }
.douban-form { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 11px; }.douban-default { display: flex; flex-direction: column; gap: 4px; }.douban-default small { color: var(--muted); font-size: 9px; }.douban-default b { font-size: 12px; }.douban-result { padding: 10px 12px; border-radius: 9px; background: var(--surface-soft); font-size: 10px; }.douban-result small { display: block; color: var(--muted); margin-top: 5px; white-space: pre-wrap; }
.log-card { margin-top: 10px; }.log-list { max-height: 360px; overflow: auto; padding: 0 14px 8px; }.log-row { display: flex; align-items: flex-start; gap: 9px; min-height: 34px; padding: 8px 0; border-bottom: 1px solid var(--line); font-size: 10px; line-height: 1.5; }.log-row:last-child { border: 0; }.log-row time { color: var(--faint); font-family: var(--mono); font-size: 9px; }.log-row i { width: 7px; height: 7px; border-radius: 50%; background: var(--amber); margin-top: 5px; flex: 0 0 auto; }.log-row.ok i { background: var(--teal); }.log-row.error i { background: var(--up); }.log-row span { flex: 1; word-break: break-word; }.danger-text { color: var(--up); }
@media (max-width: 1000px) { .douban-form { grid-template-columns: 1fr 1fr; } }
@media (max-width: 820px) { .ops-grid { grid-template-columns: 1fr; }.douban-form { grid-template-columns: 1fr; }.collect-item { align-items: flex-start; flex-direction: column; }.collect-item .button { width: 100%; }.run-facts { grid-template-columns: 1fr 1fr; }.git-facts { grid-template-columns: 1fr 1fr; } }
</style>
