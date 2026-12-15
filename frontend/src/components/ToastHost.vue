<script setup lang="ts">
import { useUiStore } from '@/stores/ui'
import AppIcon from './AppIcon.vue'
const ui = useUiStore()
</script>

<template>
  <Teleport to="body">
    <div class="toast-stack" aria-live="polite">
      <div v-for="toast in ui.toasts" :key="toast.id" class="toast" :class="toast.tone">
        <AppIcon :name="toast.tone === 'error' ? 'info' : toast.tone === 'success' ? 'check' : 'clock'" :size="18" />
        <span>{{ toast.text }}</span>
        <button aria-label="关闭提示" @click="ui.dismiss(toast.id)"><AppIcon name="close" :size="16" /></button>
      </div>
    </div>
  </Teleport>
</template>
