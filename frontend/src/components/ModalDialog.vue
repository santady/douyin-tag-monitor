<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'

const props = withDefaults(defineProps<{
  open: boolean
  title: string
  subtitle?: string
  width?: number
}>(), { subtitle: '', width: 680 })
const panel = ref<HTMLElement | null>(null)
const emit = defineEmits<{ close: [] }>()
function onKey(event: KeyboardEvent): void {
  if (event.key === 'Escape') emit('close')
}
onMounted(() => {
  document.addEventListener('keydown', onKey)
  void nextTick(() => {
    if (props.open) panel.value?.focus()
  })
})
watch(() => props.open, open => {
  document.body.classList.toggle('modal-open', open)
}, { immediate: true })
onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKey)
  document.body.classList.remove('modal-open')
})
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="modal-backdrop" @mousedown.self="emit('close')">
      <section ref="panel" class="modal-panel" :style="{ maxWidth: `${width}px` }" role="dialog" aria-modal="true" tabindex="-1">
        <header class="modal-head">
          <div>
            <h2>{{ title }}</h2>
            <p v-if="subtitle">{{ subtitle }}</p>
          </div>
          <button class="icon-button" aria-label="关闭" @click="emit('close')"><AppIcon name="close" /></button>
        </header>
        <div class="modal-body"><slot /></div>
      </section>
    </div>
  </Teleport>
</template>
