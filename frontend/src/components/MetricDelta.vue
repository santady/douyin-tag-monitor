<script setup lang="ts">
import { computed } from 'vue'
import { compactNumber, formatNumber, formatPercent, type NumberUnit } from '@/domain'

const props = withDefaults(defineProps<{
  value: number | null | undefined
  kind?: 'number' | 'percent'
  compact?: boolean
  suffix?: string
  neutral?: boolean
  unit?: NumberUnit
}>(), { kind: 'number', compact: false, suffix: '', neutral: false, unit: 'wan' })
const text = computed(() => {
  if (props.value == null) return '—'
  const formatted = props.kind === 'percent'
    ? formatPercent(props.value)
    : props.compact ? compactNumber(props.value, 1, props.unit) : formatNumber(props.value, 0, props.unit)
  return props.kind === 'number' && props.value > 0 ? `+${formatted}` : formatted
})
const tone = computed(() => props.neutral || props.value == null || props.value === 0 ? 'flat' : props.value > 0 ? 'up' : 'down')
</script>

<template>
  <span class="delta" :class="tone">{{ text }}<small v-if="suffix">{{ suffix }}</small></span>
</template>
