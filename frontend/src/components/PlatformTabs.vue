<script setup lang="ts">
import type { Platform } from '@/types'
defineProps<{ modelValue: Platform }>()
const emit = defineEmits<{ 'update:modelValue': [Platform] }>()
</script>

<template>
  <div class="platform-tabs" role="tablist" aria-label="数据平台">
    <button :class="{ active: modelValue === 'dy' }" role="tab" :aria-selected="modelValue === 'dy'" @click="emit('update:modelValue', 'dy')">
      <span class="platform-dot dy" />抖音
    </button>
    <button :class="{ active: modelValue === 'xhs' }" role="tab" :aria-selected="modelValue === 'xhs'" @click="emit('update:modelValue', 'xhs')">
      <span class="platform-dot xhs" />小红书
    </button>
  </div>
</template>
