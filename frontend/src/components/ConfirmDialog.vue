<script setup lang="ts">
import { useUiStore } from '@/stores/ui'
import AppIcon from './AppIcon.vue'
const ui = useUiStore()
</script>

<template>
  <Teleport to="body">
    <div v-if="ui.confirmation" class="modal-backdrop" @mousedown.self="ui.answer(false)">
      <section class="modal-panel confirm-panel" role="alertdialog" aria-modal="true">
        <span class="confirm-icon" :class="{ danger: ui.confirmation.danger }"><AppIcon name="info" :size="25" /></span>
        <h2>{{ ui.confirmation.title }}</h2>
        <p>{{ ui.confirmation.message }}</p>
        <div class="confirm-actions">
          <button class="button ghost" @click="ui.answer(false)">{{ ui.confirmation.cancelText || '取消' }}</button>
          <button class="button" :class="ui.confirmation.danger ? 'danger' : 'primary'" @click="ui.answer(true)">{{ ui.confirmation.confirmText || '确认' }}</button>
        </div>
      </section>
    </div>
  </Teleport>
</template>
