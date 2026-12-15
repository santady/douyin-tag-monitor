<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import type { ApiMode, AppSettings } from '@/types'
import { useAppStore } from '@/stores/app'
import { useUiStore } from '@/stores/ui'
import { clearOfflineData } from '@/api/offline'
import AppIcon from '@/components/AppIcon.vue'

interface InstallPrompt extends Event { prompt(): Promise<void>; userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }> }
const app = useAppStore()
const ui = useUiStore()
const draft = reactive<AppSettings>({ ...app.settings })
const saving = ref(false)
const clearing = ref(false)
const cacheUsage = ref('正在检查…')
const installPrompt = ref<InstallPrompt | null>(null)
const installed = ref(false)
const dirty = computed(() => JSON.stringify(draft) !== JSON.stringify(app.settings))
const showMirror = computed(() => ['auto', 'mirror'].includes(draft.mode))
const showGithub = computed(() => ['auto', 'github'].includes(draft.mode))
const modeCards: { id: ApiMode; title: string; description: string }[] = [
  { id: 'auto', title: '自动识别', description: '本机地址连接服务，公网地址读取镜像。' },
  { id: 'local', title: '本机服务', description: '完整采集、管理、出图和发布功能。' },
  { id: 'mirror', title: '公开镜像', description: '只读公开数据，支持离线缓存。' },
  { id: 'github', title: 'GitHub 数据', description: '使用私有仓库令牌读取，不执行写入。' },
]
function captureInstall(event: Event): void { event.preventDefault(); installPrompt.value = event as InstallPrompt }
function installedChanged(): void { installed.value = window.matchMedia('(display-mode: standalone)').matches || Boolean((navigator as Navigator & { standalone?: boolean }).standalone) }
async function updateUsage(): Promise<void> {
  try {
    if (!navigator.storage?.estimate) { cacheUsage.value = '浏览器不支持容量统计'; return }
    const estimate = await navigator.storage.estimate()
    cacheUsage.value = `${((estimate.usage || 0) / 1024 / 1024).toFixed(1)} MB / ${estimate.quota ? `${(estimate.quota / 1024 / 1024).toFixed(0)} MB` : '未知容量'}`
  } catch { cacheUsage.value = '无法读取容量' }
}
async function save(): Promise<void> {
  saving.value = true
  try {
    app.updateSettings({ ...draft })
    await app.ensureBoth(true)
    ui.notify('设置已保存，数据已按新来源重新加载', 'success')
  } catch (reason) { ui.notify(reason instanceof Error ? reason.message : '设置保存失败', 'error') }
  finally { saving.value = false }
}
function reset(): void { Object.assign(draft, app.settings) }
async function clearData(): Promise<void> {
  const accepted = await ui.confirm({ title: '清除离线数据？', message: '将删除两个平台的 IndexedDB 数据和镜像响应缓存。已发布的应用外壳与登录设置不受影响；离线时将无法查看旧数据。', danger: true, confirmText: '确认清除' })
  if (!accepted) return
  clearing.value = true
  try { await clearOfflineData(); await app.ensureBoth(true); await updateUsage(); ui.notify('离线数据已清除并重新加载', 'success') }
  catch (reason) { ui.notify(reason instanceof Error ? reason.message : '清除失败', 'error') }
  finally { clearing.value = false }
}
async function install(): Promise<void> {
  if (!installPrompt.value) return
  await installPrompt.value.prompt()
  const choice = await installPrompt.value.userChoice
  installPrompt.value = null
  ui.notify(choice.outcome === 'accepted' ? '已开始安装' : '已取消安装', choice.outcome === 'accepted' ? 'success' : 'info')
}
function clearCredentials(): void {
  draft.token = ''
  ui.notify('令牌已从表单清除，点击保存后生效', 'info')
}
onMounted(() => {
  window.addEventListener('beforeinstallprompt', captureInstall)
  window.addEventListener('appinstalled', installedChanged)
  installedChanged()
  void updateUsage()
})
onBeforeUnmount(() => {
  window.removeEventListener('beforeinstallprompt', captureInstall)
  window.removeEventListener('appinstalled', installedChanged)
})
</script>

<template>
  <section>
    <div class="page-heading"><div><div class="eyebrow">数据与应用</div><h2>设置</h2></div><div class="heading-actions"><button class="button ghost" :disabled="!dirty" @click="reset">撤销修改</button><button class="button primary" :disabled="!dirty || saving" @click="save"><AppIcon name="check" :size="16" />{{ saving ? '保存并验证…' : '保存设置' }}</button></div></div>
    <div class="settings-grid">
      <div class="settings-main">
        <section class="card settings-section"><div class="card-head"><h3>数据来源</h3><span class="tag teal">{{ app.settings.mode }}</span></div><div class="card-body"><div class="source-grid"><button v-for="card in modeCards" :key="card.id" :class="['source-card-button', { active: draft.mode === card.id }]" @click="draft.mode = card.id"><span class="radio-dot" /><b>{{ card.title }}</b><small>{{ card.description }}</small></button></div>
          <div v-if="draft.mode === 'local'" class="notice" style="margin-top: 14px"><AppIcon name="info" :size="17" /><span>本机模式默认连接当前网页来源下的 <code>/api</code> 与 <code>/noteapi</code>。开发服务器已代理到 <b>127.0.0.1:8899</b>。</span></div>
        </div></section>

        <section v-if="showMirror" class="card settings-section"><div class="card-head"><h3>公开镜像</h3><AppIcon name="database" :size="18" /></div><div class="card-body"><label class="field"><span>镜像数据地址</span><input v-model="draft.pwaDataBase" class="input mono" type="url" placeholder="https://example.com/data/" /></label><p class="field-help">目录中应包含 topics.json、history.json.gz、xhs_topics.json、xhs_history.json.gz 和 xhs_topic_discuss.json.gz。公开镜像不会保存任何令牌。</p></div></section>

        <section v-if="showGithub" class="card settings-section"><div class="card-head"><h3>GitHub 读取</h3><button class="button ghost small" :disabled="!draft.token" @click="clearCredentials">清除令牌</button></div><div class="card-body"><div class="form-grid"><label class="field"><span>GitHub 仓库</span><input v-model="draft.repo" class="input mono" placeholder="owner/repo" /></label><label class="field"><span>GitHub Token</span><input v-model="draft.token" class="input mono" type="password" autocomplete="off" placeholder="仅本次浏览器会话需要" /></label></div><div class="notice" style="margin-top: 14px"><AppIcon name="lock" :size="17" /><span>令牌只保存在当前浏览器的本地设置中，不会写入监控数据缓存。GitHub 模式为只读；添加、删除、采集、同步和发布必须连接本机服务。</span></div></div></section>
      </div>

      <aside class="settings-side">
        <section class="card settings-section"><div class="card-head"><h3>离线与安装</h3></div><div class="card-body"><div class="setting-row"><span>存储占用</span><b>{{ cacheUsage }}</b></div><div class="setting-row"><span>运行形态</span><b>{{ installed ? '已安装应用' : '浏览器页面' }}</b></div><p class="field-help">镜像模式优先读取网络，失败后使用响应缓存与 IndexedDB。</p><button class="button ghost full" :disabled="clearing" @click="clearData"><AppIcon name="trash" :size="15" />{{ clearing ? '正在清除…' : '清除离线数据' }}</button><button v-if="installPrompt" class="button primary full install-button" @click="install"><AppIcon name="download" :size="16" />安装到桌面或主屏幕</button><p v-else-if="!installed" class="field-help install-help">在浏览器菜单中选择“安装应用”或“添加到主屏幕”。</p><small class="ai-disclaimer">内容由 AI 生成，请核实重要信息。</small></div></section>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.settings-grid { display: grid; grid-template-columns: minmax(0, 1fr) 280px; gap: 12px; align-items: start; }.settings-main, .settings-side { display: flex; flex-direction: column; gap: 10px; }.settings-section .card-body { padding-top: 0; }.source-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }.source-card-button { position: relative; display: flex; flex-direction: column; align-items: flex-start; gap: 4px; min-height: 72px; padding: 11px; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); text-align: left; }.source-card-button.active { border-color: var(--deep); background: #f8faff; box-shadow: none; }.source-card-button b { font-size: 11px; }.source-card-button small { color: var(--muted); font-size: 9px; line-height: 1.5; }.radio-dot { position: absolute; right: 11px; top: 11px; width: 12px; height: 12px; border: 1px solid var(--line-strong); border-radius: 50%; }.source-card-button.active .radio-dot { border: 4px solid var(--deep); background: white; }.field-help { color: var(--muted); font-size: 9px; line-height: 1.6; margin-top: 8px; }.form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }.setting-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; min-height: 34px; border-bottom: 1px solid var(--line); font-size: 10px; }.setting-row span { color: var(--muted); }.setting-row b { font-family: var(--mono); font-size: 9px; }.full { width: 100%; margin-top: 10px; }.install-button { margin-top: 7px; }.install-help { text-align: center; margin-top: 10px; }.ai-disclaimer { display: block; margin-top: 14px; color: var(--faint); font-size: 8px; } code { font-family: var(--mono); }
@media (max-width: 1200px) { .settings-grid { grid-template-columns: 1fr; }.settings-side { display: block; } }
@media (max-width: 620px) { .source-grid, .form-grid, .settings-side { grid-template-columns: 1fr; } }
</style>
