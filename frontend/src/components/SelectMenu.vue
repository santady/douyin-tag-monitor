<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'

export interface SelectMenuOption {
  value: string | number
  label: string
  hint?: string
}

const props = withDefaults(defineProps<{
  modelValue: string | number
  options: SelectMenuOption[]
  disabled?: boolean
  ariaLabel?: string
  title?: string
  placeholder?: string
}>(), {
  disabled: false,
  ariaLabel: '',
  title: '',
  placeholder: '请选择',
})

const emit = defineEmits<{
  (event: 'update:modelValue', value: any): void
  (event: 'change', value: any): void
}>()

const rootEl = ref<HTMLElement | null>(null)
const triggerEl = ref<HTMLButtonElement | null>(null)
const open = ref(false)
const activeIndex = ref(-1)
const dropUp = ref(false)

const current = computed(() => props.options.find(option => String(option.value) === String(props.modelValue)))
const currentLabel = computed(() => current.value?.label ?? props.placeholder)

function emitValue(raw: string | number): void {
  const matched = props.options.find(option => String(option.value) === String(raw))
  const value = matched ? matched.value : raw
  emit('update:modelValue', value)
  emit('change', value)
}

// 兼容层：保留一个不可见的原生 <select>，旧代码/无障碍工具仍可按原方式读取和改值
function onNativeChange(event: Event): void {
  emitValue((event.target as HTMLSelectElement).value)
}

function menuPosition(): void {
  const rect = rootEl.value?.getBoundingClientRect()
  if (!rect) return
  const estimated = Math.min(272, props.options.length * 38 + 10)
  dropUp.value = rect.bottom + estimated + 12 > window.innerHeight && rect.top > estimated + 12
}

async function openMenu(): Promise<void> {
  if (props.disabled || open.value) return
  activeIndex.value = Math.max(0, props.options.findIndex(option => String(option.value) === String(props.modelValue)))
  menuPosition()
  open.value = true
  await nextTick()
  document.addEventListener('pointerdown', onOutside, true)
  window.addEventListener('resize', closeMenu)
}

function closeMenu(): void {
  if (!open.value) return
  open.value = false
  document.removeEventListener('pointerdown', onOutside, true)
  window.removeEventListener('resize', closeMenu)
}

function onOutside(event: PointerEvent): void {
  if (rootEl.value && !rootEl.value.contains(event.target as Node)) closeMenu()
}

function toggle(): void {
  if (open.value) {
    closeMenu()
    return
  }
  void openMenu()
}

function pick(option: SelectMenuOption): void {
  emitValue(option.value)
  closeMenu()
  triggerEl.value?.focus({ preventScroll: true })
}

function onTriggerKeydown(event: KeyboardEvent): void {
  if (props.disabled) return
  if (['ArrowDown', 'ArrowUp', 'Enter', ' '].includes(event.key)) {
    event.preventDefault()
    void openMenu()
    return
  }
}

function onMenuKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    closeMenu()
    triggerEl.value?.focus({ preventScroll: true })
    return
  }
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault()
    const option = props.options[activeIndex.value]
    if (option) pick(option)
    return
  }
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    const step = event.key === 'ArrowDown' ? 1 : -1
    const count = props.options.length
    activeIndex.value = (activeIndex.value + step + count) % count
  }
}

onBeforeUnmount(closeMenu)
</script>

<template>
  <div ref="rootEl" class="select-menu" :class="{ open, disabled }" @keydown="open && onMenuKeydown($event)">
    <button
      ref="triggerEl"
      type="button"
      class="select-menu-trigger"
      :disabled="disabled"
      :aria-label="ariaLabel"
      :title="title || currentLabel"
      aria-haspopup="listbox"
      :aria-expanded="open"
      @click="toggle"
      @keydown="onTriggerKeydown"
    >
      <span class="select-menu-value">{{ currentLabel }}</span>
      <span class="select-menu-chevron" aria-hidden="true"><svg viewBox="0 0 12 12" width="11" height="11"><path d="M2.5 4.25 6 7.75l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" /></svg></span>
    </button>

    <select
      class="select-menu-native"
      :value="String(modelValue)"
      :disabled="disabled"
      :aria-label="ariaLabel"
      :title="title"
      aria-hidden="true"
      tabindex="-1"
      @change="onNativeChange"
    >
      <option v-for="option in options" :key="String(option.value)" :value="String(option.value)">{{ option.label }}</option>
    </select>

    <transition name="select-menu-fade">
      <ul v-if="open" class="select-menu-list" :class="{ up: dropUp }" role="listbox" :aria-label="ariaLabel">
        <li
          v-for="(option, index) in options"
          :key="String(option.value)"
          role="option"
          :aria-selected="String(option.value) === String(modelValue)"
          :class="{ selected: String(option.value) === String(modelValue), active: index === activeIndex }"
          @pointerenter="activeIndex = index"
          @click="pick(option)"
        >
          <span class="select-menu-label">{{ option.label }}</span>
          <span v-if="option.hint" class="select-menu-hint">{{ option.hint }}</span>
          <svg v-if="String(option.value) === String(modelValue)" class="select-menu-check" viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M2 6.4 4.8 9 10 3.2" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" /></svg>
        </li>
      </ul>
    </transition>
  </div>
</template>

<style scoped>
.select-menu {
  position: relative; display: inline-flex; align-items: center; width: 100%; min-width: 0;
  font: inherit; color: var(--ink, #101828);
  transition: border-color .15s ease, box-shadow .15s ease, background .15s ease;
}
.select-menu-native { position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none; }

/* 触发器：悬浮/展开有柔和的高亮反馈 */
.select-menu:not(.disabled):hover { border-color: #98a2b3; }
.select-menu.open, .select-menu:focus-within { border-color: var(--deep, #2563eb); box-shadow: 0 0 0 3px #eff4ff; }
.select-menu-trigger {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  width: 100%; min-width: 0; min-height: inherit; padding: 0; margin: 0;
  border: 0; border-radius: inherit; background: transparent; color: inherit; font: inherit;
  text-align: left; cursor: pointer;
}
.select-menu.disabled .select-menu-trigger { cursor: not-allowed; }
.select-menu.disabled { opacity: .6; }
.select-menu-trigger:focus-visible { outline: none; }
.select-menu-value { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; }

/* 箭头放在小圆角徽标里，展开时变主色并翻转 */
.select-menu-chevron {
  flex: none; display: flex; align-items: center; justify-content: center;
  width: 22px; height: 22px; border-radius: 7px;
  background: var(--surface-soft, #f2f4f7); color: var(--muted, #667085);
  transition: background .15s ease, color .15s ease;
}
.select-menu:not(.disabled):hover .select-menu-chevron { background: #e9edf2; color: var(--ink, #101828); }
.select-menu.open .select-menu-chevron { background: #eff4ff; color: var(--deep, #2563eb); }
.select-menu.disabled .select-menu-chevron { background: transparent; }
.select-menu-chevron svg { display: block; transition: transform 160ms ease; }
.select-menu.open .select-menu-chevron svg { transform: rotate(180deg); }

/* 浮层：大圆角 + 分层阴影 + 弹入动画，选中项用圆形对勾徽标 */
.select-menu-list {
  position: absolute; z-index: 80; top: calc(100% + 8px); left: 0;
  min-width: 100%; width: max-content; max-width: min(300px, 84vw);
  max-height: 300px; overflow-y: auto; overscroll-behavior: contain;
  margin: 0; padding: 6px; list-style: none;
  border: 1px solid var(--line, #e4e7ec); border-radius: 12px;
  background: var(--surface, #fff);
  box-shadow: 0 20px 48px rgb(16 24 40 / 18%), 0 4px 12px rgb(16 24 40 / 8%);
  transform-origin: top left;
  scrollbar-width: thin; scrollbar-color: #cfd4dc transparent;
}
.select-menu-list::-webkit-scrollbar { width: 6px; }
.select-menu-list::-webkit-scrollbar-thumb { background: #cfd4dc; border-radius: 999px; }
.select-menu-list::-webkit-scrollbar-track { background: transparent; }
.select-menu-list.up { top: auto; bottom: calc(100% + 8px); transform-origin: bottom left; }
.select-menu-list li {
  display: flex; align-items: center; gap: 8px;
  min-height: 38px; padding: 8px 10px; border-radius: 8px;
  font-size: 13px; line-height: 1.35; cursor: pointer; user-select: none;
  transition: background .12s ease, color .12s ease;
}
.select-menu-list li + li { margin-top: 2px; }
.select-menu-list li.active { background: var(--surface-soft, #f2f4f7); }
.select-menu-list li.selected { color: var(--deep, #2563eb); font-weight: 600; background: #eff4ff; }
.select-menu-list li.selected.active { background: #e4ecff; }
.select-menu-label { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; }
.select-menu-hint { flex: none; color: var(--muted, #667085); font-size: 11px; }
.select-menu-check {
  flex: none; box-sizing: border-box; width: 17px; height: 17px; padding: 3px;
  border-radius: 50%; background: var(--deep, #2563eb); color: #fff;
}

.select-menu-fade-enter-active { transition: opacity 140ms ease, transform 140ms cubic-bezier(.2, .8, .3, 1); }
.select-menu-fade-leave-active { transition: opacity 100ms ease, transform 100ms ease; }
.select-menu-fade-enter-from, .select-menu-fade-leave-to { opacity: 0; transform: translateY(-6px) scale(.98); }
.select-menu-fade-enter-from.up, .select-menu-fade-leave-to.up { transform: translateY(6px) scale(.98); }
</style>
