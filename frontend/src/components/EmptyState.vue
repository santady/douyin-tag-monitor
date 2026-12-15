<script setup lang="ts">
import AppIcon from './AppIcon.vue'
withDefaults(defineProps<{ title?: string; description?: string; compact?: boolean }>(), {
  title: '暂无数据', description: '当前筛选条件下没有可显示的内容。', compact: false,
})
</script>

<template>
  <div class="empty-state" :class="{ compact }">
    <span class="empty-mark"><AppIcon name="database" :size="24" /></span>
    <div><b>{{ title }}</b><p>{{ description }}</p></div>
  </div>
</template>
