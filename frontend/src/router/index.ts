import { createRouter, createWebHashHistory } from 'vue-router'
import AppLayout from '@/layouts/AppLayout.vue'

export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', redirect: '/overview' },
    {
      path: '/',
      component: AppLayout,
      children: [
        { path: 'overview', name: 'overview', component: () => import('@/pages/OverviewPage.vue'), meta: { title: '趋势总览' } },
        { path: 'cross', name: 'cross', component: () => import('@/pages/CrossPage.vue'), meta: { title: '跨平台增长榜' } },
        { path: 'workbench', name: 'workbench', component: () => import('@/pages/WorkbenchPage.vue'), meta: { title: '数据工作台' } },
        { path: 'topic/:platform/:id', name: 'topic', component: () => import('@/pages/WorkbenchPage.vue'), meta: { title: '主题详情' } },
        { path: 'assets', name: 'assets', component: () => import('@/pages/AssetsPage.vue'), meta: { title: '报表与素材' } },
        { path: 'studio', name: 'studio', component: () => import('@/pages/StudioPage.vue'), meta: { title: '出图工作台' } },
        { path: 'operations', name: 'operations', component: () => import('@/pages/OperationsPage.vue'), meta: { title: '任务与发布' } },
        { path: 'settings', name: 'settings', component: () => import('@/pages/SettingsPage.vue'), meta: { title: '设置' } },
      ],
    },
    { path: '/:pathMatch(.*)*', redirect: '/overview' },
  ],
  scrollBehavior() { return { top: 0 } },
})

router.afterEach(to => {
  document.title = `${String(to.meta.title || '主题观测台')} · 主题观测台`
})
